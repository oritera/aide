"""JournalSink — RecordSink that persists events to JSONL files."""

from __future__ import annotations

import logging
from pathlib import Path

from intent_core.tracing.jsonl import append_event_record
from intent_core.tracing.models import (
    EventRecord,
    EventSink,
    RecordSink,
    safe_session_name,
)

log = logging.getLogger(__name__)


class JournalSink:
    """RecordSink implementation: writes EventRecords to JSONL.

    Exactly ONE write destination:
    - ``event_sink`` (e.g. SessionManager) via append_event(), OR
    - ``context_file`` (raw JSONL) via direct file append
    """

    def __init__(
        self,
        *,
        session_id: str = "",
        event_sink: EventSink | None = None,
        context_file: Path | None = None,
        base_dir: Path | None = None,
    ) -> None:
        self._session_id = session_id
        self._event_sink = event_sink
        self.context_file = context_file

        # Derive context_file from base_dir if not given
        if self.context_file is None and base_dir is not None and session_id:
            self.context_file = base_dir / f"{safe_session_name(session_id)}.jsonl"

    def on_record(
        self,
        session_id: str,
        event_record: EventRecord,
        *,
        event: object,
    ) -> None:
        """Write event to JSONL via EventSink or context file (single target)."""
        if self._event_sink is not None:
            try:
                self._event_sink.append_event(session_id, event_record)
                return
            except Exception:
                log.warning(
                    "JournalSink: failed to append event for session=%s",
                    session_id,
                    exc_info=True,
                )
                # Fall through to context_file if EventSink fails

        context_file = self.context_file
        if context_file is not None:
            append_event_record(context_file, event_record)

    def load_events(self, session_id: str) -> list[EventRecord]:
        """Read events back from EventSink or context file."""
        if self._event_sink is not None:
            try:
                return self._event_sink.read_event_records(session_id)
            except Exception:
                log.warning(
                    "JournalSink: failed to load events for session=%s",
                    session_id,
                    exc_info=True,
                )
        return []
