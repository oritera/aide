"""Session persistence — event-only JSONL workspace session files."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, field_validator, model_validator

from intent_claw.models.checkpoint import Checkpoint
from intent_claw.models.execution import ExecutorSpec
from intent_claw.models.session import MessageDict, Session, SessionStatus
from intent_claw.workspace.layout import ensure_workspace_layout
from intent_core.models.event import ModelRequestEvent, ModelResponseEvent
from intent_core.tracing.history import visible_turn_texts
from intent_core.tracing.jsonl import append_event_record, load_event_records, write_event_records
from intent_core.tracing.models import EventRecord, JsonMap, safe_session_name, string_value
from intent_core.tracing.reconstitute import reconstitute_event
_LIVE_ONLY_EVENT_TYPES = {
    "MessageStartEvent",
    "ModelResponseCompleteEvent",
    "SystemPromptPartEvent",
    "UserPromptPartEvent",
    "TextPartEvent",
    "ToolCallPartEvent",
    "ToolReturnPartEvent",
}


class SessionMetadataPayload(BaseModel):
    """Typed payload for SessionMetadataEvent records."""

    model_config = ConfigDict(extra="ignore", strict=True)

    session_id: str = ""
    created_at: str = ""
    parent_session_id: str = ""
    task_id: str = ""
    trigger: str = ""
    executor: JsonMap = Field(default_factory=dict)

    @field_validator("session_id", "created_at", "parent_session_id", "task_id", "trigger", mode="before")
    @classmethod
    def _string_or_empty(cls, value: object) -> str:
        return value if isinstance(value, str) else ""

    @field_validator("executor", mode="before")
    @classmethod
    def _json_object_or_empty(cls, value: object) -> JsonMap:
        if not isinstance(value, dict):
            return {}
        return {str(key): item for key, item in value.items()}


class CheckpointSubmittedPayload(BaseModel):
    """Typed payload for CheckpointSubmittedEvent records."""

    model_config = ConfigDict(extra="ignore", strict=True)

    checkpoint: Checkpoint = Field(default_factory=Checkpoint)
    control: JsonMap = Field(default_factory=dict)
    entity_id: str = ""

    @model_validator(mode="before")
    @classmethod
    def _accept_nested_or_flat_checkpoint(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        if "checkpoint" in value:
            return value
        return {
            "checkpoint": value,
            "control": value.get("control", {}),
            "entity_id": value.get("entity_id", ""),
        }

    @field_validator("control", mode="before")
    @classmethod
    def _control_or_empty(cls, value: object) -> JsonMap:
        if not isinstance(value, dict):
            return {}
        return {str(key): item for key, item in value.items()}

    @field_validator("entity_id", mode="before")
    @classmethod
    def _entity_id_or_empty(cls, value: object) -> str:
        return value if isinstance(value, str) else ""

    def resolved_entity_id(self) -> str:
        if self.checkpoint.entity_id:
            return self.checkpoint.entity_id
        if self.entity_id:
            return self.entity_id
        session_id = string_value(self.control.get("session_id")) or "session"
        title = self.checkpoint.title or "checkpoint"
        return f"cp:{session_id}:{title}"

    def to_checkpoint(self) -> Checkpoint:
        entity_id = self.resolved_entity_id()
        return self.checkpoint.model_copy(update={"entity_id": entity_id})


class CheckpointFeedbackPayload(BaseModel):
    """Typed payload for CheckpointFeedbackEvent records."""

    model_config = ConfigDict(extra="ignore", strict=True)

    entity_id: str = ""
    feedback: str = ""

    @field_validator("entity_id", "feedback", mode="before")
    @classmethod
    def _string_or_empty(cls, value: object) -> str:
        return value if isinstance(value, str) else ""


def _status_from_execution_result_data(
    current: SessionStatus,
    data: JsonMap,
) -> SessionStatus:
    event_status = string_value(data.get("status"))
    if event_status == SessionStatus.SUSPENDED:
        return SessionStatus.SUSPENDED
    success = data.get("success")
    if success is True:
        return SessionStatus.COMPLETED
    if success is False:
        return SessionStatus.FAILED
    return current


class SavedTurnMessageRecord(BaseModel):
    """Typed message event emitted by the compatibility Session snapshot writer."""

    model_config = ConfigDict(extra="forbid", strict=True)

    event_type: Literal["ModelRequestEvent", "ModelResponseEvent"]
    data: JsonMap


class SavedTurnRecords(BaseModel):
    """Typed turn event group emitted by the compatibility Session snapshot writer."""

    model_config = ConfigDict(extra="forbid", strict=True)

    start: JsonMap
    messages: list[SavedTurnMessageRecord] = Field(default_factory=list)
    complete: JsonMap


class SessionManager:
    def __init__(self, workspace: Path) -> None:
        layout = ensure_workspace_layout(workspace)
        self.layout = layout
        self.sessions_root = layout.sessions_root

    @staticmethod
    def _safe_name(session_id: str) -> str:
        return safe_session_name(session_id)

    def _path(self, session_id: str) -> Path:
        return self.sessions_root / f"{self._safe_name(session_id)}.jsonl"

    def _path_candidates(self, session_id: str) -> list[Path]:
        return [self._path(session_id)]

    def notebook_path(self, session_id: str) -> Path:
        return self.sessions_root / f"{self._safe_name(session_id)}.ipynb"

    def get_or_create(self, session_id: str) -> Session:
        existing = self.load(session_id)
        if existing is not None:
            return existing
        return Session(
            id=session_id,
            created_at=datetime.now(timezone.utc).isoformat(),
        )

    def save(self, session: Session) -> None:
        """Compatibility writer: persist a Session snapshot as canonical event records."""
        path = self._path(session.id)
        created_at = session.created_at or datetime.now(timezone.utc).isoformat()
        records: list[EventRecord] = [EventRecord(
            event_type="SessionMetadataEvent",
            session_id=session.id,
            timestamp=created_at,
            data={
                "session_id": session.id,
                "created_at": created_at,
                "parent_session_id": session.parent_session_id,
                "task_id": session.task_id,
                "trigger": session.trigger,
                "executor": session.executor.model_dump(mode="json", exclude_none=True),
            },
        )]

        for index, turn_records in enumerate(
            _messages_to_turn_records(session.messages, timestamp=created_at),
            start=1,
        ):
            turn_id = f"saved-turn-{index}"
            records.append(EventRecord(
                event_type="ConversationTurnStartEvent",
                session_id=session.id,
                timestamp=created_at,
                data={**turn_records.start, "turn_id": turn_id},
            ))
            for message_record in turn_records.messages:
                records.append(EventRecord(
                    event_type=message_record.event_type,
                    session_id=session.id,
                    timestamp=created_at,
                    data={**message_record.data, "turn_id": turn_id},
                ))
            records.append(EventRecord(
                event_type="ConversationTurnCompleteEvent",
                session_id=session.id,
                timestamp=created_at,
                data={**turn_records.complete, "turn_id": turn_id},
            ))

        for checkpoint in session.checkpoints:
            entity_id = checkpoint.entity_id or f"cp:saved:{session.id}:{checkpoint.title}"
            records.append(EventRecord(
                event_type="CheckpointSubmittedEvent",
                session_id=session.id,
                timestamp=created_at,
                data={"checkpoint": {
                    "entity_id": entity_id,
                    "kind": checkpoint.kind,
                    "title": checkpoint.title,
                    "content": checkpoint.content,
                    "options": list(checkpoint.options),
                    "source_node_id": checkpoint.source_node_id or "",
                    "execution_id": "saved",
                }},
            ))
            if checkpoint.human_feedback:
                records.append(EventRecord(
                    event_type="CheckpointFeedbackEvent",
                    session_id=session.id,
                    timestamp=created_at,
                    data={
                        "entity_id": entity_id,
                        "reviewer": "human",
                        "feedback": checkpoint.human_feedback,
                        "source_node_id": checkpoint.source_node_id or "",
                        "execution_id": "saved",
                    },
                ))

        write_event_records(path, records)

    def append_event(
        self,
        session_id: str,
        record: EventRecord,
    ) -> None:
        path = self._path(session_id)
        payload = record.model_copy(
            update={"session_id": record.session_id or session_id},
        )
        append_event_record(path, payload)

    def read_event_records(self, session_id: str) -> list[EventRecord]:
        path = next((candidate for candidate in self._path_candidates(session_id) if candidate.exists()), self._path(session_id))
        records = self._read_event_records_from_path(path)
        migrated, changed = _migrate_event_records(records, session_id=session_id)
        if changed:
            self._rewrite_event_records(path, migrated)
        return migrated

    def _read_event_records_from_path(self, path: Path) -> list[EventRecord]:
        loaded = load_event_records(path, missing_ok=True)
        return list(loaded.records)

    def _rewrite_event_records(self, path: Path, records: list[EventRecord]) -> None:
        write_event_records(path, records)

    def load(self, session_id: str) -> Session | None:
        """Reconstruct a Session entirely from event records in JSONL."""
        path = next((candidate for candidate in self._path_candidates(session_id) if candidate.exists()), self._path(session_id))
        if not path.exists():
            return None

        metadata: SessionMetadataPayload | None = None
        # Checkpoints are rebuilt from the event stream:
        #   hitl.requested → create a Checkpoint entry (entity_id = event.entity_id)
        #   hitl.resolved  → populate .human_feedback on the matching entry
        checkpoint_by_entity: dict[str, Checkpoint] = {}
        checkpoint_order: list[str] = []
        turn_prompts: dict[str, str] = {}
        turn_events: dict[str, list[ModelRequestEvent | ModelResponseEvent]] = {}
        turn_order: list[str] = []
        status = SessionStatus.ACTIVE

        for record in self.read_event_records(session_id):
            event_type = record.event_type
            data = record.data

            if event_type == "SessionMetadataEvent":
                try:
                    metadata = SessionMetadataPayload.model_validate(data)
                except ValidationError:
                    continue
            elif event_type in ("CheckpointSubmittedEvent", "CheckpointFeedbackEvent"):
                _apply_checkpoint_event(
                    checkpoint_by_entity, checkpoint_order, data,
                    event_type=event_type,
                )
            elif event_type == "ExecutionResultEvent":
                # Track status based on the LATEST execution result.
                # A session may have multiple executions (e.g. checkpoint
                # resume after a suspended run), so always update.
                status = _status_from_execution_result_data(status, data)
            elif event_type == "ConversationTurnStartEvent":
                turn_id = string_value(data.get("turn_id"))
                if turn_id and turn_id not in turn_prompts:
                    turn_prompts[turn_id] = string_value(data.get("user_prompt"))
                    turn_events.setdefault(turn_id, [])
                    turn_order.append(turn_id)
            elif event_type in {"ModelRequestEvent", "ModelResponseEvent"}:
                turn_id = string_value(data.get("turn_id"))
                if not turn_id:
                    continue
                event = reconstitute_event(event_type, data)
                if not isinstance(event, (ModelRequestEvent, ModelResponseEvent)):
                    continue
                turn_events.setdefault(turn_id, []).append(event)
                if turn_id not in turn_order:
                    turn_order.append(turn_id)
            elif event_type == "ConversationTurnCompleteEvent":
                turn_id = string_value(data.get("turn_id"))
                if turn_id and turn_id not in turn_order:
                    turn_order.append(turn_id)

        messages = _turns_to_messages(turn_events, turn_prompts, turn_order)

        checkpoints = [checkpoint_by_entity[eid] for eid in checkpoint_order]

        return Session(
            id=(metadata.session_id if metadata is not None else "") or session_id,
            messages=messages,
            created_at=metadata.created_at if metadata is not None else "",
            parent_session_id=metadata.parent_session_id if metadata is not None else "",
            task_id=metadata.task_id if metadata is not None else "",
            trigger=metadata.trigger if metadata is not None else "",
            status=status,
            checkpoints=checkpoints,
            executor=ExecutorSpec.model_validate(metadata.executor) if metadata is not None else ExecutorSpec.inherit(),
        )

    def list_sessions(self) -> list[str]:
        return [path.stem for path in self.sessions_root.glob("*.jsonl")]

    def iter_session_metadata(self) -> Iterator[tuple[Path, JsonMap]]:
        """Yield (path, metadata_dict) for each session JSONL file.

        Scans event-only JSONL files for SessionMetadataEvent and
        CheckpointSubmittedEvent/CheckpointFeedbackEvent domain events.
        """
        for path in self.sessions_root.glob("*.jsonl"):
            metadata: SessionMetadataPayload | None = None
            status = SessionStatus.ACTIVE
            checkpoint_by_entity: dict[str, Checkpoint] = {}
            checkpoint_order: list[str] = []
            records, changed = _migrate_event_records(
                self._read_event_records_from_path(path),
                session_id=path.stem,
            )
            if changed:
                self._rewrite_event_records(path, records)
            for record in records:
                event_type = record.event_type
                data = record.data
                if event_type == "SessionMetadataEvent":
                    try:
                        metadata = SessionMetadataPayload.model_validate(data)
                    except ValidationError:
                        continue
                elif event_type in ("CheckpointSubmittedEvent", "CheckpointFeedbackEvent"):
                    _apply_checkpoint_event(
                        checkpoint_by_entity, checkpoint_order, data,
                        event_type=event_type,
                    )
                elif event_type == "ExecutionResultEvent":
                    status = _status_from_execution_result_data(status, data)
            if metadata is not None:
                metadata_dict = {
                    "id": metadata.session_id,
                    "created_at": metadata.created_at,
                    "parent_session_id": metadata.parent_session_id,
                    "task_id": metadata.task_id,
                    "trigger": metadata.trigger,
                    "status": status.value,
                    "executor": dict(metadata.executor),
                }
                metadata_dict["checkpoints"] = [
                    checkpoint_by_entity[eid].model_dump(mode="json")
                    for eid in checkpoint_order
                ]
                yield path, metadata_dict

    def load_single_metadata(self, session_id: str) -> JsonMap | None:
        """Load metadata for a single session (used by staleness re-derive)."""
        path = self._path(session_id)
        if not path.exists():
            return None
        metadata: SessionMetadataPayload | None = None
        status = SessionStatus.ACTIVE
        checkpoint_by_entity: dict[str, Checkpoint] = {}
        checkpoint_order: list[str] = []
        records, changed = _migrate_event_records(
            self._read_event_records_from_path(path),
            session_id=session_id,
        )
        if changed:
            self._rewrite_event_records(path, records)
        for record in records:
            event_type = record.event_type
            data = record.data
            if event_type == "SessionMetadataEvent":
                try:
                    metadata = SessionMetadataPayload.model_validate(data)
                except ValidationError:
                    continue
            elif event_type in ("CheckpointSubmittedEvent", "CheckpointFeedbackEvent"):
                _apply_checkpoint_event(
                    checkpoint_by_entity, checkpoint_order, data,
                    event_type=event_type,
                )
            elif event_type == "ExecutionResultEvent":
                status = _status_from_execution_result_data(status, data)
        if metadata is None:
            return None
        metadata_dict: JsonMap = {
            "id": metadata.session_id,
            "created_at": metadata.created_at,
            "parent_session_id": metadata.parent_session_id,
            "task_id": metadata.task_id,
            "trigger": metadata.trigger,
            "status": status.value,
            "executor": dict(metadata.executor),
            "checkpoints": [
                checkpoint_by_entity[eid].model_dump(mode="json")
                for eid in checkpoint_order
            ],
        }
        return metadata_dict

    def delete(self, session_id: str) -> bool:
        deleted = False
        for path in self._path_candidates(session_id):
            if path.exists():
                path.unlink()
                deleted = True
        return deleted


# ── Module-level helpers ────────────────────────────────────────────


def _apply_checkpoint_event(
    checkpoint_by_entity: dict[str, Checkpoint],
    order: list[str],
    data: JsonMap,
    event_type: str,
) -> None:
    """Fold a checkpoint domain event into the running checkpoint map."""
    if event_type == "CheckpointSubmittedEvent":
        try:
            payload = CheckpointSubmittedPayload.model_validate(data)
        except ValidationError:
            return
        checkpoint = payload.to_checkpoint()
        if not checkpoint.entity_id or checkpoint.entity_id in checkpoint_by_entity:
            return
        checkpoint_by_entity[checkpoint.entity_id] = checkpoint
        order.append(checkpoint.entity_id)

    elif event_type == "CheckpointFeedbackEvent":
        try:
            payload = CheckpointFeedbackPayload.model_validate(data)
        except ValidationError:
            return
        existing = checkpoint_by_entity.get(payload.entity_id)
        if existing is not None:
            if payload.feedback:
                existing.human_feedback = payload.feedback


def _messages_to_turn_records(
    messages: list[MessageDict],
    *,
    timestamp: str,
) -> list[SavedTurnRecords]:
    payloads: list[SavedTurnRecords] = []
    index = 0
    while index < len(messages):
        entry = messages[index]
        role = string_value(entry.get("role"))
        content = string_value(entry.get("content"))
        start_event: JsonMap | None = None
        turn_message_records: list[SavedTurnMessageRecord] = []

        if role == "user":
            start_event = {
                "agent_name": "session",
                "user_prompt": content,
                "system_prompt": None,
                "timestamp": timestamp,
            }
            turn_message_records.append(SavedTurnMessageRecord(
                event_type="ModelRequestEvent",
                data={
                    "agent_name": "session",
                    "message_index": 0,
                    "message_kind": "request",
                    "parts": [{"part_kind": "user-prompt", "content": content}],
                    "instructions": None,
                    "timestamp": timestamp,
                },
            ))
            if index + 1 < len(messages):
                nxt = messages[index + 1]
                if string_value(nxt.get("role")) == "assistant":
                    turn_message_records.append(SavedTurnMessageRecord(
                        event_type="ModelResponseEvent",
                        data={
                            "agent_name": "session",
                            "message_index": 1,
                            "message_kind": "response",
                            "parts": [{"part_kind": "text", "content": string_value(nxt.get("content"))}],
                            "timestamp": timestamp,
                        },
                    ))
                    index += 1
        elif role == "assistant":
            start_event = {
                "agent_name": "session",
                "user_prompt": "",
                "system_prompt": None,
                "timestamp": timestamp,
            }
            turn_message_records.append(SavedTurnMessageRecord(
                event_type="ModelResponseEvent",
                data={
                    "agent_name": "session",
                    "message_index": 0,
                    "message_kind": "response",
                    "parts": [{"part_kind": "text", "content": content}],
                    "timestamp": timestamp,
                },
            ))

        if start_event and turn_message_records:
            payloads.append(SavedTurnRecords(
                start=start_event,
                messages=turn_message_records,
                complete={
                    "agent_name": "session",
                    "total_messages": len(turn_message_records),
                    "total_usage": None,
                    "timestamp": timestamp,
                },
            ))
        index += 1
    return payloads


def _turns_to_messages(
    turns: dict[str, list[ModelRequestEvent | ModelResponseEvent]],
    prompts: dict[str, str],
    order: list[str],
) -> list[MessageDict]:
    messages: list[MessageDict] = []
    for turn_id in order:
        user_text, assistant_text = visible_turn_texts(
            turns.get(turn_id, []),
            fallback_user_prompt=prompts.get(turn_id, ""),
        )
        if (
            user_text
            and not assistant_text
            and len(messages) >= 2
            and messages[-2]["role"] == "user"
            and messages[-1]["role"] == "assistant"
            and messages[-2]["content"] == user_text
        ):
            continue
        if user_text:
            messages.append({"role": "user", "content": user_text})
        if assistant_text:
            messages.append({"role": "assistant", "content": assistant_text})
    return messages


def _migrate_event_records(
    records: list[EventRecord],
    *,
    session_id: str,
) -> tuple[list[EventRecord], bool]:
    if not records:
        return records, False

    turns_with_message_events = {
        string_value(record.data.get("turn_id"))
        for record in records
        if record.event_type in {"ModelRequestEvent", "ModelResponseEvent"}
        and string_value(record.data.get("turn_id"))
    }

    migrated: list[EventRecord] = []
    changed = False

    for record in records:
        if record.event_type in _LIVE_ONLY_EVENT_TYPES:
            changed = True
            continue

        if record.event_type != "ConversationTurnCompleteEvent":
            migrated.append(record)
            continue

        data = dict(record.data)
        turn_id = string_value(data.get("turn_id"))
        embedded_messages = data.pop("messages", None)
        if embedded_messages is not None:
            changed = True

        if (
            turn_id
            and isinstance(embedded_messages, list)
            and turn_id not in turns_with_message_events
        ):
            agent_name = string_value(data.get("agent_name")) or "session"
            for index, message in enumerate(embedded_messages):
                message_record = _message_record_from_embedded_payload(
                    message,
                    turn_id=turn_id,
                    agent_name=agent_name,
                    message_index=index,
                    default_timestamp=record.timestamp or string_value(data.get("timestamp")),
                    session_id=record.session_id or session_id,
                )
                if message_record is None:
                    continue
                migrated.append(message_record)

        migrated.append(record.model_copy(update={"data": data}))

    return migrated, changed


def _message_record_from_embedded_payload(
    payload: JsonValue,
    *,
    turn_id: str,
    agent_name: str,
    message_index: int,
    default_timestamp: str,
    session_id: str,
) -> EventRecord | None:
    if not isinstance(payload, dict):
        return None

    message_kind = string_value(payload.get("message_kind"))
    if message_kind not in {"request", "response"}:
        return None

    data: JsonMap = {str(key): value for key, value in payload.items()}
    raw_parts = data.get("parts")
    if isinstance(raw_parts, list):
        normalized_parts: list[JsonValue] = []
        for part in raw_parts:
            if not isinstance(part, dict):
                normalized_parts.append(part)
                continue
            normalized_part: JsonMap = {str(key): value for key, value in part.items()}
            part_kind = string_value(normalized_part.get("part_kind"))
            if message_kind == "request" and part_kind in {"", "text"}:
                normalized_part["part_kind"] = "user-prompt"
            elif message_kind == "response" and not part_kind:
                normalized_part["part_kind"] = "text"
            normalized_parts.append(normalized_part)
        data["parts"] = normalized_parts
    data.setdefault("turn_id", turn_id)
    data.setdefault("agent_name", agent_name)
    data.setdefault("message_index", message_index)
    data.setdefault("timestamp", string_value(payload.get("timestamp")) or default_timestamp)

    return EventRecord(
        event_type="ModelRequestEvent" if message_kind == "request" else "ModelResponseEvent",
        session_id=session_id,
        timestamp=string_value(data.get("timestamp")) or default_timestamp,
        data=data,
    )
