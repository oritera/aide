"""Checkpoint application models and reviewer reply semantics."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from intent_core.models.checkpoint import (
    CHECKPOINTS_KEY,
    CHECKPOINT_REJECT_OPTION,
    CheckpointResumeDecision,
    DEFAULT_CHECKPOINT_APPROVE_OPTION,
    DEFAULT_CHECKPOINT_OPTIONS,
    DEFAULT_EVALUATE_MODE,
    Checkpoint,
    EvaluateMode,
    effective_checkpoint_options,
    normalize_evaluate_mode,
)
from intent_core.models.events._base import RuntimeEvent


class CheckpointSubmittedEvent(RuntimeEvent):
    """Emitted when an agent produces a checkpoint."""

    checkpoint: Checkpoint = Field(..., description="The submitted checkpoint.")

    @property
    def entity_id(self) -> str:
        return self.checkpoint.entity_id


class CheckpointFeedbackEvent(RuntimeEvent):
    """Emitted when a checkpoint receives AI or human feedback."""

    entity_id: str = Field(..., description="Entity ID of the checkpoint.")
    reviewer: str = Field(..., description="'ai' or 'human'.")
    feedback: str = Field(default="", description="Feedback text.")
    source_node_id: str = Field(default="", description="Node that produced the checkpoint.")
    execution_id: str = Field(default="", description="Execution ID snapshot.")
    decision: CheckpointResumeDecision | None = Field(
        default=None,
        description="Runtime resume decision for human checkpoint resumes.",
    )


class CheckpointReply(BaseModel):
    """Structured reply from a checkpoint reviewer (frontend UI or CLI TUI).

    ``option`` is the natural-language label the reviewer selected; ``text``
    is supplementary intent from the human. Both are passed to the AI as
    semantic context — the AI reads the human's choice and acts accordingly.

    Only the reserved "Reject" option triggers a mechanism-level rollback
    (revise). All other feedback — including non-default options and free-text
    guidance — continues execution with the AI interpreting the intent.
    """

    model_config = ConfigDict(extra="forbid")

    option: str = ""
    text: str = ""

    @classmethod
    def parse_reply(cls, raw: str) -> CheckpointReply:
        """Parse JSON reply from frontend or TUI."""
        return cls.model_validate_json(raw)


def checkpoint_reply_decision(reply: CheckpointReply) -> CheckpointResumeDecision:
    """Map a structured reviewer reply to runtime resume control.

    Only the reserved "Reject" option triggers a mechanism-level rollback to
    the action node. Everything else continues forward — the AI semantically
    interprets the selected option and supplementary text as guidance.
    """
    if reply.option.strip() == CHECKPOINT_REJECT_OPTION:
        return "revise"
    return "approve"
