"""Runtime helpers for binding Aide task execution to IOA transport."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, AsyncIterator

from intent_config import AideConfig
from intent_claw.ioa.client import IOAClient
from intent_claw.ioa.models import SpaceInfo
from intent_claw.ioa.task_identity import ensure_task_ioa_node
from intent_claw.tools.context import (
    _current_ioa_client,
    get_ioa_client,
    get_ioa_reply_to_message_id,
    get_task_id,
    get_var,
    get_workspace_name,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


WORKSPACE_SPACE_PREFIX = "aide.workspace."


@dataclass(slots=True)
class TaskIOAContext:
    client: IOAClient
    workspace: str
    task_id: str
    reply_to_message_id: str = ""
    owned: bool = False


def ioa_base_url_from_config(config: AideConfig) -> str:
    return config.claw.ioa.base_url.strip().rstrip("/")


def ioa_token_from_config(config: AideConfig) -> str:
    return (config.claw.ioa.token or "").strip()


def ioa_access_key_from_config(config: AideConfig) -> str:
    return (config.claw.ioa.access_key or "").strip()


def _active_ioa_client() -> IOAClient | None:
    client = _current_ioa_client.get(None)
    if client is not None:
        return client
    from mtp.runtime import ToolCallBlockedError

    try:
        return get_ioa_client()
    except ToolCallBlockedError:
        return None


def resolve_ioa_base_url() -> str:
    value = str(get_var("ioa_base_url") or "").strip()
    if value:
        return value.rstrip("/")
    client = _active_ioa_client()
    url = str(getattr(client, "base_url", "") or "").strip().rstrip("/")
    if url:
        return url
    try:
        from intent_config import ConfigManager
        return ioa_base_url_from_config(ConfigManager().config)
    except Exception:
        return ""


def resolve_ioa_token() -> str:
    value = str(get_var("ioa_token") or "").strip()
    if value:
        return value
    client = _active_ioa_client()
    return str(getattr(client, "token", "") or "").strip()


def resolve_ioa_access_key() -> str:
    value = str(get_var("ioa_access_key") or "").strip()
    if value:
        return value
    client = _active_ioa_client()
    ak = str(getattr(client, "access_key", "") or "").strip()
    if ak:
        return ak
    try:
        from intent_config import ConfigManager
        return ioa_access_key_from_config(ConfigManager().config)
    except Exception:
        return ""


def workspace_ioa_space_name(workspace: str) -> str:
    workspace = workspace.strip() or "default"
    return f"{WORKSPACE_SPACE_PREFIX}{workspace}"


def ioa_space_tags(workspace: str, kind: str = "", *extra: str) -> list[str]:
    workspace = workspace.strip() or "default"
    values = ["aide", f"workspace:{workspace}", kind, *extra]
    tags: list[str] = []
    for value in values:
        tag = value.strip()
        if tag and tag not in tags:
            tags.append(tag)
    return tags


async def ensure_workspace_ioa_space(
    client: IOAClient,
    workspace: str,
    *,
    description: str = "",
    tags: "Sequence[str] | None" = None,
) -> SpaceInfo:
    workspace = workspace.strip() or "default"
    return await client.space(
        workspace_ioa_space_name(workspace),
        description or f"Workspace message space for {workspace}",
        tags=tags or ioa_space_tags(workspace, "workspace"),
    )


@asynccontextmanager
async def task_ioa_context() -> AsyncIterator[TaskIOAContext]:
    ctx = await _open_task_ioa_context(required=True)
    try:
        yield ctx
    finally:
        if ctx.owned:
            await ctx.client.close()


@asynccontextmanager
async def optional_task_ioa_context() -> AsyncIterator[TaskIOAContext | None]:
    ctx = await _open_task_ioa_context(required=False)
    try:
        yield ctx
    finally:
        if ctx is not None and ctx.owned:
            await ctx.client.close()


async def _open_task_ioa_context(*, required: bool) -> TaskIOAContext | None:
    workspace = get_workspace_name(default="default")
    task_id = get_task_id()
    if not task_id:
        if required:
            raise RuntimeError("IOA task context required")
        return None

    url = resolve_ioa_base_url()
    if not url:
        if required:
            raise RuntimeError("IOA is not configured")
        return None

    existing = get_ioa_client()
    if existing is not None:
        node_id, token = await ensure_task_ioa_node(url, resolve_ioa_access_key(), workspace, task_id)
        existing.set_identity(node_id, token)
        return TaskIOAContext(
            client=existing,
            workspace=workspace,
            task_id=task_id,
            reply_to_message_id=get_ioa_reply_to_message_id(),
            owned=False,
        )

    access_key = resolve_ioa_access_key()
    node_id, token = await ensure_task_ioa_node(url, access_key, workspace, task_id)
    client = IOAClient(url, node_id=node_id, token=token, access_key=access_key)
    return TaskIOAContext(
        client=client,
        workspace=workspace,
        task_id=task_id,
        reply_to_message_id=get_ioa_reply_to_message_id(),
        owned=True,
    )
