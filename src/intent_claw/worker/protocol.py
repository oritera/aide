"""WS message protocol for worker ↔ gateway communication."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class WsMessageType(StrEnum):
    """All valid WS message types exchanged between worker and gateway."""

    REGISTER = "register"
    REGISTERED = "registered"
    EXECUTE = "execute"
    EVENT = "event"
    HEARTBEAT = "heartbeat"
    PING = "ping"
    RESPONSE = "response"
    POOL_STATUS = "pool_status"
    POOL_LIST = "pool_list"
    POOL_SUBMIT = "pool_submit"
    POOL_CANCEL = "pool_cancel"
    CONFIG_RELOAD = "config_reload"


class WsMessage(BaseModel):
    """Base envelope for all WS messages."""

    type: WsMessageType
    request_id: str = ""
    payload: dict[str, object] | list[object] | None = None


class WsResponse(WsMessage):
    """Worker → Gateway response to a command."""

    type: WsMessageType = WsMessageType.RESPONSE
    ok: bool = True
    error: str = ""
