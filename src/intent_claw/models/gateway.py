"""Core domain model for cron job info."""

from __future__ import annotations

from pydantic import BaseModel


class CronJobInfo(BaseModel):
    """Serialisable cron job summary."""

    id: str
    name: str
    next_run: str
    trigger_type: str = "prompt"
