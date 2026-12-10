"""Handoff tools — MTP plugin registration.

Handoff is semantic: send work context to another agent and move on.
No lifecycle, no tracking, no acknowledgment.

Routing uses IOA refs.nodes (transport layer), not content fields.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.ioa.client import IOAClient
from intent_claw.ioa.models import Ref
from intent_claw.ioa.runtime import (
    TaskIOAContext,
    ensure_workspace_ioa_space,
    resolve_ioa_access_key,
    resolve_ioa_base_url,
    task_ioa_context,
)
from intent_claw.ioa.task_identity import (
    ensure_workspace_handoff_ioa_node,
    resolve_task_ioa_node_id,
)
from intent_claw.models.handoff import Handoff, HandoffRoute, HandoffTarget
from intent_claw.tools.context import set_ioa_reply_to_message_id

namespace("aide")
toolset("handoff")


async def _resolve_handoff_route(ctx: TaskIOAContext) -> HandoffRoute:
    sender_node_id = cast(str, ctx.client.node_id)
    access_key = resolve_ioa_access_key()
    receiver_node_id, receiver_token = await ensure_workspace_handoff_ioa_node(
        resolve_ioa_base_url(),
        access_key,
        ctx.workspace,
    )

    receiver = IOAClient(
        resolve_ioa_base_url(),
        node_id=receiver_node_id,
        token=receiver_token,
        access_key=access_key or None,
    )
    try:
        space = await ensure_workspace_ioa_space(receiver, ctx.workspace)
    finally:
        await receiver.close()

    ctx.client.node_id = sender_node_id
    await ensure_workspace_ioa_space(ctx.client, ctx.workspace)

    return HandoffRoute(space_id=space.id, receiver_node_id=receiver_node_id)


def _resolve_target_node_id(ctx: TaskIOAContext, task_id: str) -> str:
    node_id = resolve_task_ioa_node_id(ctx.workspace, task_id)
    if not node_id:
        raise ValueError(
            f"Task {task_id!r} has no IOA node registration in workspace {ctx.workspace!r}"
        )
    return node_id


async def _send_one(
    ctx: TaskIOAContext,
    route: HandoffRoute,
    content: Handoff,
    target_node_id: str,
) -> str:
    refs = Ref(
        messages=[ctx.reply_to_message_id] if ctx.reply_to_message_id else [],
        nodes=[target_node_id, route.receiver_node_id],
    )
    message = await ctx.client.send(
        route.space_id,
        content.model_dump(mode="json", exclude_none=True, exclude_defaults=True),
        refs=refs,
        content_type="handoff",
    )
    return message.id


@tool()
async def handoff(
    message: str = "",
    title: str = "",
    task_id: str = "",
    targets: list[dict[str, Any]] | None = None,
) -> str:
    """Hand off work to other agents. Fire and forget.

    Two modes:

    **Single target** — pass target ``task_id`` plus natural language content:
        handoff(
            message="Found SQLi in search param, need to extract creds from users table",
            title="scan /api",
            task_id="exploit-task",
        )

    **Multiple targets in parallel** — pass ``targets`` list:
        handoff(targets=[
            {"title": "scan /api", "message": "Find the vulnerable parameter.", "task_id": "recon-task"},
            {"title": "brute creds", "message": "Test whether credentials can be recovered.", "task_id": "exploit-task"},
        ])

    Each target fires an independent handoff message routed via IOA
    refs.nodes to the specified task. All targets execute in parallel.

    Args:
        message: Natural language handoff message (single-target mode).
        title: Optional short title (single-target mode).
        task_id: Target Aide task id or task name for single-target mode.
        targets: List of handoff targets for parallel dispatch. Each entry:
            title (str), message (str), task_id (str, task id or task name).
    """
    if targets is not None and not targets:
        raise ValueError("handoff targets must contain at least one target")
    if targets is not None:
        return await _handoff_multi(targets)

    if not title and not message:
        raise ValueError("handoff requires a natural language message or targets")

    async with task_ioa_context() as ctx:
        route = await _resolve_handoff_route(ctx)
        target = HandoffTarget(
            title=title,
            message=message,
            task_id=task_id,
        )
        target_node_id = _resolve_target_node_id(ctx, target.task_id)
        msg_id = await _send_one(ctx, route, target.to_handoff(), target_node_id)
        set_ioa_reply_to_message_id(msg_id)
        return f"Handed off '{title}'." if title else "Handed off message."


async def _handoff_multi(targets: list[dict[str, Any]]) -> str:
    async with task_ioa_context() as ctx:
        route = await _resolve_handoff_route(ctx)
        parsed_targets = [HandoffTarget.model_validate(target) for target in targets]

        async def _send_target(t: HandoffTarget) -> str:
            return await _send_one(
                ctx,
                route,
                t.to_handoff(),
                _resolve_target_node_id(ctx, t.task_id),
            )

        msg_ids = await asyncio.gather(*(_send_target(t) for t in parsed_targets))
        if msg_ids:
            set_ioa_reply_to_message_id(msg_ids[-1])

        names = [t.title or "(untitled)" for t in parsed_targets]
        return f"Handed off {len(parsed_targets)} targets in parallel: {', '.join(names)}"
