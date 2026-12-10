"""Shared helpers for integration CLI tests."""
from __future__ import annotations

import re


def extract_checkpoint_titles(prompt: str) -> list[str]:
    """Return every checkpoint title rendered in the eval prompt.

    The eval_review template lists each checkpoint as::

        **1. Title One** (kind: plan)
        **2. Title Two** (kind: review)

    This helper extracts those titles so fake executors can submit one review
    per pending checkpoint without hard-coding the titles.
    """
    titles: list[str] = []
    for match in re.finditer(r"\*\*\d+\.\s*(.+?)\*\*\s*\(kind:", prompt):
        title = match.group(1).strip()
        if title and title != "(untitled)":
            titles.append(title)
    return titles


def extract_submitted_checkpoints(records) -> list[dict[str, object]]:
    """Return canonical checkpoint payloads from session event records."""
    checkpoints: list[dict[str, object]] = []
    for record in records:
        if getattr(record, "event_type", "") != "CheckpointSubmittedEvent":
            continue
        data = getattr(record, "data", {})
        if not isinstance(data, dict):
            continue
        checkpoint = data.get("checkpoint", data)
        if isinstance(checkpoint, dict):
            checkpoints.append(checkpoint)
    return checkpoints
