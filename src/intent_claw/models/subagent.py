"""Subagent models — delegation spec, context propagation, and enums.

A subagent is an ExecutionRequest with parent-child relationship,
not a parallel system.  Tasks serve as role/profile definitions.

Context propagation uses a ContextVar (_current_delegation) instead of
request.metadata to avoid polluting EventRequestContext and event payloads.
"""

from __future__ import annotations

from contextvars import ContextVar
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class ContextInheritance(str, Enum):
    """How much parent context the child agent receives."""

    NONE = "none"       # zero context, full briefing required in prompt
    SUMMARY = "summary"  # delegation brief from spec.description + spec.role


class SubagentNotify(str, Enum):
    """Completion contract declared when the child is spawned."""

    COMPLETION = "completion"
    NEVER = "never"


class SubagentSpec(BaseModel):
    """Delegation spec — replaces bare prompt for subagent spawning.

    The spec is serialized into SubagentSpawnedEvent.spec_json and
    stored in the parent session JSONL for full traceability.
    """

    prompt: str = Field(..., description="The task prompt for the sub-agent")
    description: str = Field(default="", description="Short human-readable description")

    # Role → task resolution
    role: str = Field(default="", description="Maps to task name via TaskStore.get_by_name()")
    task_id: str = Field(default="", description="Explicit task ID override")

    # Execution config
    context_inheritance: ContextInheritance = Field(default=ContextInheritance.SUMMARY)
    timeout: float | None = Field(default=None, description="Execution timeout in seconds")
    notify: SubagentNotify = Field(
        default=SubagentNotify.COMPLETION,
        description="Parent notification policy: completion|never",
    )


class DelegationContext(BaseModel):
    """Scoped context propagated to child agents via ContextVar.

    Set in SessionScheduler._run_spawn(), automatically inherited by child
    asyncio tasks, read by IntentStateSection at prompt compile time.
    """

    delegation_brief: str | None = None


class SubagentSnapshot(BaseModel):
    """Stable subagent status shape shared by tools and session notifications."""

    session_id: str = Field(default="", description="Child session identifier")
    parent_session_id: str = Field(default="", description="Parent session identifier")
    status: str = Field(
        default="unknown",
        description="spawned|running|completed|failed|timed_out|cancelled|unknown",
    )
    description: str = Field(default="", description="Human-readable task description")
    result: str = Field(default="", description="Final result text for completed agents")
    error: str = Field(default="", description="Error text for failed/cancelled/timed out agents")

    def notification_content(self) -> str:
        """Render markdown notification payload for the parent session turn."""
        lines = [f"**Status**: {self.status}"]
        if self.description:
            lines.append(f"**Task**: {self.description}")
        if self.result:
            lines.append(f"**Result**: {self.result}")
        if self.error:
            lines.append(f"**Error**: {self.error}")
        body = "\n".join(lines)
        return f"<subagent-notification>\n{body}\n</subagent-notification>"


class SubagentHandle(BaseModel):
    """Structured handle returned by the subagent() tool."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str = Field(..., description="Child session identifier")
    parent_session_id: str = Field(default="", description="Parent session identifier")
    status: str = Field(default="spawned", description="Initial child status at handle creation")
    description: str = Field(default="", description="Human-readable task description")
    notify: str = Field(default=SubagentNotify.COMPLETION.value, description="completion|never")

    @classmethod
    def from_snapshot(
        cls,
        snapshot: SubagentSnapshot,
        *,
        notify: str = SubagentNotify.COMPLETION.value,
        status_override: str | None = None,
    ) -> "SubagentHandle":
        return cls(
            session_id=snapshot.session_id,
            parent_session_id=snapshot.parent_session_id,
            status=status_override or snapshot.status,
            description=snapshot.description,
            notify=notify,
        )

    def _scheduler(self):
        from intent_claw.tools import _current_task_scheduler

        scheduler = _current_task_scheduler.get()
        if scheduler is None:
            raise RuntimeError("No task scheduler available")
        return scheduler

    async def refresh(self) -> SubagentSnapshot:
        """Fetch the latest stable snapshot for this child session."""
        return self._scheduler().snapshot(self.session_id)

    async def wait(self, *, timeout: float | None = None) -> SubagentSnapshot:
        """Wait for this child session to settle."""
        return await self._scheduler().wait_for_snapshot(self.session_id, timeout=timeout)

    def cancel(self) -> SubagentSnapshot:
        """Cancel the child session if it is still running."""
        scheduler = self._scheduler()
        scheduler.cancel(self.session_id)
        return scheduler.snapshot(self.session_id)

    def __await__(self):
        return self.wait().__await__()


# ── ContextVar for scoped delegation propagation ─────────────────

_current_delegation: ContextVar[DelegationContext | None] = ContextVar(
    "claw_delegation_context", default=None,
)


def get_delegation_context() -> DelegationContext | None:
    """Return the active delegation context, if any."""
    return _current_delegation.get()
