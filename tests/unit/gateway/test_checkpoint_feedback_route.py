"""Unit tests for L2 checkpoint feedback route: POST /ioa/checkpoint/{entity_id}/feedback."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from intent_claw.ioa.models import Ref


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_repo_class(
    *,
    add_feedback_return: str = "msg-feedback-id",
    add_feedback_error: Exception | None = None,
    instances: list | None = None,
):
    """Factory for a mock CheckpointIOARepository class."""
    holder = instances if instances is not None else []

    class _Repo:
        def __init__(self, base_url: str, workspace: str, **kwargs: object) -> None:
            self.base_url = base_url
            self.workspace = workspace
            self.kwargs = kwargs
            if add_feedback_error is not None:
                self.add_feedback = AsyncMock(side_effect=add_feedback_error)
            else:
                self.add_feedback = AsyncMock(return_value=add_feedback_return)
            self.close = AsyncMock()
            holder.append(self)

    return _Repo


def _patch_ioa_url(monkeypatch, ioa_routes, url: str = "http://ioa.example"):
    monkeypatch.setattr(
        ioa_routes,
        "_resolve_ioa_base_url",
        lambda mgr, workspace: url,
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_checkpoint_feedback_records_feedback_and_resumes_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Happy path: repo.add_feedback + gateway.submit_input both called correctly."""
    from intent_claw.gateway.routes import ioa as ioa_routes

    repos: list = []
    _patch_ioa_url(monkeypatch, ioa_routes)
    monkeypatch.setattr(ioa_routes, "CheckpointIOARepository", _make_repo_class(instances=repos))

    gateway = SimpleNamespace(submit_input=AsyncMock())

    response = await ioa_routes.checkpoint_feedback(
        "eid-001",
        ioa_routes.CheckpointFeedbackRequest(
            option="Approve",
            feedback="Looks good",
            task_id="task-1",
            session_id="session-1",
        ),
        workspace="alpha",
        mgr=MagicMock(),
        gateway=gateway,
    )

    assert response.entity_id == "eid-001"
    assert response.ioa_message_id == "msg-feedback-id"
    assert response.accepted is True

    repo = repos[0]
    repo.add_feedback.assert_awaited_once_with(
        "eid-001",
        "Looks good",
        task_id="task-1",
        option="Approve",
    )
    repo.close.assert_awaited_once()

    gateway.submit_input.assert_awaited_once()
    request = gateway.submit_input.await_args.args[0]
    assert request.source == "checkpoint"
    assert request.task_id == "task-1"
    assert request.session_id == "session-1"
    assert request.resume_from_session == "session-1"
    assert request.content == "[Approve] Looks good"
    assert request.checkpoint_resume.entity_id == "eid-001"
    assert request.checkpoint_resume.resume_decision == "approve"
    assert request.ioa.reply_to_message_id == "msg-feedback-id"
    assert request.metadata == {
        "checkpoint_entity_id": "eid-001",
        "ioa_message_id": "msg-feedback-id",
    }

    # Check kwargs to submit_input
    call_kwargs = gateway.submit_input.await_args.kwargs
    assert call_kwargs["workspace"] == "alpha"
    assert call_kwargs["wait"] is False
    assert call_kwargs["publish_event"] is True


@pytest.mark.asyncio
async def test_checkpoint_feedback_requires_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty workspace should raise 400."""
    from intent_claw.gateway.routes import ioa as ioa_routes

    with pytest.raises(HTTPException) as exc_info:
        await ioa_routes.checkpoint_feedback(
            "eid-001",
            ioa_routes.CheckpointFeedbackRequest(
                option="Approve",
                feedback="ok",
                task_id="task-1",
                session_id="session-1",
            ),
            workspace="",
            mgr=MagicMock(),
            gateway=SimpleNamespace(submit_input=AsyncMock()),
        )

    assert exc_info.value.status_code == 400
    assert "workspace" in exc_info.value.detail.lower()


@pytest.mark.asyncio
async def test_checkpoint_feedback_requires_task_and_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing task_id or session_id should raise 400."""
    from intent_claw.gateway.routes import ioa as ioa_routes

    _patch_ioa_url(monkeypatch, ioa_routes)

    # Missing task_id
    with pytest.raises(HTTPException) as exc_info:
        await ioa_routes.checkpoint_feedback(
            "eid-001",
            ioa_routes.CheckpointFeedbackRequest(
                option="Approve",
                feedback="ok",
                task_id="",
                session_id="session-1",
            ),
            workspace="alpha",
            mgr=MagicMock(),
            gateway=SimpleNamespace(submit_input=AsyncMock()),
        )

    assert exc_info.value.status_code == 400
    assert "task_id" in exc_info.value.detail or "session_id" in exc_info.value.detail

    # Missing session_id
    with pytest.raises(HTTPException) as exc_info:
        await ioa_routes.checkpoint_feedback(
            "eid-001",
            ioa_routes.CheckpointFeedbackRequest(
                option="Approve",
                feedback="ok",
                task_id="task-1",
                session_id="",
            ),
            workspace="alpha",
            mgr=MagicMock(),
            gateway=SimpleNamespace(submit_input=AsyncMock()),
        )

    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_checkpoint_feedback_returns_ioa_message_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Response must include the ioa_message_id returned by the repo."""
    from intent_claw.gateway.routes import ioa as ioa_routes

    _patch_ioa_url(monkeypatch, ioa_routes)
    monkeypatch.setattr(
        ioa_routes,
        "CheckpointIOARepository",
        _make_repo_class(add_feedback_return="msg-custom-999"),
    )

    response = await ioa_routes.checkpoint_feedback(
        "eid-002",
        ioa_routes.CheckpointFeedbackRequest(
            option="Approve",
            feedback="LGTM",
            task_id="task-1",
            session_id="session-1",
        ),
        workspace="alpha",
        mgr=MagicMock(),
        gateway=SimpleNamespace(submit_input=AsyncMock()),
    )

    assert response.ioa_message_id == "msg-custom-999"


@pytest.mark.asyncio
async def test_checkpoint_feedback_propagates_ioa_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When repo.add_feedback raises, endpoint should return 502."""
    from intent_claw.gateway.routes import ioa as ioa_routes

    _patch_ioa_url(monkeypatch, ioa_routes)
    monkeypatch.setattr(
        ioa_routes,
        "CheckpointIOARepository",
        _make_repo_class(add_feedback_error=RuntimeError("IOA connection refused")),
    )

    with pytest.raises(HTTPException) as exc_info:
        await ioa_routes.checkpoint_feedback(
            "eid-001",
            ioa_routes.CheckpointFeedbackRequest(
                option="Approve",
                feedback="ok",
                task_id="task-1",
                session_id="session-1",
            ),
            workspace="alpha",
            mgr=MagicMock(),
            gateway=SimpleNamespace(submit_input=AsyncMock()),
        )

    assert exc_info.value.status_code == 502
    assert "IOA connection refused" in exc_info.value.detail


@pytest.mark.asyncio
async def test_checkpoint_feedback_non_reject_option_approves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any option other than 'Reject' results in approve decision (semantic continuation)."""
    from intent_claw.gateway.routes import ioa as ioa_routes

    _patch_ioa_url(monkeypatch, ioa_routes)
    monkeypatch.setattr(ioa_routes, "CheckpointIOARepository", _make_repo_class())

    gateway = SimpleNamespace(submit_input=AsyncMock())

    await ioa_routes.checkpoint_feedback(
        "eid-001",
        ioa_routes.CheckpointFeedbackRequest(
            option="Approve",
            feedback="Approved",
            task_id="task-1",
            session_id="session-1",
        ),
        workspace="alpha",
        mgr=MagicMock(),
        gateway=gateway,
    )

    request = gateway.submit_input.await_args.args[0]
    assert request.checkpoint_resume.resume_decision == "approve"
    assert request.checkpoint_resume.entity_id == "eid-001"


@pytest.mark.asyncio
async def test_checkpoint_feedback_reject_option_revises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the reserved 'Reject' option triggers mechanism-level revise."""
    from intent_claw.gateway.routes import ioa as ioa_routes

    _patch_ioa_url(monkeypatch, ioa_routes)
    monkeypatch.setattr(ioa_routes, "CheckpointIOARepository", _make_repo_class())

    gateway = SimpleNamespace(submit_input=AsyncMock())

    await ioa_routes.checkpoint_feedback(
        "eid-001",
        ioa_routes.CheckpointFeedbackRequest(
            option="Reject",
            feedback="Please fix the ordering",
            task_id="task-1",
            session_id="session-1",
        ),
        workspace="alpha",
        mgr=MagicMock(),
        gateway=gateway,
    )

    request = gateway.submit_input.await_args.args[0]
    assert request.checkpoint_resume.resume_decision == "revise"
    assert request.content == "[Reject] Please fix the ordering"


@pytest.mark.asyncio
async def test_checkpoint_feedback_closes_repo_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """repo.close() is always called on the happy path."""
    from intent_claw.gateway.routes import ioa as ioa_routes

    repos: list = []
    _patch_ioa_url(monkeypatch, ioa_routes)
    monkeypatch.setattr(ioa_routes, "CheckpointIOARepository", _make_repo_class(instances=repos))

    await ioa_routes.checkpoint_feedback(
        "eid-001",
        ioa_routes.CheckpointFeedbackRequest(
            option="Approve",
            feedback="ok",
            task_id="task-1",
            session_id="session-1",
        ),
        workspace="alpha",
        mgr=MagicMock(),
        gateway=SimpleNamespace(submit_input=AsyncMock()),
    )

    repos[0].close.assert_awaited_once()


@pytest.mark.asyncio
async def test_checkpoint_feedback_closes_repo_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """repo.close() is called even when add_feedback raises."""
    from intent_claw.gateway.routes import ioa as ioa_routes

    repos: list = []
    _patch_ioa_url(monkeypatch, ioa_routes)
    monkeypatch.setattr(
        ioa_routes,
        "CheckpointIOARepository",
        _make_repo_class(
            add_feedback_error=RuntimeError("boom"),
            instances=repos,
        ),
    )

    with pytest.raises(HTTPException):
        await ioa_routes.checkpoint_feedback(
            "eid-001",
            ioa_routes.CheckpointFeedbackRequest(
                option="Approve",
                feedback="ok",
                task_id="task-1",
                session_id="session-1",
            ),
            workspace="alpha",
            mgr=MagicMock(),
            gateway=SimpleNamespace(submit_input=AsyncMock()),
        )

    repos[0].close.assert_awaited_once()


@pytest.mark.asyncio
async def test_checkpoint_feedback_no_ioa_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When IOA base URL is not configured, return 503."""
    from intent_claw.gateway.routes import ioa as ioa_routes

    monkeypatch.setattr(
        ioa_routes,
        "_resolve_ioa_base_url",
        lambda mgr, workspace: "",
    )

    with pytest.raises(HTTPException) as exc_info:
        await ioa_routes.checkpoint_feedback(
            "eid-001",
            ioa_routes.CheckpointFeedbackRequest(
                option="Approve",
                feedback="ok",
                task_id="task-1",
                session_id="session-1",
            ),
            workspace="alpha",
            mgr=MagicMock(),
            gateway=SimpleNamespace(submit_input=AsyncMock()),
        )

    assert exc_info.value.status_code == 503
    assert "not configured" in exc_info.value.detail.lower()
