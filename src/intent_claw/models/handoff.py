"""Handoff semantic content models for cross-agent task transfer.

Handoff is purely semantic: "here is work context, it's yours now."
No lifecycle tracking, no acknowledgment, no required fields.
The sender hands off and moves on.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator


class Handoff(BaseModel):
    """Handoff message content. Routing and sender identity live in IOA envelope."""

    model_config = ConfigDict(extra="allow")

    type: Literal["handoff"] = "handoff"
    title: str = ""
    message: str = ""


class HandoffTarget(BaseModel):
    """Mechanism dispatch target. Routing identity is not serialized in Handoff."""

    model_config = ConfigDict(extra="forbid")

    title: str = ""
    message: str = ""
    task_id: str

    @field_validator("task_id")
    @classmethod
    def _task_id_required(cls, value: str) -> str:
        task_id = value.strip()
        if not task_id:
            raise ValueError("handoff target task_id is required")
        return task_id

    def to_handoff(self) -> Handoff:
        return Handoff(type="handoff", title=self.title, message=self.message)


class HandoffRoute(BaseModel):
    """Resolved IOA transport route for the workspace handoff receiver."""

    model_config = ConfigDict(extra="forbid")

    space_id: str
    receiver_node_id: str


class HandoffDelivery(BaseModel):
    """Typed handoff delivery from IOA transport into Aide execution."""

    model_config = ConfigDict(extra="forbid")

    content: Handoff
    sender_task_id: str
    target_task_id: str
    reply_to_message_id: str
