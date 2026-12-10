"""SessionIndexSink — RecordSink that updates DB SessionRecord index."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from sqlmodel import Session

from intent_core.models.event import BaseEvent
from intent_core.tracing.models import EventRecord
from intent_claw.models.session import SessionStatus
from intent_claw.session.identity import resolve_event_session_id
from intent_claw.store import get_workspace_engine
from intent_claw.workspace.db import SessionRecord

if TYPE_CHECKING:
    from intent_claw.context import ContextAwareEventBus

log = logging.getLogger(__name__)


class SessionIndexSink:
    """RecordSink that updates the derived DB SessionRecord index.

    Replaces the former WorkspaceRecorder. Subscribes as a sink on a
    workspace-scoped Recorder instance.
    """

    def __init__(
        self,
        workspace: Path,
        *,
        context_bus: ContextAwareEventBus | None = None,
    ) -> None:
        self._engine = get_workspace_engine(workspace)
        self._context_bus = context_bus
        self._session: Session | None = None

    def _get_session(self) -> Session:
        """Return the long-lived SQLAlchemy Session, creating it on first use."""
        if self._session is None:
            self._session = Session(self._engine)
        return self._session

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None

    def on_record(
        self,
        session_id: str,
        event_record: EventRecord,
        *,
        event: object,
    ) -> None:
        """Update SessionRecord index from an event."""
        if not isinstance(event, BaseEvent):
            return

        # Resolve session_id from event context (unified entry point)
        resolved_id = resolve_event_session_id(event, context_bus=self._context_bus)
        if not resolved_id:
            return

        timestamp = event_record.timestamp or datetime.now(timezone.utc).isoformat()

        ctx = event.request_context
        s = self._get_session()
        try:
            row = s.get(SessionRecord, resolved_id)
            if row is None:
                row = SessionRecord(
                    session_id=resolved_id,
                    channel=ctx.channel if ctx is not None else "",
                    task_id=ctx.task_id if ctx is not None and ctx.task_id else None,
                    source=(
                        ctx.trigger if ctx is not None and ctx.trigger else "request"
                    ),
                    status=SessionStatus.ACTIVE,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                s.add(row)
            self._update_row(row, event=event, timestamp=timestamp)
            s.add(row)
            s.commit()
        except Exception:
            s.rollback()
            raise

    def register_session(
        self,
        session_id: str,
        *,
        channel: str = "",
        task_id: str | None = None,
        source: str = "chat",
        created_at: str = "",
    ) -> None:
        """Direct index registration helper for tests and bootstrap flows."""
        from intent_claw.session.index import SessionIndexStore

        SessionIndexStore(Path(self._engine.url.database).parent).register_session(
            session_id,
            channel=channel,
            task_id=task_id,
            source=source,
            created_at=created_at,
        )

    @staticmethod
    def _update_row(
        row: SessionRecord,
        *,
        event: BaseEvent,
        timestamp: str,
    ) -> None:
        from intent_core.models.event import (
            ClawOutboundEvent,
            ExecutionCompleteEvent,
            OutboundKind,
            RaiseEvent,
            RaiseReason,
            SessionMetadataEvent,
        )

        row.updated_at = timestamp
        ctx = event.request_context
        if ctx is not None:
            if ctx.channel:
                row.channel = ctx.channel
            if ctx.task_id:
                row.task_id = ctx.task_id
            if ctx.trigger:
                row.source = ctx.trigger

        if isinstance(event, SessionMetadataEvent):
            row.task_id = event.task_id or row.task_id
            row.source = event.trigger or row.source
            row.status = SessionStatus.ACTIVE
            row.error = None
            return

        if isinstance(event, ClawOutboundEvent) and event.kind == OutboundKind.FINAL:
            row.result = event.content
            # Terminal runtime state is authoritative. A final explanatory
            # payload may arrive after the completion event and must not turn
            # a failed or suspended execution into a successful one.
            if row.status not in (SessionStatus.FAILED, SessionStatus.SUSPENDED):
                row.status = SessionStatus.COMPLETED
                row.error = None
            return

        if isinstance(event, RaiseEvent) and event.reason == RaiseReason.SUSPENDED:
            row.status = SessionStatus.SUSPENDED
            row.error = None
            return

        if isinstance(event, ExecutionCompleteEvent):
            if event.status == "suspended":
                row.status = SessionStatus.SUSPENDED
                row.error = None
            elif event.success:
                row.status = SessionStatus.COMPLETED
                row.error = None
            else:
                row.status = SessionStatus.FAILED
                row.error = event.error_message
            return

        event_name = type(event).__name__
        if event_name == "CheckpointSubmittedEvent":
            SessionIndexSink._apply_submitted_checkpoint(row, event)
            return

        if event_name == "CheckpointFeedbackEvent":
            SessionIndexSink._apply_review_to_checkpoints(row, event)
            return

    @staticmethod
    def _apply_submitted_checkpoint(row, event) -> None:
        """Persist a submitted checkpoint snapshot on the indexed session row."""
        from intent_claw.models.checkpoint import CheckpointSubmittedEvent

        if not isinstance(event, CheckpointSubmittedEvent):
            return
        entity_id = event.checkpoint.entity_id
        if not entity_id:
            return

        checkpoints = row.get_checkpoints()
        for index, existing in enumerate(checkpoints):
            if existing.entity_id == entity_id:
                checkpoints[index] = event.checkpoint
                break
        else:
            checkpoints.append(event.checkpoint)
        row.set_checkpoints(checkpoints)

    @staticmethod
    def _apply_review_to_checkpoints(row, event) -> None:
        """Apply a review event to the matching checkpoint snapshot row."""
        from intent_claw.models.checkpoint import CheckpointFeedbackEvent

        if not isinstance(event, CheckpointFeedbackEvent):
            return
        checkpoints = row.get_checkpoints()
        if not checkpoints:
            return

        entity_id = event.entity_id
        feedback = event.feedback
        if not feedback:
            return

        changed = False
        for checkpoint in checkpoints:
            if checkpoint.human_feedback:
                continue
            if entity_id and checkpoint.entity_id == entity_id:
                checkpoint.human_feedback = feedback
                changed = True
                break

        if changed:
            row.set_checkpoints(checkpoints)
