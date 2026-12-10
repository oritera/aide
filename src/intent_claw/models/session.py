"""Session models."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from intent_claw.models.execution import ExecutorSpec
from intent_claw.models.checkpoint import Checkpoint

MessageDict = dict[str, str]


class SessionStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"       # executing right now
    SUSPENDED = "suspended" # waiting for external resume input
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @classmethod
    def is_terminal(cls, s: SessionStatus) -> bool:
        return s in {cls.COMPLETED, cls.FAILED, cls.CANCELLED}


class Session(BaseModel):
    id: str
    messages: list[MessageDict] = Field(default_factory=list)
    created_at: str = ""
    parent_session_id: str = ""
    task_id: str = ""
    trigger: str = ""
    status: SessionStatus = SessionStatus.ACTIVE
    checkpoints: list[Checkpoint] = Field(default_factory=list)
    executor: ExecutorSpec = Field(default_factory=ExecutorSpec)

    @property
    def completed(self) -> bool:
        return SessionStatus.is_terminal(self.status)

    def get_history(self, max_messages: int = 50) -> list[MessageDict]:
        return self.messages[-max_messages:]
