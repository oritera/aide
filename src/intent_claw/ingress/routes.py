"""Channel CRUD API routes."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request

from intent_claw.gateway.deps import get_channel_manager, get_channel_store
from intent_claw.ingress.channel_manager import ChannelManager
from intent_claw.ingress.store import ChannelStore
from intent_claw.models.api import ChannelConfigResponse
from intent_claw.models.types import JsonObject

ingress_router = APIRouter(tags=["channels"])


# ── Routes ───────────────────────────────────────────────────────────


def _json_object(value: object) -> JsonObject:
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items()}


def _is_workspace_owned_channel(channel: object) -> bool:
    owner = getattr(channel, "_owner_workspace", "")
    return bool(str(owner).strip())


@ingress_router.get("/channels")
async def list_channels(
    cm: ChannelManager = Depends(get_channel_manager),
    store: ChannelStore = Depends(get_channel_store),
) -> JsonObject:
    """List all channels with running status."""
    result: list[ChannelConfigResponse] = []

    # Running channels
    for name, ch in cm.channels.items():
        if _is_workspace_owned_channel(ch):
            continue
        running = cm.is_running(name)
        config_dict = store.get_channel(name) or {}
        result.append(ChannelConfigResponse(
            name=name,
            type=config_dict.get("type", ""),
            enabled=config_dict.get("enabled", True),
            running=running,
            config=config_dict,
        ))

    # Stored but not running
    for record in store.list_channels():
        if record.name not in cm.channels:
            config_dict = _json_object(json.loads(record.metadata_json))
            result.append(ChannelConfigResponse(
                name=record.name,
                type=config_dict.get("type", ""),
                enabled=config_dict.get("enabled", False),
                running=False,
                config=config_dict,
            ))

    return {"channels": [c.model_dump() for c in result]}


@ingress_router.get("/channels/{name}", response_model=ChannelConfigResponse)
async def get_channel(
    name: str,
    cm: ChannelManager = Depends(get_channel_manager),
    store: ChannelStore = Depends(get_channel_store),
) -> ChannelConfigResponse:
    """Get channel configuration details."""
    config_dict = store.get_channel(name)
    ch = cm.get(name)
    if ch is not None and _is_workspace_owned_channel(ch) and config_dict is None:
        ch = None

    if config_dict is None and ch is None:
        raise HTTPException(status_code=404, detail=f"Channel '{name}' not found")

    config_dict = config_dict or {}
    running = cm.is_running(name)

    return ChannelConfigResponse(
        name=name,
        type=config_dict.get("type", ""),
        enabled=config_dict.get("enabled", True),
        running=running,
        config=config_dict,
    )


@ingress_router.put("/channels/{name}")
async def put_channel(
    name: str,
    request: Request,
    cm: ChannelManager = Depends(get_channel_manager),
    store: ChannelStore = Depends(get_channel_store),
) -> JsonObject:
    """Create or update a channel configuration, auto-start if enabled."""
    raw_body = await request.json()
    if not isinstance(raw_body, dict):
        raise HTTPException(status_code=400, detail="Channel config must be a JSON object")
    body = _json_object(raw_body)
    body["name"] = name

    store.save_channel(name, body)

    if body.get("enabled", True):
        # Create channel instance and start it
        try:
            from intent_claw.channels.config import create_channel, parse_channel_config

            config = parse_channel_config(body)
            ch = create_channel(config)

            # Stop existing if running
            if name in cm.channels:
                await cm.stop_channel(name)
                cm.remove(name)

            cm.add(name, ch)
            await cm.start_channel(name)
            return {"saved": True, "started": True, "name": name}

        except Exception as exc:
            return {"saved": True, "started": False, "error": str(exc)}
    else:
        # Disabled — stop if running
        if name in cm.channels:
            await cm.stop_channel(name)
            cm.remove(name)
        return {"saved": True, "started": False, "name": name}


@ingress_router.delete("/channels/{name}")
async def delete_channel(
    name: str,
    cm: ChannelManager = Depends(get_channel_manager),
    store: ChannelStore = Depends(get_channel_store),
) -> JsonObject:
    """Stop and delete a channel."""
    removed_running = name in cm.channels
    running_channel = cm.get(name)
    if removed_running and running_channel is not None and _is_workspace_owned_channel(running_channel):
        removed_running = False
    if removed_running:
        await cm.stop_channel(name)
        cm.remove(name)

    deleted = store.delete_channel(name)
    if not deleted and not removed_running:
        raise HTTPException(status_code=404, detail=f"Channel '{name}' not found")

    return {"deleted": True, "name": name}


@ingress_router.post("/channels/{name}/restart")
async def restart_channel(
    name: str,
    cm: ChannelManager = Depends(get_channel_manager),
) -> JsonObject:
    """Restart a channel."""
    channel = cm.get(name)
    if channel is None or _is_workspace_owned_channel(channel):
        raise HTTPException(status_code=404, detail=f"Channel '{name}' not running")

    await cm.restart_channel(name)
    return {"restarted": True, "name": name}
