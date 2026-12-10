"""Typed IOA request context carried by the execution envelope."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, field_validator


class IOARequestContext(BaseModel):
    """Mechanism context for IOA-backed requests."""

    model_config = ConfigDict(extra="forbid")

    reply_to_message_id: str = ""

    @field_validator("reply_to_message_id", mode="before")
    @classmethod
    def _clean_message_id(cls, value: object) -> str:
        return str(value or "").strip()
