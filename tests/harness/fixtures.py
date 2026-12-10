"""Shared test utilities used across the Aide test suite."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from intent_claw.models.execution import ExecutionRequest
from intent_claw.store import init_global_db, init_workspace_db, reset_engines, set_global_root


def setup_test_db(tmp_path: Path) -> None:
    """Reset engines, point global root at tmp_path, and init global DB."""
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()


def setup_workspace_db(workspace: Path) -> None:
    """Init workspace-scoped DB on top of an already-initialized global DB."""
    init_workspace_db(workspace)


def make_mock_gateway(*, default_workspace: str = "ws-default") -> MagicMock:
    """Return a mocked gateway with async deliver()."""
    gw = MagicMock()
    gw.deliver = AsyncMock(return_value="ok")
    gw.submit_input = AsyncMock(return_value=None)
    gw.resolve = MagicMock(return_value=default_workspace)
    gw.default_workspace = default_workspace
    gw.ensure_workspace = AsyncMock()
    gw.register_bindings = MagicMock()
    gw.unregister_bindings = MagicMock()
    return gw


def make_mock_workspace_manager(*, workspaces: dict[str, Any] | None = None) -> MagicMock:
    """Return a mocked workspace manager with async ensure_started()."""
    wm = MagicMock()
    executors = workspaces or {}

    async def _ensure_started(ws_name: str) -> Any:
        if ws_name in executors:
            return executors[ws_name]
        executor = make_mock_executor()
        executors[ws_name] = executor
        return executor

    wm.ensure_started = AsyncMock(side_effect=_ensure_started)
    wm._instances = {}
    return wm


def make_mock_executor(*, submit_return: str = "ok") -> MagicMock:
    """Return a mocked workspace executor."""
    executor = MagicMock()
    executor.submit = AsyncMock(return_value=submit_return)
    executor.submit_input = AsyncMock(return_value=submit_return)
    executor.shutdown = AsyncMock()
    return executor


def make_mock_connector_manager() -> MagicMock:
    """Return a mocked connector manager."""
    cm = MagicMock()
    cm.trigger = AsyncMock()
    return cm


def make_request(
    *,
    channel: str = "test",
    session_id: str = "session-1",
    content: str = "hello",
    source: str = "test",
    task_id: str = "",
    execution: Any | None = None,
    metadata: dict[str, Any] | None = None,
) -> ExecutionRequest:
    """Create an ExecutionRequest with sensible defaults."""
    return ExecutionRequest(
        source=source,
        channel=channel,
        session_id=session_id,
        content=content,
        task_id=task_id,
        execution=execution,
        metadata=metadata or {},
    )


class EventCollector:
    """Collect events for assertion."""

    def __init__(self) -> None:
        self.events: list[Any] = []

    def __call__(self, event: Any) -> None:
        self.events.append(event)

    def of_type(self, event_type: type) -> list[Any]:
        return [event for event in self.events if isinstance(event, event_type)]

    def clear(self) -> None:
        self.events.clear()


class FakeAgentLoop:
    """Minimal AgentLoop stub for tests."""

    def __init__(
        self,
        *,
        response: str = "done",
        delay: float = 0,
        error: Exception | None = None,
        workspace: Path | None = None,
    ) -> None:
        self.response = response
        self.delay = delay
        self.error = error
        self.workspace = workspace or Path("/tmp/test-workspace")
        self.handle_calls: list[ExecutionRequest] = []
        self.hitl = MagicMock()
        self.hitl.try_resolve = MagicMock(return_value=False)
        self.event_bus = None

    async def handle(self, request: ExecutionRequest) -> str:
        self.handle_calls.append(request)
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.response

    async def cleanup(self) -> None:
        return None
