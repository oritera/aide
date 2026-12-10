"""Team tools — IOA-native collaboration in the workspace message space.

Team is an application-layer label on messages. IOA space and node binding
remain transport mechanics.
"""

from __future__ import annotations

import logging

from pydantic import BaseModel, ConfigDict

from intent_claw.ioa.protocols import TeamMessageContent
from intent_claw.ioa.runtime import (
    ensure_workspace_ioa_space,
    optional_task_ioa_context,
)
from intent_claw.ioa.task_identity import resolve_task_from_ioa_node
from intent_claw.models.types import JsonObject
from intent_claw.tools.context import require_mtp_tool_invocation

log = logging.getLogger(__name__)


class TeamMemberView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str


class TeamDiscoveryView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = ""
    role: str = ""
    service: str = ""

    def compact_payload(self) -> JsonObject:
        return {
            key: value for key, value in self.model_dump(mode="json").items() if value
        }


async def do_team_create(name: str, description: str = "") -> str:
    require_mtp_tool_invocation("aide", "team", "team_create")
    async with optional_task_ioa_context() as ctx:
        if ctx is None:
            return "IOA task context required."
        await ensure_workspace_ioa_space(ctx.client, ctx.workspace)
        return f"Team '{name}' ready."


async def do_team_send(team: str, message: str) -> str:
    require_mtp_tool_invocation("aide", "team", "team_send")
    async with optional_task_ioa_context() as ctx:
        if ctx is None:
            return "IOA task context required."
        space = await ensure_workspace_ioa_space(ctx.client, ctx.workspace)
        await ctx.client.send(
            space.id,
            TeamMessageContent.from_text(message, team=team).to_payload(),
            content_type="team",
        )
        return f"Sent to team '{team}'."


async def do_team_read(team: str, limit: int = 20) -> list[JsonObject]:
    require_mtp_tool_invocation("aide", "team", "team_read")
    async with optional_task_ioa_context() as ctx:
        if ctx is None:
            return []
        space = await ensure_workspace_ioa_space(ctx.client, ctx.workspace)
        messages = await ctx.client.read(space.id, all=True)
        payloads: list[JsonObject] = []
        for message in messages:
            if (message.content_type or message.content.get("type")) != "team":
                continue
            content = TeamMessageContent.model_validate(message.content)
            if content.team == team:
                payloads.append(content.to_payload())
        return payloads[-limit:] if limit > 0 else payloads


async def do_team_members(team: str) -> list[JsonObject]:
    require_mtp_tool_invocation("aide", "team", "team_members")
    async with optional_task_ioa_context() as ctx:
        if ctx is None:
            return []
        space = await ensure_workspace_ioa_space(ctx.client, ctx.workspace)
        members: list[JsonObject] = []
        for node in space.nodes:
            task = resolve_task_from_ioa_node(node.id)
            if task is not None:
                members.append(
                    TeamMemberView(task_id=task.task_id).model_dump(mode="json")
                )
        return members


async def do_team_discover(role: str = "", service: str = "") -> list[JsonObject]:
    require_mtp_tool_invocation("aide", "team", "team_discover")
    async with optional_task_ioa_context() as ctx:
        if ctx is None:
            return []
        role_filter = role.strip()
        service_filter = service.strip()
        results: list[JsonObject] = []
        for node in await ctx.client.list_nodes():
            meta = node.meta or {}
            if str(meta.get("workspace") or "") != ctx.workspace:
                continue
            if role_filter and str(meta.get("role") or "") != role_filter:
                continue
            if service_filter and str(meta.get("service") or "") != service_filter:
                continue
            results.append(
                TeamDiscoveryView(
                    task_id=str(meta.get("task_id") or ""),
                    role=str(meta.get("role") or ""),
                    service=str(meta.get("service") or ""),
                ).compact_payload()
            )
        return results
