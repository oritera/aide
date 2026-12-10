from __future__ import annotations

import asyncio

import pytest

import intent_lang.runtime as runtime_module
from intent_core.models.agent import AgentResponse
from intent_core.models.events import (
    ErrorCategory,
    ErrorEvent,
    IntentEvent,
    NodeOutputEvent,
)
from intent_core.models.events._base import BaseEvent
from intent_core.runtime.state import SupervisorState
from intent_lang.intent import Intent
from intent_lang.state import State, set_current_state


class _CapturingEventBus:
    input_channel = None

    def __init__(self) -> None:
        self.events: list[object] = []

    def publish(self, event: object, *, detached: bool = False) -> None:
        _ = detached
        self.events.append(event)

    def create_input_channel(self, maxsize: int = 100) -> object:
        _ = maxsize
        self.input_channel = object()
        return self.input_channel

    def subscribe(self, event_type: type[BaseEvent], handler: object) -> None:
        _ = event_type, handler

    def unsubscribe(self, event_type: type[BaseEvent], handler: object) -> None:
        _ = event_type, handler

    def subscribe_all(self, handler: object) -> None:
        _ = handler

    def unsubscribe_all(self, handler: object) -> None:
        _ = handler

    async def flush(self, timeout: float = 5.0, poll_interval: float = 0.01) -> None:
        _ = timeout, poll_interval


@pytest.fixture(autouse=True)
def _reset_intent_lang_runtime(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(runtime_module, "_RUNTIME", None)
    set_current_state(State())
    yield
    set_current_state(State())


def _runtime(bus: _CapturingEventBus) -> runtime_module._IntentRuntime:
    return runtime_module._IntentRuntime(
        agent=object(),
        event_bus=bus,
        record=False,
    )


def _stub_deps(
    monkeypatch: pytest.MonkeyPatch,
    runtime: runtime_module._IntentRuntime,
) -> None:
    monkeypatch.setattr(
        runtime,
        "_build_deps",
        lambda intent, input_value: object(),
    )


def _run_sync_inline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        runtime_module,
        "run_sync",
        lambda awaitable: asyncio.run(awaitable),
    )


def test_get_runtime_rejects_unconfigured_access() -> None:
    with pytest.raises(RuntimeError, match="intent_lang is not configured"):
        runtime_module.get_runtime()


def test_run_intent_sync_reports_fast_path_exception_and_restores_null_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = _CapturingEventBus()
    runtime = _runtime(bus)
    _stub_deps(monkeypatch, runtime)
    _run_sync_inline(monkeypatch)

    def explode() -> dict[str, bool]:
        raise ValueError("bad payload")

    intent = Intent.from_function(explode, id="explode")
    intent.node.metadata = None  # type: ignore[assignment]

    result = runtime.run_intent_sync(
        intent,
        State(data={"unused": "ignored"}),
        intent_override="temporary override",
    )

    assert result.ok is False
    assert result.error == "bad payload"
    assert result.last_node == "explode"
    assert intent.node.metadata is None

    error_event = next(event for event in bus.events if isinstance(event, ErrorEvent))
    assert error_event.node_id == "explode"
    assert error_event.node_name == "explode"
    assert error_event.category is ErrorCategory.TOOL_EXECUTION
    assert error_event.exception_type == "ValueError"


def test_run_intent_sync_maps_ai_error_response_to_error_state_without_output_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = _CapturingEventBus()
    runtime = _runtime(bus)
    _stub_deps(monkeypatch, runtime)
    _run_sync_inline(monkeypatch)

    async def fail_action_node(
        self: SupervisorState,
        ctx: object,
        node: object,
        *,
        role_prompt: str | None = None,
    ) -> AgentResponse:
        _ = self, ctx, node, role_prompt
        return AgentResponse(error="provider unavailable")

    monkeypatch.setattr(SupervisorState, "run_action_node", fail_action_node)

    intent = Intent.from_string(
        "Require the model slow path",
        id="slow_intent",
        produces={"slow_done"},
    )

    result = runtime.run_intent_sync(intent, State())

    assert result.ok is False
    assert result.error == "provider unavailable"

    error_event = next(event for event in bus.events if isinstance(event, ErrorEvent))
    assert error_event.node_id == "slow_intent"
    assert error_event.category is ErrorCategory.AI_INVOCATION
    assert error_event.message == "provider unavailable"

    end_event = [
        event
        for event in bus.events
        if isinstance(event, IntentEvent) and event.intent_id == "slow_intent" and event.phase == "end"
    ][-1]
    assert end_event.detail["path"] == "slow"
    assert end_event.detail["error"] == "provider unavailable"
    assert not any(
        isinstance(event, NodeOutputEvent) and event.node_id == "slow_intent"
        for event in bus.events
    )


def test_run_decorated_func_raises_on_ai_error_and_restores_intent_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = _CapturingEventBus()
    runtime = _runtime(bus)
    _stub_deps(monkeypatch, runtime)
    _run_sync_inline(monkeypatch)

    async def fail_action_node(
        self: SupervisorState,
        ctx: object,
        node: object,
        *,
        role_prompt: str | None = None,
    ) -> AgentResponse:
        _ = self, ctx, node, role_prompt
        return AgentResponse(error="model refused tool call")

    monkeypatch.setattr(SupervisorState, "run_action_node", fail_action_node)

    def bound_action() -> dict[str, bool]:
        return {"should_not_run_directly": True}

    intent = Intent.from_function(bound_action, id="bound_action")
    intent.node.metadata["intent"] = "original intent"
    intent.node.metadata["kept"] = True

    with pytest.raises(RuntimeError, match="model refused tool call"):
        runtime.run_decorated_func(
            intent,
            input_value={},
            state=State(),
            intent_override="temporary override",
        )

    assert intent.node.metadata["intent"] == "original intent"
    assert intent.node.metadata["kept"] is True

    error_event = next(event for event in bus.events if isinstance(event, ErrorEvent))
    assert error_event.node_id == "bound_action"
    assert error_event.category is ErrorCategory.AI_INVOCATION
    assert error_event.message == "model refused tool call"
