"""JSON codec utilities — centralized encode/decode with safe defaults."""

from __future__ import annotations

import json

from pydantic import BaseModel

from intent_claw.models.types import JsonObject


def load_objects(raw: str) -> list[JsonObject]:
    """Parse JSON string as list of dicts, returning [] on failure."""
    if not raw or raw == "[]":
        return []
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(loaded, list):
        return []
    return [item for item in loaded if isinstance(item, dict)]


def dump_models(items: list[BaseModel]) -> str:
    """Serialize a list of Pydantic models to JSON string."""
    return json.dumps([item.model_dump(mode="json") for item in items])
