"""Shared JSON-like type aliases for intent_claw models.

Re-exports from intent_core for consistency. JsonList is a deprecated alias for JsonArray.
"""

from intent_core.models.types import JsonScalar, JsonArray, JsonObject, JsonValue

JsonList = JsonArray

