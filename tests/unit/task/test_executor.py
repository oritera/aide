"""Tests for task executor — session ID resolution."""

from __future__ import annotations

from datetime import date

from intent_claw.models.task import TaskRecord
from intent_claw.session.identity import DEFAULT_TASK_NAME, resolve_task_session_id


def _make_task(**overrides) -> TaskRecord:
    defaults = dict(
        id="t1",
        name="test-task",
        workspace="ws1",
        task_md="你是一个安全分析师",
        session_mode="new",
        enabled=True,
        created_at="",
        updated_at="",
    )
    defaults.update(overrides)
    return TaskRecord(**defaults)


class TestResolveSessionId:
    def test_new_mode(self) -> None:
        task = _make_task(session_mode="new")
        sid = resolve_task_session_id(task)
        assert sid.startswith("test-task:")
        assert len(sid) > len("test-task:")

    def test_persistent_mode(self) -> None:
        task = _make_task(session_mode="persistent")
        sid = resolve_task_session_id(task)
        assert sid == "test-task"

    def test_rolling_mode(self) -> None:
        task = _make_task(session_mode="rolling")
        sid = resolve_task_session_id(task)
        assert sid == f"test-task:{date.today().isoformat()}"

    def test_new_mode_unique(self) -> None:
        task = _make_task(session_mode="new")
        sid1 = resolve_task_session_id(task)
        sid2 = resolve_task_session_id(task)
        assert sid1 != sid2


class TestDefaultTaskName:
    def test_constant(self) -> None:
        assert DEFAULT_TASK_NAME == "__default__"

