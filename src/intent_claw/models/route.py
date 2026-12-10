"""Route rule models for Layer 2 task routing."""

from __future__ import annotations

from pydantic import BaseModel

# Import DB model from new location
from intent_claw.models.db import RouteRule


class RouteInfo(BaseModel):
    """API response model for a route rule."""

    id: str
    task_id: str
    task_name: str
    ingress_kind: str
    source_name: str
    exclusive: bool = False
    priority: int = 0
    enabled: bool = True


class RouteCreate(BaseModel):
    """API request model to create a route rule."""

    ingress_kind: str  # "channel" | "connector"
    source_name: str
    exclusive: bool = False
    priority: int = 0
