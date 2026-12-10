"""IOA proxy + L2 protocol endpoints.

The browser talks to IOA through the gateway so deployments can expose a single
public origin while preserving the IOA server's native HTTP API.

L2 protocol endpoints provide atomic operations for human-facing forum topics
and checkpoint feedback that compose IOA primitives with execution side effects.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from intent_claw.gateway.deps import get_gateway, get_workspace_manager
from intent_claw.gateway.skill_selection import resolve_workspace_skill_names
from intent_claw.ingress.gateway import ExecutionGateway
from intent_claw.ioa.client import IOAClient
from intent_claw.ioa.models import Ref
from intent_claw.ioa.task_identity import (
    ensure_task_ioa_node,
    ensure_workspace_human_ioa_node,
    resolve_workspace_ioa_token,
)
from intent_claw.ioa.runtime import (
    ensure_workspace_ioa_space,
    ioa_access_key_from_config,
    ioa_base_url_from_config,
    ioa_token_from_config,
)
from intent_claw.models.workspace import WorkspaceRuntimeMode
from intent_claw.models.execution import ExecutionRequest, ExecutorSpec
from intent_claw.models.ioa_context import IOARequestContext
from intent_claw.models.checkpoint import CheckpointReply, checkpoint_reply_decision
from intent_core.models.checkpoint import Checkpoint
from intent_claw.tools.checkpoint import CheckpointIOARepository
from intent_claw.task.manager import TaskManager
from intent_claw.workspace.manager import WorkspaceManager

ioa_router = APIRouter(tags=["ioa"])

_HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-connection",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
}
_RESPONSE_SKIP_HEADERS = _HOP_BY_HOP_HEADERS | {"content-length", "date", "server"}

_stats: dict[str, Any] = {
    "request_count": 0,
    "error_count": 0,
    "last_status": None,
    "last_error": "",
    "last_activity": "",
}
_ioa_clients: dict[str, httpx.AsyncClient] = {}
_ioa_gateway_tokens: dict[str, str] = {}


class IoaProxyStatus(BaseModel):
    connected: bool = False
    base_url: str = ""
    proxy_base_url: str = "/ioa"
    request_count: int = 0
    error_count: int = 0
    last_status: int | None = None
    last_error: str = ""
    last_activity: str = ""
    space_count: int | None = None
    workspace_space_count: int | None = None
    message_count: int | None = None


class IoaSpaceSummary(BaseModel):
    id: str = ""
    name: str = ""
    tags: list[str] = Field(default_factory=list)
    message_count: int = 0


# ── L2 Forum: topic ──


class ForumTopicRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str
    task_id: str
    skills: list[str] = Field(default_factory=list)
    executor: ExecutorSpec = Field(default_factory=ExecutorSpec)


class ForumReplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_message_id: str
    prompt: str
    target_task_ids: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    executor: ExecutorSpec = Field(default_factory=ExecutorSpec)


class ForumTopicResponse(BaseModel):
    message_id: str
    session_id: str
    session_ids: list[str] = Field(default_factory=list)
    detail: str = ""


# ── L2 Protocol: Checkpoint ──


class CheckpointFeedbackRequest(BaseModel):
    option: str = ""
    feedback: str = ""
    task_id: str
    session_id: str


class CheckpointFeedbackResponse(BaseModel):
    entity_id: str
    ioa_message_id: str = ""
    accepted: bool = False


@ioa_router.get("/ioa/status", response_model=IoaProxyStatus)
async def ioa_status(
    workspace: str = "",
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> IoaProxyStatus:
    base_url = _resolve_ioa_base_url(mgr, workspace)
    status = IoaProxyStatus(
        connected=False,
        base_url=base_url,
        request_count=int(_stats.get("request_count") or 0),
        error_count=int(_stats.get("error_count") or 0),
        last_status=_stats.get("last_status"),
        last_error=str(_stats.get("last_error") or ""),
        last_activity=str(_stats.get("last_activity") or ""),
    )
    if not base_url:
        status.last_error = status.last_error or "IOA base URL is not configured"
        return status

    try:
        spaces = await _list_spaces(
            base_url,
            _resolve_ioa_token(mgr, workspace),
            _resolve_ioa_access_key(mgr),
        )
    except Exception as exc:
        status.last_error = str(exc)
        _stats["last_error"] = status.last_error
        return status

    status.connected = True
    status.last_error = ""
    _stats["last_status"] = 200
    _stats["last_error"] = ""
    _stats["last_activity"] = datetime.now(timezone.utc).isoformat()
    status.space_count = len(spaces)
    status.workspace_space_count = sum(
        1 for space in spaces if _is_workspace_space(space.name, workspace, space.tags)
    )
    status.message_count = sum(space.message_count for space in spaces)
    return status


# ── L2 Forum: topic ──


@ioa_router.post("/ioa/forum/topic", response_model=ForumTopicResponse)
async def create_forum_topic(
    body: ForumTopicRequest,
    workspace: str = "",
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
) -> ForumTopicResponse:
    """Create a human root topic and start a task inside that IOA thread."""
    workspace_name = workspace.strip()
    if not workspace_name:
        raise HTTPException(status_code=400, detail="workspace is required")
    task_id = body.task_id.strip()
    if not task_id:
        raise HTTPException(status_code=400, detail="task_id is required")
    if not body.prompt.strip():
        raise HTTPException(status_code=400, detail="prompt is required")

    tm = _forum_task_manager(workspace_name, mgr, gateway)
    task = tm._store.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"Task {task_id!r} not found")
    if not task.enabled:
        raise HTTPException(
            status_code=409,
            detail=f"Task {task.name!r} is disabled. Enable it before running.",
        )
    try:
        skills = resolve_workspace_skill_names(mgr, workspace_name, body.skills)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    base_url = _resolve_ioa_base_url(mgr, workspace_name)
    if not base_url:
        raise HTTPException(status_code=503, detail="IOA base URL is not configured")

    client = _new_ioa_client(base_url, mgr)
    try:
        human_node_id, human_token = await ensure_workspace_human_ioa_node(
            base_url,
            _resolve_ioa_access_key(mgr),
            workspace_name,
        )
        client.set_identity(human_node_id, human_token)
        space = await ensure_workspace_ioa_space(client, workspace_name)
        root = await client.send(
            space.id,
            content={
                "title": _forum_topic_title(body.prompt),
                "text": body.prompt,
            },
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"Forum topic creation failed: {exc}"
        ) from exc
    finally:
        await client.close()

    try:
        result = await tm.run(
            task_id,
            source_data=body.prompt,
            executor=body.executor,
            trigger="forum",
            source="forum",
            channel="task",
            wait=False,
            skills=skills,
            ioa=IOARequestContext(reply_to_message_id=root.id),
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return ForumTopicResponse(
        message_id=root.id,
        session_id=result["session_id"],
        session_ids=[result["session_id"]],
        detail="Forum topic accepted and task running in background",
    )


@ioa_router.post("/ioa/forum/reply", response_model=ForumTopicResponse)
async def create_forum_reply(
    body: ForumReplyRequest,
    workspace: str = "",
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
) -> ForumTopicResponse:
    """Append a human reply to an existing IOA thread and start a task there."""
    workspace_name = workspace.strip()
    if not workspace_name:
        raise HTTPException(status_code=400, detail="workspace is required")
    task_ids = list(dict.fromkeys(task_id.strip() for task_id in body.target_task_ids if task_id.strip()))
    if not task_ids:
        raise HTTPException(status_code=400, detail="target_task_ids is required")
    parent_message_id = body.parent_message_id.strip()
    if not parent_message_id:
        raise HTTPException(status_code=400, detail="parent_message_id is required")
    if not body.prompt.strip():
        raise HTTPException(status_code=400, detail="prompt is required")

    try:
        skills = resolve_workspace_skill_names(mgr, workspace_name, body.skills)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    tm = _forum_task_manager(workspace_name, mgr, gateway)
    for task_id in task_ids:
        task = tm._store.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail=f"Task {task_id!r} not found")
        if not task.enabled:
            raise HTTPException(
                status_code=409,
                detail=f"Task {task.name!r} is disabled. Enable it before running.",
            )

    base_url = _resolve_ioa_base_url(mgr, workspace_name)
    if not base_url:
        raise HTTPException(status_code=503, detail="IOA base URL is not configured")

    client = _new_ioa_client(base_url, mgr)
    try:
        access_key = _resolve_ioa_access_key(mgr)
        target_node_ids = [
            (await ensure_task_ioa_node(base_url, access_key, workspace_name, task_id))[0]
            for task_id in task_ids
        ]
        human_node_id, human_token = await ensure_workspace_human_ioa_node(
            base_url,
            access_key,
            workspace_name,
        )
        client.set_identity(human_node_id, human_token)
        space = await ensure_workspace_ioa_space(client, workspace_name)
        reply = await client.send(
            space.id,
            content={
                "title": _forum_topic_title(body.prompt),
                "text": body.prompt,
            },
            refs=Ref(messages=[parent_message_id], nodes=target_node_ids),
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"Forum reply creation failed: {exc}"
        ) from exc
    finally:
        await client.close()

    session_ids: list[str] = []
    try:
        for task_id in task_ids:
            result = await tm.run(
                task_id,
                source_data=body.prompt,
                executor=body.executor,
                trigger="forum",
                source="forum",
                channel="task",
                wait=False,
                skills=skills,
                ioa=IOARequestContext(reply_to_message_id=reply.id),
            )
            session_id = result.get("session_id") if isinstance(result, dict) else ""
            if session_id:
                session_ids.append(str(session_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return ForumTopicResponse(
        message_id=reply.id,
        session_id=session_ids[0] if session_ids else "",
        session_ids=session_ids,
        detail="Forum reply accepted and task running in background",
    )


# ── L2 Checkpoint: feedback ──


@ioa_router.post(
    "/ioa/checkpoint/{entity_id}/feedback",
    response_model=CheckpointFeedbackResponse,
)
async def checkpoint_feedback(
    entity_id: str,
    body: CheckpointFeedbackRequest,
    workspace: str = "",
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
) -> CheckpointFeedbackResponse:
    """L2 atomic: record checkpoint feedback in IOA + resume task session.

    The human selects an option and optionally writes supplementary intent.
    Only the reserved "Reject" option triggers a mechanism-level rollback.
    All other feedback continues execution — the AI reads the option + text
    as semantic guidance.
    """
    workspace_name = workspace.strip()
    if not workspace_name:
        raise HTTPException(status_code=400, detail="workspace is required")
    task_id = body.task_id.strip()
    session_id = body.session_id.strip()
    if not task_id or not session_id:
        raise HTTPException(status_code=400, detail="task_id and session_id are required")

    reply = CheckpointReply(option=body.option, text=body.feedback)
    decision = checkpoint_reply_decision(reply)

    base_url = _resolve_ioa_base_url(mgr, workspace_name)
    if not base_url:
        raise HTTPException(status_code=503, detail="IOA base URL is not configured")

    option_text = body.option.strip()
    feedback_text = body.feedback.strip()
    resume_text = _checkpoint_feedback_text(option_text, feedback_text)

    ioa_message_id = ""
    repo = _new_checkpoint_repo(base_url, workspace_name, mgr)
    try:
        result = await repo.add_feedback(
            entity_id,
            feedback_text,
            task_id=task_id,
            option=option_text,
        )
        ioa_message_id = result or ""
    except Exception as exc:
        raise HTTPException(
            status_code=502, detail=f"Checkpoint feedback failed: {exc}"
        ) from exc
    finally:
        await repo.close()

    await gateway.submit_input(
        ExecutionRequest(
            source="checkpoint",
            ingress_kind="internal",
            interaction_mode="task",
            channel="checkpoint",
            session_id=session_id,
            content=resume_text,
            publish_outbound=False,
            task_id=task_id,
            resume_from_session=session_id,
            checkpoint_resume=Checkpoint(
                entity_id=entity_id,
                resume_decision=decision,
            ),
            ioa=IOARequestContext(reply_to_message_id=ioa_message_id),
            metadata={
                "checkpoint_entity_id": entity_id,
                "ioa_message_id": ioa_message_id,
            },
        ),
        workspace=workspace_name,
        wait=False,
        publish_event=True,
    )

    return CheckpointFeedbackResponse(
        entity_id=entity_id,
        ioa_message_id=ioa_message_id,
        accepted=True,
    )


def _checkpoint_feedback_text(option: str, feedback: str) -> str:
    option = option.strip()
    feedback = feedback.strip()
    if option and feedback:
        return f"[{option}] {feedback}"
    if option:
        return f"[{option}]"
    return feedback


# ── L2 Swarm: dispatch ──


class SwarmDispatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str
    target_node_ids: list[str] = Field(default_factory=list)
    targets: list[str] = Field(default_factory=list)
    parent_message_id: str = ""


class SwarmDispatchResponse(BaseModel):
    message_id: str
    detail: str = ""


@ioa_router.post("/ioa/swarm/dispatch", response_model=SwarmDispatchResponse)
async def swarm_dispatch(
    body: SwarmDispatchRequest,
    workspace: str = "",
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> SwarmDispatchResponse:
    """Dispatch a task to swarm nodes.

    Two modes:
    - **Targeted**: set ``target_node_ids`` to dispatch to specific nodes.
    - **Broadcast**: omit ``target_node_ids`` to post an objective to the
      entire space. All idle nodes with ``task:true`` routing will pick it up
      and self-organize into a tactical squad.
    """
    workspace_name = workspace.strip()
    if not workspace_name:
        raise HTTPException(status_code=400, detail="workspace is required")
    if not body.prompt.strip():
        raise HTTPException(status_code=400, detail="prompt is required")

    base_url = _resolve_ioa_base_url(mgr, workspace_name)
    if not base_url:
        raise HTTPException(status_code=503, detail="IOA base URL is not configured")

    client = _new_ioa_client(base_url, mgr)
    try:
        human_node_id, human_token = await ensure_workspace_human_ioa_node(
            base_url,
            _resolve_ioa_access_key(mgr),
            workspace_name,
        )
        client.set_identity(human_node_id, human_token)
        space = await ensure_workspace_ioa_space(client, workspace_name)
        content: dict[str, object] = {"content": body.prompt, "task": True}
        if body.targets:
            content["targets"] = body.targets
        refs = Ref(
            nodes=body.target_node_ids,
            messages=[body.parent_message_id] if body.parent_message_id.strip() else [],
        )
        msg = await client.send(space.id, content=content, refs=refs, content_type="swarm")
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"Swarm dispatch failed: {exc}"
        ) from exc
    finally:
        await client.close()

    return SwarmDispatchResponse(
        message_id=msg.id,
        detail="Swarm task dispatched",
    )


@ioa_router.api_route(
    "/ioa/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def proxy_ioa(
    path: str,
    request: Request,
    workspace: str = "",
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> Response:
    base_url = _resolve_ioa_base_url(mgr, workspace)
    if not base_url:
        raise HTTPException(status_code=503, detail="IOA base URL is not configured")

    upstream_url = f"/{path.lstrip('/')}"
    if request.url.query:
        upstream_url = f"{upstream_url}?{request.url.query}"

    headers = {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in _HOP_BY_HOP_HEADERS
    }
    body = await request.body()
    _stats["request_count"] = int(_stats.get("request_count") or 0) + 1
    _stats["last_activity"] = datetime.now(timezone.utc).isoformat()

    try:
        upstream = await _request_ioa(
            base_url,
            _resolve_ioa_token(mgr, workspace),
            _resolve_ioa_access_key(mgr),
            request.method,
            upstream_url,
            content=body if body else None,
            headers=headers,
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        _stats["error_count"] = int(_stats.get("error_count") or 0) + 1
        _stats["last_error"] = str(exc)
        raise HTTPException(status_code=502, detail=f"IOA proxy failed: {exc}") from exc

    _stats["last_status"] = upstream.status_code
    if upstream.status_code >= 400:
        _stats["error_count"] = int(_stats.get("error_count") or 0) + 1
        _stats["last_error"] = f"Upstream returned HTTP {upstream.status_code}"
    elif _stats.get("last_error"):
        _stats["last_error"] = ""

    response_headers = {
        key: value
        for key, value in upstream.headers.items()
        if key.lower() not in _RESPONSE_SKIP_HEADERS
    }
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers,
        media_type=upstream.headers.get("content-type"),
    )


def _resolve_ioa_base_url(mgr: WorkspaceManager, workspace: str = "") -> str:
    runtime = mgr.get_runtime_state(workspace) if workspace else mgr.runtime_state
    if (
        runtime is not None
        and runtime.mode == WorkspaceRuntimeMode.IOA
        and runtime.port
    ):
        return f"http://{_client_host(runtime.host)}:{runtime.port}"

    return ioa_base_url_from_config(mgr.config)


def _resolve_ioa_token(mgr: WorkspaceManager, workspace: str = "") -> str:
    token = ioa_token_from_config(mgr.config)
    if isinstance(token, str) and token.strip():
        return token.strip()
    return resolve_workspace_ioa_token(workspace, "human") if workspace.strip() else ""


def _resolve_ioa_access_key(mgr: WorkspaceManager) -> str:
    access_key = ioa_access_key_from_config(mgr.config)
    return access_key if isinstance(access_key, str) else ""


def _new_ioa_client(base_url: str, mgr: WorkspaceManager) -> IOAClient:
    token = _resolve_ioa_token(mgr)
    access_key = _resolve_ioa_access_key(mgr) or None
    return (
        IOAClient(base_url, token=token, access_key=access_key)
        if token
        else IOAClient(base_url, access_key=access_key)
    )


def _new_checkpoint_repo(
    base_url: str,
    workspace_name: str,
    mgr: WorkspaceManager,
) -> CheckpointIOARepository:
    token = _resolve_ioa_token(mgr)
    access_key = _resolve_ioa_access_key(mgr)
    return (
        CheckpointIOARepository(base_url, workspace_name, token=token, access_key=access_key)
        if token
        else CheckpointIOARepository(base_url, workspace_name, access_key=access_key)
    )


def _forum_task_manager(
    workspace: str,
    mgr: WorkspaceManager,
    gateway: ExecutionGateway,
) -> TaskManager:
    if mgr.get_workspace(workspace) is None:
        raise HTTPException(status_code=404, detail=f"Workspace '{workspace}' not found")
    return TaskManager(
        gateway,
        workspace_name=workspace,
        config_root=mgr.resolve_config_root(workspace),
        data_root=mgr.resolve_data_root(workspace),
        cron_scheduler=mgr.cron_scheduler,
    )


def _forum_topic_title(prompt: str) -> str:
    title = next(
        (line.strip() for line in prompt.splitlines() if line.strip()),
        "Forum topic",
    )
    return title[:160]


def _ioa_client(base_url: str, token: str = "") -> httpx.AsyncClient:
    key = f"{base_url.rstrip('/')}\0{token}"
    client = _ioa_clients.get(key)
    if client is None or client.is_closed:
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=30.0, trust_env=False, headers=headers,
        )
        _ioa_clients[key] = client
    return client


async def _request_ioa(
    base_url: str,
    token: str,
    access_key: str,
    method: str,
    url: str,
    **kwargs: Any,
) -> httpx.Response:
    resp = await _ioa_client(base_url, token).request(method, url, **kwargs)
    if resp.status_code != 401 or not access_key:
        return resp

    fresh_token = await _register_gateway_ioa_token(base_url, access_key, force=True)
    if not fresh_token or fresh_token == token:
        return resp
    return await _ioa_client(base_url, fresh_token).request(method, url, **kwargs)


async def _list_spaces(
    base_url: str,
    token: str = "",
    access_key: str = "",
) -> list[IoaSpaceSummary]:
    resp = await _request_ioa(base_url, token, access_key, "GET", "/spaces", timeout=5.0)
    resp.raise_for_status()
    raw_spaces = [item for item in resp.json() if isinstance(item, dict)]
    return [
        IoaSpaceSummary.model_validate(_compact_space(space, include_nodes=False))
        for space in raw_spaces
    ]


async def _register_gateway_ioa_token(
    base_url: str,
    access_key: str,
    *,
    force: bool = False,
) -> str:
    normalized_base_url = base_url.rstrip("/")
    cache_key = f"{normalized_base_url}\0{access_key}"
    if not force:
        cached = _ioa_gateway_tokens.get(cache_key)
        if cached:
            return cached

    async with httpx.AsyncClient(
        base_url=normalized_base_url,
        timeout=5.0,
        trust_env=False,
    ) as client:
        resp = await client.post(
            "/auth/register",
            json={
                "name": "aide-gateway",
                "access_key": access_key,
                "meta": {"component": "aide-gateway"},
            },
        )
        resp.raise_for_status()
        data = resp.json()

    token = str(data.get("token") or "")
    if token:
        _ioa_gateway_tokens[cache_key] = token
    return token


def _compact_space(space: dict[str, Any], *, include_nodes: bool) -> dict[str, Any]:
    return {
        "id": str(space.get("id") or ""),
        "name": str(space.get("name") or ""),
        "tags": _space_tags(space),
        "nodes": space.get("nodes")
        if include_nodes and isinstance(space.get("nodes"), list)
        else [],
        "message_count": _int_value(space.get("message_count")),
    }



def _int_value(value: Any) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def _client_host(host: str) -> str:
    value = (host or "").strip()
    if value in {"", "0.0.0.0", "::", "[::]"}:
        return "127.0.0.1"
    if ":" in value and not (value.startswith("[") and value.endswith("]")):
        return f"[{value}]"
    return value


def _space_tags(space: dict[str, Any]) -> list[str]:
    raw = space.get("tags")
    if not isinstance(raw, list):
        return []
    tags: list[str] = []
    for item in raw:
        tag = str(item).strip()
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def _is_workspace_space(
    name: str, workspace: str = "", tags: list[str] | None = None
) -> bool:
    from intent_claw.ioa.runtime import workspace_ioa_space_name

    tags = tags or []
    if workspace and f"workspace:{workspace}" in tags and "workspace" in tags:
        return True
    if workspace:
        return name == workspace_ioa_space_name(workspace)
    return name.startswith("aide.workspace.")
