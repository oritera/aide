"""Per-channel webhook routes with signature verification."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from intent_claw.gateway.deps import get_channel_manager
from intent_claw.ingress.channel_manager import ChannelManager

webhook_router = APIRouter(tags=["webhooks"])


@webhook_router.post("/webhooks/{channel_name}")
async def channel_webhook(
    channel_name: str,
    request: Request,
    cm: ChannelManager = Depends(get_channel_manager),
):
    """Route webhook to the specific channel with signature verification."""
    channel = cm._channels.get(channel_name)
    if channel is None:
        raise HTTPException(404, f"Channel '{channel_name}' not registered")

    if channel.webhook_path is None:
        raise HTTPException(400, f"Channel '{channel_name}' does not support webhooks")

    body = await request.body()
    headers = dict(request.headers)

    if not await channel.verify_webhook(headers, body):
        raise HTTPException(403, "Invalid webhook signature")

    result = await channel.handle_webhook(headers, body)
    return result
