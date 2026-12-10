"""Unit tests for task execution routes."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from intent_claw.models.task import TaskRunRequest


def test_task_router_does_not_define_handoff_endpoints() -> None:
    from intent_claw.gateway.routes.tasks import task_router

    assert all("handoff" not in route.path for route in task_router.routes)


@pytest.mark.asyncio
async def test_run_task_passes_selected_skills_to_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from intent_claw.gateway.routes import tasks as task_routes
    from intent_claw.gateway.routes.tasks import run_task

    task = SimpleNamespace(id="task-1", name="Builder", enabled=True)
    run = AsyncMock(return_value={"session_id": "Builder:manual"})
    task_manager = SimpleNamespace(
        _store=SimpleNamespace(get=lambda task_id: task),
        run=run,
    )

    monkeypatch.setattr(
        task_routes,
        "_get_task_manager",
        lambda name, mgr, gateway, cron_scheduler=None: task_manager,
    )
    monkeypatch.setattr(
        task_routes,
        "resolve_workspace_skill_names",
        lambda mgr, workspace, names: [name.strip() for name in names if name.strip()],
    )

    response = await run_task(
        "alpha",
        "task-1",
        TaskRunRequest(source_data="Build it", skills=["reviewer"]),
        mgr=MagicMock(),
        gateway=MagicMock(),
    )

    assert response.session_id == "Builder:manual"
    run.assert_awaited_once()
    assert run.await_args.args == ("task-1",)
    assert run.await_args.kwargs["source_data"] == "Build it"
    assert run.await_args.kwargs["skills"] == ["reviewer"]
    assert run.await_args.kwargs["trigger"] == "manual"


@pytest.mark.asyncio
async def test_run_task_rejects_unknown_skill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException

    from intent_claw.gateway.routes import tasks as task_routes
    from intent_claw.gateway.routes.tasks import run_task

    task = SimpleNamespace(id="task-1", name="Builder", enabled=True)
    task_manager = SimpleNamespace(_store=SimpleNamespace(get=lambda task_id: task))

    def _raise_unknown_skill(mgr: object, workspace: str, names: list[str]) -> list[str]:
        raise ValueError("Unknown workspace skill: missing")

    monkeypatch.setattr(
        task_routes,
        "_get_task_manager",
        lambda name, mgr, gateway, cron_scheduler=None: task_manager,
    )
    monkeypatch.setattr(
        task_routes,
        "resolve_workspace_skill_names",
        _raise_unknown_skill,
    )

    with pytest.raises(HTTPException) as exc_info:
        await run_task(
            "alpha",
            "task-1",
            TaskRunRequest(source_data="Build it", skills=["missing"]),
            mgr=MagicMock(),
            gateway=MagicMock(),
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Unknown workspace skill: missing"
