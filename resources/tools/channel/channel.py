"""Channel messaging tools — @toolset("channel").

Provides ``reply`` (auto-targets the originating channel) and
``send_message`` (explicit channel targeting) for agent-to-channel
communication.  Channel context (name + session_id) is injected by
the agent loop so tools only need to focus on the message content.
"""

from __future__ import annotations

from mtp.core.docgen import namespace, tool, toolset

from intent_core.runtime.aio import run_sync
from intent_claw.tools.context import (
    _current_event_bus,
    get_channel,
    get_ioa_reply_to_message_id,
    get_session_id,
    get_task_id,
    get_var,
    get_workspace_name,
    set_ioa_reply_to_message_id,
)

namespace("aide")
toolset("channel")


async def _publish_ioa_reply(content: str) -> str:
    parent_id = get_ioa_reply_to_message_id()
    task_id = get_task_id()
    workspace = get_workspace_name("default")
    base_url = str(get_var("ioa_base_url") or "").strip()
    access_key = str(get_var("ioa_access_key") or "").strip()
    if not parent_id or not task_id or not base_url:
        return ""

    from intent_claw.ioa.client import IOAClient
    from intent_claw.ioa.models import Ref
    from intent_claw.ioa.runtime import ensure_workspace_ioa_space
    from intent_claw.ioa.task_identity import ensure_task_ioa_node

    node_id, token = await ensure_task_ioa_node(base_url, access_key, workspace, task_id)
    client = IOAClient(base_url, node_id=node_id, token=token, access_key=access_key)
    try:
        space = await ensure_workspace_ioa_space(client, workspace)
        title = next((line.strip().lstrip("#").strip() for line in content.splitlines() if line.strip()), "")
        message = await client.send(
            space.id,
            content={
                "title": (title or "AI reply")[:160],
                "text": content,
            },
            refs=Ref(messages=[parent_id]),
        )
        set_ioa_reply_to_message_id(message.id)
        return message.id
    finally:
        await client.close()


@tool()
def reply(content: str) -> str:
    """Reply to the current conversation channel.

    Sends a message back to the channel and chat that initiated the
    current conversation turn.  Channel and session_id are resolved
    automatically from the message context — no need to specify them.

    Args:
        content: Message content to send.
    """
    from intent_core.models.event import ClawOutboundEvent

    bus = _current_event_bus.get()
    if bus is None:
        return "Error: no event bus available"
    channel = get_channel()
    session_id = get_session_id()
    if not channel:
        return "Error: no active channel context — reply is unavailable outside message handling"

    bus.publish(ClawOutboundEvent(
        channel=channel,
        session_id=session_id or "default",
        content=content,
    ))
    try:
        run_sync(bus.flush(), timeout=1.0)
    except Exception:
        pass
    try:
        run_sync(_publish_ioa_reply(content), timeout=10.0)
    except Exception:
        return f"Replied to {channel}" + (f"/{session_id}" if session_id else "") + " (IOA publish failed)"
    return f"Replied to {channel}" + (f"/{session_id}" if session_id else "")


@tool()
def send_message(channel: str, content: str, *, session_id: str = "") -> str:
    """Send a message to a specific channel.

    Unlike ``reply``, this lets you target any registered channel and
    chat explicitly — useful for cross-channel notifications or
    broadcasting.

    Args:
        channel: Target channel name (e.g. "telegram", "feishu", "dingtalk").
        content: Message content to send.
        session_id: Optional session/thread ID within the channel.
    """
    from intent_core.models.event import ClawOutboundEvent

    bus = _current_event_bus.get()
    if bus is None:
        return "Error: no event bus available — cannot send to channel"

    bus.publish(ClawOutboundEvent(
        channel=channel,
        session_id=session_id,
        content=content,
    ))
    try:
        run_sync(bus.flush(), timeout=1.0)
    except Exception:
        pass
    return f"Sent to {channel}" + (f"/{session_id}" if session_id else "")
