"""Worker entity — API representation + live connection."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from starlette.websockets import WebSocket


class WorkerStatus(StrEnum):
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"


class WorkerInfo(BaseModel):
    """Public API model for a registered worker."""

    worker_id: str
    workspace: str
    status: WorkerStatus = WorkerStatus.CONNECTED
    host: str = ""
    pid: int = 0
    connected_at: str = ""
    last_heartbeat: str = ""


class WorkerConnection:
    """Gateway-side live connection to a worker process."""

    __slots__ = ("info", "ws")

    def __init__(self, info: WorkerInfo, ws: "WebSocket") -> None:
        self.info = info
        self.ws = ws
