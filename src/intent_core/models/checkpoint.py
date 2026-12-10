"""Typed checkpoint models shared by runtime and application layers.

A Checkpoint is a reviewable artifact submitted by an action node. It carries
content (title, options, labels) and accumulates human feedback. When the human
responds, ``resume_decision`` is set to control the runtime resume path:

- ``"approve"`` (default) — continue evaluation; the AI reads the selected
  option + feedback text as semantic guidance.
- ``"revise"`` — mechanism-level rollback to the action node. Only triggered
  by the reserved "Reject" option.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


CHECKPOINTS_KEY = "checkpoints"

CheckpointResumeDecision = Literal["approve", "revise"]

DEFAULT_CHECKPOINT_APPROVE_OPTION = "Approve"
CHECKPOINT_REJECT_OPTION = "Reject"
DEFAULT_CHECKPOINT_OPTIONS: tuple[str, ...] = (DEFAULT_CHECKPOINT_APPROVE_OPTION,)


def effective_checkpoint_options(options: list[str] | None = None) -> list[str]:
    """Return reviewer options with the mechanism-level default applied.

    Empty protocol options mean the mechanism projects a single approve action.
    """
    if options:
        return [option for option in options if option.strip()]
    return list(DEFAULT_CHECKPOINT_OPTIONS)


EvaluateMode = Literal["autoapprove", "hitl"]
DEFAULT_EVALUATE_MODE: EvaluateMode = "hitl"


def normalize_evaluate_mode(
    value: object,
    *,
    default: EvaluateMode = DEFAULT_EVALUATE_MODE,
) -> EvaluateMode:
    """Normalize a raw evaluate mode string to a typed value."""
    if isinstance(value, str):
        candidate = value.strip().lower()
        if candidate == "autoapprove":
            return "autoapprove"
        if candidate == "hitl":
            return "hitl"
    return default


class Checkpoint(BaseModel):
    """Reviewable artifact submitted by an action node."""

    model_config = ConfigDict(extra="ignore")

    kind: str = Field(default="checkpoint", description="Checkpoint kind/label")
    title: str = Field(default="", description="Checkpoint title")
    content: str = Field(default="", description="Checkpoint content in Markdown")
    options: list[str] = Field(
        default_factory=list,
        description="Reviewable option labels. Empty means the mechanism projects the default approve action.",
    )

    labels: list[str] = Field(
        default_factory=list,
        description="Semantic labels supplied by the checkpoint author for reviewer filtering.",
    )
    source_node_id: str = Field(default="", description="Node that submitted the checkpoint")
    created_at_step: int = Field(default=0, description="APG step when the checkpoint was created")
    human_feedback: str = Field(default="", description="Feedback from reviewer")
    entity_id: str = Field(default="", description="Stable identifier across events and IOA messages")
    execution_id: str = Field(default="", description="Execution ID when checkpoint was created")
    resume_decision: CheckpointResumeDecision | None = Field(
        default=None,
        validation_alias=AliasChoices("resume_decision", "decision"),
        description="Runtime resume control. None = not yet reviewed. 'approve' = continue (default for all non-reject feedback). 'revise' = rollback to action node (only for explicit Reject).",
    )

    @property
    def decision(self) -> CheckpointResumeDecision | None:
        """Backward-compatible alias for ``resume_decision``."""
        return self.resume_decision

    @decision.setter
    def decision(self, value: CheckpointResumeDecision | None) -> None:
        self.resume_decision = value
