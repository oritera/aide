"""Binding metadata shared across request/runtime boundaries."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class BindingMeta(BaseModel):
    """Structured binding metadata extracted from request context."""

    model_config = ConfigDict(extra="forbid")

    binding_required: bool = False
    context_scope: str = ""


__all__ = ["BindingMeta"]
