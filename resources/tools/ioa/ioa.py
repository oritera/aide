"""IOA tools backed by the IOA HTTP endpoints."""

from __future__ import annotations

from typing import Any

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.ioa.runtime import resolve_ioa_base_url
from intent_claw.tools.context import get_var
from intent_core.runtime.aio import run_sync
from intent_claw.ioa.client import IOAClient
from intent_claw.ioa.models import Ref

namespace("aide")
toolset("ioa")


def _base_url(url: str = "") -> str:
    """Resolve IOA server URL.

    Priority: explicit ``url`` param > Aide tool context injected from aide.yaml.
    """
    configured = url or _str_var("ioa_base_url") or resolve_ioa_base_url()
    if not configured:
        raise RuntimeError(
            "IOA base URL is not configured. "
            "Pass url explicitly or configure claw.ioa.base_url in aide.yaml.",
        )
    return configured.rstrip("/")


def _str_var(name: str) -> str:
    v = get_var(name, "")
    return v if isinstance(v, str) else ""


async def _with_client(url: str, node_id: str | None = None) -> IOAClient:
    token = _str_var("ioa_token") or None
    access_key = _str_var("ioa_access_key") or None
    return IOAClient(
        _base_url(url),
        node_id=node_id or None,
        token=token,
        access_key=access_key,
    )


@tool()
def ioa_register_node(
    name: str,
    *,
    meta: dict[str, Any] | None = None,
    url: str = "",
) -> dict[str, Any]:
    """Register this participant as an IOA node.

    Args:
        name: Human-readable node name.
        meta: Optional structured node metadata.
        url: IOA server URL (auto-resolved from config/env if omitted).
    """

    async def _run() -> dict[str, Any]:
        client = await _with_client(url)
        try:
            access_key = _str_var("ioa_access_key")
            if not access_key:
                raise RuntimeError("IOA access key is required to register a node")
            return await client.register(access_key, name, meta=meta)
        finally:
            await client.close()

    return run_sync(_run())


@tool()
def ioa_get_node(node_id: str, *, url: str = "") -> dict[str, Any]:
    """Fetch an IOA node by ID."""

    async def _run() -> dict[str, Any]:
        client = await _with_client(url)
        try:
            node = await client.get_node(node_id)
            return node.model_dump(mode="json")
        finally:
            await client.close()

    return run_sync(_run())


@tool()
def ioa_space(
    node_id: str,
    name: str,
    description: str,
    *,
    tags: list[str] | None = None,
    url: str = "",
) -> dict[str, Any]:
    """Create or join an IOA space as the given node.

    Args:
        node_id: Caller node ID.
        name: Space name.
        description: Caller role/interest in this space.
        tags: Optional labels for ownership, workspace routing, or domain classification.
        url: IOA server URL.
    """

    async def _run() -> dict[str, Any]:
        client = await _with_client(url, node_id=node_id)
        try:
            space = await client.space(name, description, tags=tags)
            return space.model_dump(mode="json")
        finally:
            await client.close()

    return run_sync(_run())


@tool()
def ioa_get_space(space_id: str, *, url: str = "") -> dict[str, Any]:
    """Fetch IOA space membership and message count."""

    async def _run() -> dict[str, Any]:
        client = await _with_client(url)
        try:
            space = await client.get_space(space_id)
            return space.model_dump(mode="json")
        finally:
            await client.close()

    return run_sync(_run())


@tool()
def ioa_send(
    node_id: str,
    space_id: str,
    content: dict[str, Any],
    *,
    ref_messages: list[str] | None = None,
    ref_nodes: list[str] | None = None,
    url: str = "",
) -> dict[str, Any]:
    """Send an IOA message.

    Args:
        node_id: Sender node ID.
        space_id: Target space ID.
        content: Structured message content.
        ref_messages: Optional referenced message IDs.
        ref_nodes: Optional referenced node IDs.
        url: IOA server URL.
    """

    async def _run() -> dict[str, Any]:
        client = await _with_client(url, node_id=node_id)
        refs = Ref(messages=ref_messages or [], nodes=ref_nodes or [])
        try:
            message = await client.send(space_id, content, refs=refs)
            return message.model_dump(mode="json")
        finally:
            await client.close()

    return run_sync(_run())


@tool()
def ioa_read(
    node_id: str,
    space_id: str,
    *,
    message_id: str = "",
    after: str = "",
    limit: int | None = None,
    url: str = "",
) -> list[dict[str, Any]]:
    """Read IOA messages visible to a node, or a message's related context.

    Args:
        node_id: Reader node ID.
        space_id: Target space ID.
        message_id: Optional message ID. When set, returns related messages.
        after: Optional cursor message ID.
        limit: Optional maximum number of messages.
        url: IOA server URL.
    """

    async def _run() -> list[dict[str, Any]]:
        client = await _with_client(url, node_id=node_id)
        try:
            messages = await client.read(
                space_id,
                message_id or None,
                after=after or None,
                limit=limit,
            )
            return [message.model_dump(mode="json") for message in messages]
        finally:
            await client.close()

    return run_sync(_run())
