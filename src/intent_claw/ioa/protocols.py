"""L2 application protocols carried over IOA messages.

Each L2 protocol is identified by ``content.type``. Checkpoint feedback is
the exception: it has no ``type`` and is identified by ``refs.messages``
pointing to a checkpoint message (the relationship IS the protocol).

See docs/protocol/content-types.md for the protocol specification.
"""

from __future__ import annotations

from typing import Literal, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from intent_claw.models.checkpoint import Checkpoint
from intent_claw.models.handoff import Handoff
from intent_claw.models.types import JsonObject

ContentType = Literal["checkpoint", "handoff", "team", "swarm"]


# ── checkpoint ──


class CheckpointSubmittedContent(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["checkpoint"] = "checkpoint"
    id: str
    kind: str = "checkpoint"
    title: str = ""
    content: str = ""
    options: list[str] = Field(default_factory=list)

    @classmethod
    def from_checkpoint(cls, checkpoint: Checkpoint) -> CheckpointSubmittedContent:
        return cls(
            type="checkpoint",
            id=checkpoint.entity_id,
            kind=checkpoint.kind or "checkpoint",
            title=checkpoint.title,
            content=checkpoint.content,
            options=list(checkpoint.options),
        )

    def to_checkpoint(
        self,
        feedback: str = "",
        kind: str = "",
        labels: list[str] | None = None,
    ) -> Checkpoint:
        return Checkpoint(
            entity_id=self.id,
            kind=kind or self.kind or "checkpoint",
            title=self.title,
            content=self.content,
            options=list(self.options),
            labels=list(labels) if labels else [],
            human_feedback=feedback,
        )

    def to_payload(self) -> JsonObject:
        payload = self.model_dump(mode="json", exclude_none=True)
        payload.pop("type", None)
        if not self.options:
            payload.pop("options", None)
        return payload


# ── checkpoint feedback (no type — identified by refs) ──


class CheckpointFeedbackActor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["human"] = "human"
    id: str = "human"
    name: str = "Human"


class CheckpointFeedbackContent(BaseModel):
    """Checkpoint feedback has no ``type`` field. It is identified by
    ``refs.messages`` pointing to a checkpoint message, not by content type."""

    model_config = ConfigDict(extra="allow")

    feedback: str = ""
    option: str = ""
    actor: CheckpointFeedbackActor = Field(default_factory=CheckpointFeedbackActor)

    @classmethod
    def from_feedback(
        cls,
        feedback: str,
        option: str = "",
        actor: CheckpointFeedbackActor | None = None,
    ) -> CheckpointFeedbackContent:
        return cls(
            feedback=feedback,
            option=option,
            actor=actor or CheckpointFeedbackActor(),
        )

    def to_payload(self) -> JsonObject:
        payload: JsonObject = {}
        if self.option:
            payload["option"] = self.option
        if self.feedback:
            payload["feedback"] = self.feedback
        payload["actor"] = self.actor.model_dump(mode="json")
        return payload


# ── team ──


class TeamMessageContent(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["team"] = "team"
    team: str
    text: str

    @classmethod
    def from_text(cls, text: str, *, team: str) -> TeamMessageContent:
        return cls(type="team", team=team, text=text)

    def to_payload(self) -> JsonObject:
        payload = self.model_dump(mode="json")
        payload.pop("type", None)
        return payload


# ── swarm (no type — identified by content_type envelope) ──


class SwarmContent(BaseModel):
    """Swarm protocol message. Identified by content shape: ``content`` is a
    non-empty string and no ``type`` field is present."""

    model_config = ConfigDict(extra="allow")

    content: str
    targets: list[str] = Field(default_factory=list)
    task: bool = False


# ── Unified parsing ──

MessageContent = Union[
    CheckpointSubmittedContent,
    CheckpointFeedbackContent,
    Handoff,
    TeamMessageContent,
    SwarmContent,
]


def resolve_content_type(content_type: str, content: JsonObject) -> str:
    """Resolve the effective content type from envelope or body.

    Prefers the envelope ``content_type`` header. Falls back to
    ``content["type"]`` for backward compatibility with old messages.
    """
    if content_type:
        return content_type
    body_type = content.get("type")
    if isinstance(body_type, str):
        return body_type
    return ""


def parse_message_content(
    content: JsonObject,
    content_type: str = "",
) -> CheckpointSubmittedContent | Handoff | TeamMessageContent | SwarmContent | None:
    """Parse raw IOA message content into a typed L2 model.

    ``content_type`` is the envelope-level content type header (preferred).
    Falls back to ``content["type"]`` for backward compatibility.

    Checkpoint feedback is identified by refs, not by type — use
    ``try_parse_feedback`` instead.

    Returns None for unknown or invalid content.
    """
    resolved = resolve_content_type(content_type, content)
    if resolved:
        try:
            if resolved == "checkpoint":
                return CheckpointSubmittedContent.model_validate(content)
            if resolved == "handoff":
                return Handoff.model_validate(content)
            if resolved == "team":
                return TeamMessageContent.model_validate(content)
            if resolved == "swarm":
                return try_parse_swarm(content)
        except ValidationError:
            return None
        return None

    return try_parse_swarm(content)


def try_parse_checkpoint(
    content: JsonObject, content_type: str = ""
) -> CheckpointSubmittedContent | None:
    """Parse as checkpoint submission. Returns None if not a checkpoint."""
    resolved = resolve_content_type(content_type, content)
    if resolved != "checkpoint":
        return None
    try:
        return CheckpointSubmittedContent.model_validate(content)
    except ValidationError:
        return None


def try_parse_feedback(
    content: JsonObject, content_type: str = ""
) -> CheckpointFeedbackContent | None:
    """Parse as checkpoint feedback. Returns None if not parseable.

    Feedback is identified by context (refs.messages pointing to a checkpoint),
    not by content type. This parser only validates the content structure.
    """
    resolved = resolve_content_type(content_type, content)
    if resolved == "checkpoint":
        return None
    try:
        return CheckpointFeedbackContent.model_validate(content)
    except ValidationError:
        return None


def try_parse_swarm(content: JsonObject, content_type: str = "") -> SwarmContent | None:
    """Parse as swarm message. Returns None if not a swarm message.

    Prefers ``content_type == "swarm"`` from envelope. Falls back to
    shape detection: ``content["content"]`` is a non-empty string.
    """
    if content_type == "swarm":
        raw = content.get("content")
        if not isinstance(raw, str) or not raw:
            return None
        try:
            return SwarmContent.model_validate(content)
        except ValidationError:
            return None
    if content.get("type") is not None:
        return None
    raw = content.get("content")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return SwarmContent.model_validate(content)
    except ValidationError:
        return None


# ── Payload helpers ──


def checkpoint_submitted_payload(checkpoint: Checkpoint) -> JsonObject:
    return CheckpointSubmittedContent.from_checkpoint(checkpoint).to_payload()


def checkpoint_feedback_payload(
    feedback: str,
    option: str = "",
    actor: CheckpointFeedbackActor | None = None,
) -> JsonObject:
    return CheckpointFeedbackContent.from_feedback(feedback, option, actor).to_payload()
