"""Typed state for EvalNode routing.

Checkpoint data lives in ``intent_core.models.checkpoint``. This module
retains only the FSM-level ``EvalReasoned`` type.
"""

from __future__ import annotations

from pydantic import Field

from intent_core.models.agent import TitleSummary


class EvalReasoned(TitleSummary):
    """Eval node reasoning output — extends TitleSummary with route extraction."""

    route_target: str = Field(
        default="",
        description="Target node ID to route to",
    )
