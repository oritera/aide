"""Typed context for claw-specific prompt compilation data.

Replaces the untyped ``extra: dict`` on ``PromptCompileContext`` with a
proper Pydantic model. Sections access fields via ``ctx.claw`` instead of
``ctx.extra.get("key")``.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from intent_claw.models.binding import BindingMeta
from intent_core.models.types import RuntimeMap


class ClawContext(BaseModel):
    """Typed claw-specific prompt context."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    current_channel: str = ""
    current_session_id: str = ""
    current_bound_workspace: str = ""
    request_metadata: RuntimeMap = Field(default_factory=dict)
    binding_meta: SkipValidation[BindingMeta | None] = None
    prompt_resource_root: Path | None = None
    workspace_name: str = ""
    task_id: str = ""
    task_name: str = ""
    task_pattern: str = ""

    # --- Delegation (populated from _current_delegation ContextVar at ctx build time) ---
    delegation_brief: str = ""
    delegation_messages: list[dict[str, str]] = Field(default_factory=list)

    # --- Derived accessors for binding_meta ---

    @property
    def context_scope(self) -> str:
        if self.binding_meta is not None:
            return self.binding_meta.context_scope or ""
        val = self.request_metadata.get("context_scope")
        return val if isinstance(val, str) else ""

    @property
    def binding_required(self) -> bool | None:
        if self.binding_meta is not None:
            val = self.binding_meta.binding_required
            return bool(val) if val is not None else None
        if "binding_required" in self.request_metadata:
            return bool(self.request_metadata["binding_required"])
        return None

    @property
    def bound_workspace(self) -> str:
        if self.current_bound_workspace:
            return self.current_bound_workspace
        val = self.request_metadata.get("bound_workspace")
        return val if isinstance(val, str) else ""

    @property
    def has_binding_info(self) -> bool:
        """Whether binding context is present (should render binding lines).

        True when a binding lookup was performed (even if result is unbound).
        This is always True when ClawContext is populated by ContextBuilder,
        since the binding check is part of prompt context construction.
        """
        return True
