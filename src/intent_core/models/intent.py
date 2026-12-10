"""
Intent input model.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from intent_core.models.types import RuntimeMap


class IntentInput(BaseModel):
    """Normalized intent input for runtime execution."""

    user_intent: str | None = Field(default=None, description="User intent text")
    params: RuntimeMap = Field(default_factory=dict, description="Runtime params (will be added to heap)")
