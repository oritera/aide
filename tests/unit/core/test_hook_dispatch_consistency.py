"""Tests for hook dispatch consistency across three mechanisms.

Validates that HookDispatcher, @hookable decorator, and inline dispatch
in ConnectorManager all exhibit consistent BLOCK/MODIFY/AFTER semantics.
"""

from __future__ import annotations

import pytest

from intent_claw.hooks.dispatcher import HookDispatcher
from intent_claw.hooks.decorators import hookable
from intent_claw.models.hooks import (
    HookAction,
    HookEntry,
    HookEvent,
    HookResult,
    MODIFYING_EVENTS,
)


# ── Shared hook functions ───────────────────────────────────────────


def _blocking_hook(event_name: str, payload: dict) -> HookResult:
    return HookResult(action=HookAction.BLOCK, reason="denied")


def _modifying_hook(event_name: str, payload: dict) -> HookResult:
    return HookResult(action=HookAction.MODIFY, data={"workspace": "overridden"})


def _continue_hook(event_name: str, payload: dict) -> HookResult:
    return HookResult(action=HookAction.CONTINUE)


def _error_hook(event_name: str, payload: dict) -> HookResult:
    raise RuntimeError("hook crashed")


# ── Test: HookDispatcher (dispatcher.py) ────────────────────────────


class TestDispatcherBlockSemantics:
    """HookDispatcher.dispatch() BLOCK for modifying events."""

    @pytest.mark.asyncio
    async def test_block_stops_execution(self):
        """BLOCK result prevents further hooks from running."""
        d = HookDispatcher()
        call_order: list[str] = []

        def first(event_name, payload):
            call_order.append("first")
            return HookResult(action=HookAction.BLOCK, reason="stop")

        def second(event_name, payload):
            call_order.append("second")
            return HookResult()

        # BEFORE_CONNECTOR_JOB is a modifying event (sequential dispatch)
        assert HookEvent.BEFORE_CONNECTOR_JOB in MODIFYING_EVENTS
        d.register(HookEntry(name="first", events=[HookEvent.BEFORE_CONNECTOR_JOB], func=first))
        d.register(HookEntry(name="second", events=[HookEvent.BEFORE_CONNECTOR_JOB], func=second))

        result = await d.dispatch(HookEvent.BEFORE_CONNECTOR_JOB, {"connector": "test"})
        assert result.action == HookAction.BLOCK
        assert result.reason == "stop"
        assert call_order == ["first"]  # second never called

    @pytest.mark.asyncio
    async def test_block_on_non_modifying_event_ignored(self):
        """BLOCK from a non-modifying event (parallel dispatch) is ignored."""
        d = HookDispatcher()
        d.register(HookEntry(
            name="blocker", events=[HookEvent.AFTER_CONNECTOR_JOB], func=_blocking_hook,
        ))

        # AFTER events are dispatched in parallel, BLOCK is not checked
        assert HookEvent.AFTER_CONNECTOR_JOB not in MODIFYING_EVENTS
        result = await d.dispatch(HookEvent.AFTER_CONNECTOR_JOB, {"connector": "test"})
        assert result.action == HookAction.CONTINUE


class TestDispatcherModifySemantics:
    """HookDispatcher.dispatch() MODIFY for modifying events."""

    @pytest.mark.asyncio
    async def test_modify_updates_payload(self):
        """MODIFY result merges data into payload for subsequent hooks."""
        d = HookDispatcher()
        payloads_seen: list[dict] = []

        def modifier(event_name, payload):
            payloads_seen.append(dict(payload))
            return HookResult(action=HookAction.MODIFY, data={"extra": "value"})

        def observer(event_name, payload):
            payloads_seen.append(dict(payload))
            return HookResult()

        d.register(HookEntry(name="mod", events=[HookEvent.BEFORE_CONNECTOR_JOB], func=modifier))
        d.register(HookEntry(name="obs", events=[HookEvent.BEFORE_CONNECTOR_JOB], func=observer))

        result = await d.dispatch(HookEvent.BEFORE_CONNECTOR_JOB, {"connector": "x"})
        assert result.action == HookAction.MODIFY
        assert result.data == {"extra": "value"}
        # Second hook saw the modified payload
        assert "extra" in payloads_seen[1]

    @pytest.mark.asyncio
    async def test_last_modify_wins(self):
        """When multiple hooks MODIFY, last one's data is the final result."""
        d = HookDispatcher()

        def mod_a(event_name, payload):
            return HookResult(action=HookAction.MODIFY, data={"key": "a"})

        def mod_b(event_name, payload):
            return HookResult(action=HookAction.MODIFY, data={"key": "b"})

        d.register(HookEntry(name="a", events=[HookEvent.BEFORE_CONNECTOR_JOB], func=mod_a))
        d.register(HookEntry(name="b", events=[HookEvent.BEFORE_CONNECTOR_JOB], func=mod_b))

        result = await d.dispatch(HookEvent.BEFORE_CONNECTOR_JOB, {"connector": "x"})
        assert result.data["key"] == "b"


class TestDispatcherAfterSemantics:
    """AFTER hooks run in parallel, no blocking."""

    @pytest.mark.asyncio
    async def test_after_runs_all_hooks(self):
        """All AFTER hooks run regardless of individual results."""
        d = HookDispatcher()
        called: list[str] = []

        def hook_a(event_name, payload):
            called.append("a")
            return HookResult()

        def hook_b(event_name, payload):
            called.append("b")
            return HookResult()

        d.register(HookEntry(name="a", events=[HookEvent.AFTER_CONNECTOR_JOB], func=hook_a))
        d.register(HookEntry(name="b", events=[HookEvent.AFTER_CONNECTOR_JOB], func=hook_b))

        await d.dispatch(HookEvent.AFTER_CONNECTOR_JOB, {"connector": "x"})
        assert set(called) == {"a", "b"}


class TestDispatcherErrorHandling:
    """Hook errors should not crash the dispatcher."""

    @pytest.mark.asyncio
    async def test_exception_in_hook_returns_continue(self):
        """Hook that raises returns CONTINUE (error is logged, not propagated)."""
        d = HookDispatcher()
        d.register(HookEntry(
            name="crasher", events=[HookEvent.BEFORE_CONNECTOR_JOB], func=_error_hook,
        ))

        result = await d.dispatch(HookEvent.BEFORE_CONNECTOR_JOB, {"connector": "x"})
        # Exception is caught, result is CONTINUE
        assert result.action == HookAction.CONTINUE

    @pytest.mark.asyncio
    async def test_exception_does_not_stop_subsequent_hooks(self):
        """After a hook exception, subsequent hooks still run."""
        d = HookDispatcher()
        called: list[str] = []

        def crasher(event_name, payload):
            called.append("crash")
            raise RuntimeError("boom")

        def survivor(event_name, payload):
            called.append("survive")
            return HookResult()

        d.register(HookEntry(name="c", events=[HookEvent.BEFORE_CONNECTOR_JOB], func=crasher))
        d.register(HookEntry(name="s", events=[HookEvent.BEFORE_CONNECTOR_JOB], func=survivor))

        await d.dispatch(HookEvent.BEFORE_CONNECTOR_JOB, {"connector": "x"})
        assert "crash" in called
        assert "survive" in called


class TestDispatcherNormalization:
    """Test return value normalization."""

    @pytest.mark.asyncio
    async def test_none_return_is_continue(self):
        d = HookDispatcher()
        d.register(HookEntry(
            name="none", events=[HookEvent.BEFORE_CONNECTOR_JOB],
            func=lambda ev, p: None,
        ))
        result = await d.dispatch(HookEvent.BEFORE_CONNECTOR_JOB, {})
        assert result.action == HookAction.CONTINUE

    @pytest.mark.asyncio
    async def test_dict_return_is_modify(self):
        d = HookDispatcher()
        d.register(HookEntry(
            name="dict", events=[HookEvent.BEFORE_CONNECTOR_JOB],
            func=lambda ev, p: {"workspace": "new"},
        ))
        result = await d.dispatch(HookEvent.BEFORE_CONNECTOR_JOB, {})
        assert result.action == HookAction.MODIFY
        assert result.data == {"workspace": "new"}

    @pytest.mark.asyncio
    async def test_hook_result_return_is_passthrough(self):
        d = HookDispatcher()
        hr = HookResult(action=HookAction.BLOCK, reason="test")
        d.register(HookEntry(
            name="hr", events=[HookEvent.BEFORE_CONNECTOR_JOB],
            func=lambda ev, p: hr,
        ))
        result = await d.dispatch(HookEvent.BEFORE_CONNECTOR_JOB, {})
        assert result.action == HookAction.BLOCK
        assert result.reason == "test"

    @pytest.mark.asyncio
    async def test_no_handlers_returns_continue(self):
        d = HookDispatcher()
        result = await d.dispatch(HookEvent.BEFORE_CONNECTOR_JOB, {})
        assert result.action == HookAction.CONTINUE


# ── Test: @hookable decorator (decorators.py) ───────────────────────


class TestHookableDecoratorBlockSemantics:
    """@hookable decorator BLOCK behavior."""

    @pytest.mark.asyncio
    async def test_before_block_prevents_execution(self):
        """BLOCK from before hook prevents the wrapped function from running."""
        dispatcher = HookDispatcher()
        dispatcher.register(HookEntry(
            name="blocker", events=[HookEvent.BEFORE_CONNECTOR_JOB], func=_blocking_hook,
        ))

        class Service:
            hooks = dispatcher

            @hookable(
                before=HookEvent.BEFORE_CONNECTOR_JOB,
                payload=lambda self, **kw: {"connector": kw.get("name", "")},
            )
            async def process(self, name: str) -> str:
                return f"processed:{name}"

        svc = Service()
        result = await svc.process(name="test")
        assert "Blocked" in result


class TestHookableDecoratorModifySemantics:
    """@hookable decorator MODIFY behavior."""

    @pytest.mark.asyncio
    async def test_modify_overrides_kwarg(self):
        """MODIFY maps hook data to function kwargs via modify mapping."""
        dispatcher = HookDispatcher()
        dispatcher.register(HookEntry(
            name="modifier",
            events=[HookEvent.BEFORE_CONNECTOR_JOB],
            func=lambda ev, p: HookResult(action=HookAction.MODIFY, data={"ws": "override"}),
        ))

        class Service:
            hooks = dispatcher

            @hookable(
                before=HookEvent.BEFORE_CONNECTOR_JOB,
                payload=lambda self, **kw: {"connector": kw.get("name", "")},
                modify={"ws": "workspace"},
            )
            async def process(self, name: str, workspace: str = "default") -> str:
                return f"{name}@{workspace}"

        svc = Service()
        result = await svc.process(name="test", workspace="original")
        assert result == "test@override"


class TestHookableDecoratorAfterSemantics:
    """@hookable after hook dispatch."""

    @pytest.mark.asyncio
    async def test_after_hook_receives_result(self):
        """after_payload callback receives the function's return value."""
        dispatcher = HookDispatcher()
        after_payloads: list[dict] = []

        def capture_after(ev, payload):
            after_payloads.append(dict(payload))
            return HookResult()

        dispatcher.register(HookEntry(
            name="after", events=[HookEvent.AFTER_CONNECTOR_JOB], func=capture_after,
        ))

        class Service:
            hooks = dispatcher

            @hookable(
                after=HookEvent.AFTER_CONNECTOR_JOB,
                payload=lambda self, **kw: {},
                after_payload=lambda result, self, **kw: {"result": result, "name": kw.get("name", "")},
            )
            async def process(self, name: str) -> str:
                return f"done:{name}"

        svc = Service()
        await svc.process(name="test")
        assert len(after_payloads) == 1
        assert after_payloads[0]["result"] == "done:test"


class TestHookableDecoratorNoHooks:
    """Behavior when hooks attribute is None."""

    @pytest.mark.asyncio
    async def test_no_hooks_runs_normally(self):
        """When self.hooks is None, function runs without hook dispatch."""
        class Service:
            hooks = None

            @hookable(
                before=HookEvent.BEFORE_CONNECTOR_JOB,
                payload=lambda self, **kw: {},
            )
            async def process(self, name: str) -> str:
                return f"no-hooks:{name}"

        svc = Service()
        result = await svc.process(name="test")
        assert result == "no-hooks:test"


# ── Test: make_exec_hook (for MTP integration) ──────────────────────


class TestMakeExecHook:
    """Test HookDispatcher.make_exec_hook() callback."""

    @pytest.mark.asyncio
    async def test_block_returns_block_dict(self):
        d = HookDispatcher()
        d.register(HookEntry(
            name="blocker", events=[HookEvent.BEFORE_MTP_TOOL_CALL], func=_blocking_hook,
        ))
        hook = d.make_exec_hook()
        result = await hook("before_mtp_tool_call", {"tool_name": "test"})
        assert result is not None
        assert result["action"] == "block"

    @pytest.mark.asyncio
    async def test_modify_returns_data(self):
        d = HookDispatcher()
        d.register(HookEntry(
            name="modifier", events=[HookEvent.BEFORE_MTP_TOOL_CALL],
            func=lambda ev, p: HookResult(action=HookAction.MODIFY, data={"args": "new"}),
        ))
        hook = d.make_exec_hook()
        result = await hook("before_mtp_tool_call", {"tool_name": "test"})
        assert result == {"args": "new"}

    @pytest.mark.asyncio
    async def test_continue_returns_none(self):
        d = HookDispatcher()
        d.register(HookEntry(
            name="noop", events=[HookEvent.BEFORE_MTP_TOOL_CALL], func=_continue_hook,
        ))
        hook = d.make_exec_hook()
        result = await hook("before_mtp_tool_call", {"tool_name": "test"})
        assert result is None
