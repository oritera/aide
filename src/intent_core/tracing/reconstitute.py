"""Event type registry and reconstitution."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pydantic import BaseModel

_EVENT_REGISTRY: dict[str, type] = {}


def _get_registry() -> dict[str, type]:
    """Lazily build name->class registry from event module."""
    if not _EVENT_REGISTRY:
        import intent_core.models.event as ev_mod
        from pydantic import BaseModel

        for name in dir(ev_mod):
            cls = getattr(ev_mod, name)
            if isinstance(cls, type) and issubclass(cls, BaseModel) and cls is not BaseModel:
                _EVENT_REGISTRY[name] = cls
    return _EVENT_REGISTRY


def reconstitute_event(event_type: str, data: dict) -> BaseModel | None:
    """Reconstruct typed event from class name + serialized data dict."""
    from pydantic import BaseModel

    registry = _get_registry()
    cls = registry.get(event_type)
    if cls is None:
        return None
    return cls.model_validate(data)
