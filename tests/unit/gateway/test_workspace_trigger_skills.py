"""Unit tests for skill overlays on workspace trigger requests."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from intent_core.models.agent import AgentResponse

from intent_claw.gateway.models import TriggerRequest
from intent_claw.gateway.routes.workspace import trigger_workspace
from intent_claw.models.workspace import WorkspaceInfo


@pytest.mark.asyncio
async def test_trigger_workspace_passes_selected_skills_to_execution(tmp_path) -> None:
    skill_dir = tmp_path / "skills" / "reviewer"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: reviewer\ndescription: Review work\n---\nReview carefully.",
        encoding="utf-8",
    )

    workspace_manager = MagicMock()
    workspace_manager.get_workspace.return_value = WorkspaceInfo(name="alpha")
    workspace_manager.resolve_config_root.return_value = tmp_path
    gateway = SimpleNamespace(deliver=AsyncMock(return_value=AgentResponse(message="processed")))

    response = await trigger_workspace(
        "alpha",
        TriggerRequest(
            prompt="run analysis",
            channel="api-chat",
            session_id="session-1",
            publish_outbound=True,
            task_id="task-42",
            skills=["reviewer"],
        ),
        mgr=workspace_manager,
        gateway=gateway,
    )

    assert response == {"response": "processed"}
    request = gateway.deliver.await_args.args[0]
    assert request.task_id == "task-42"
    assert request.execution is not None
    assert request.execution.skills == ["reviewer"]
