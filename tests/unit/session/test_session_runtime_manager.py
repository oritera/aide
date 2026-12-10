from __future__ import annotations

from pathlib import Path

import pytest

from intent_claw.models.execution import PatternExecutionSpec
from intent_claw.session.manager import SessionManager
from intent_claw.session.runtime import SessionRuntimeManager
from mtp.runtime import Instance


def test_session_runtime_manager_reuses_local_instance_per_session(tmp_path: Path) -> None:
    sessions = SessionManager(tmp_path)
    manager = SessionRuntimeManager(sessions)

    first = manager.resolve("task:alpha", execution=PatternExecutionSpec())
    second = manager.resolve("task:alpha", execution=PatternExecutionSpec())
    other = manager.resolve("task:beta", execution=PatternExecutionSpec())

    assert isinstance(first, Instance)
    assert first is second
    assert first is not other
    assert Path(first.notebook_path or "") == sessions.notebook_path("task:alpha")


def test_session_runtime_manager_honors_request_scope(tmp_path: Path) -> None:
    sessions = SessionManager(tmp_path)
    manager = SessionRuntimeManager(sessions)
    spec = PatternExecutionSpec(instance_scope="request")

    first = manager.resolve("task:alpha", execution=spec)
    second = manager.resolve("task:alpha", execution=spec)

    assert isinstance(first, Instance)
    assert isinstance(second, Instance)
    assert first is not second


def test_session_runtime_manager_rejects_session_level_sandbox(tmp_path: Path) -> None:
    sessions = SessionManager(tmp_path)
    manager = SessionRuntimeManager(
        sessions,
        sandbox_base_url="http://127.0.0.1:8100",
    )

    instance = manager.resolve("task:local", execution=PatternExecutionSpec())
    assert isinstance(instance, Instance)

    with pytest.raises(RuntimeError, match="worker --sandbox"):
        manager.resolve(
            "task:sandbox",
            execution=PatternExecutionSpec(runtime_location="sandbox"),
        )
