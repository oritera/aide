"""One-time helpers for merging historical split session files."""

from __future__ import annotations

from pathlib import Path
import shutil

from pydantic import BaseModel, ConfigDict

from intent_claw.session.manager import SessionManager
from intent_core.tracing.jsonl import append_event_record, load_event_records, serialize_event_record
from intent_core.tracing.models import EventRecord, string_value


class SessionMigrationStats(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scanned_files: int = 0
    candidate_files: int = 0
    migrated_files: int = 0
    merged_events: int = 0
    archived_files: int = 0
    skipped_files: int = 0


def merge_split_session_files(
    workspace: Path,
    *,
    archive: bool = True,
    dry_run: bool = False,
) -> SessionMigrationStats:
    manager = SessionManager(workspace)
    archive_dir = manager.layout.conflicts_root / "split_session_archive"

    scanned_files = 0
    candidate_files = 0
    migrated_files = 0
    merged_events = 0
    archived_files = 0
    skipped_files = 0

    for path in sorted(manager.sessions_root.glob("*.jsonl")):
        scanned_files += 1
        records = _read_records(path)
        target_session_id = _detect_target_session_id(records)
        if not target_session_id:
            skipped_files += 1
            continue

        canonical_path = manager._path(target_session_id)
        if path == canonical_path:
            skipped_files += 1
            continue

        candidate_files += 1
        event_records = list(records)
        if not event_records:
            skipped_files += 1
            continue

        if not dry_run and not canonical_path.exists():
            canonical_path.parent.mkdir(parents=True, exist_ok=True)
            canonical_path.touch()

        existing_event_keys = {
            _event_key(record)
            for record in _read_records(canonical_path)
        }

        new_records = [
            record
            for record in event_records
            if _event_key(record) not in existing_event_keys
        ]

        if new_records:
            merged_events += len(new_records)
            migrated_files += 1
            if not dry_run:
                for record in new_records:
                    append_event_record(canonical_path, record)

        if archive:
            archived_files += 1
            if not dry_run:
                archive_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(archive_dir / path.name))

    return SessionMigrationStats(
        scanned_files=scanned_files,
        candidate_files=candidate_files,
        migrated_files=migrated_files,
        merged_events=merged_events,
        archived_files=archived_files,
        skipped_files=skipped_files,
    )


def _read_records(path: Path) -> list[EventRecord]:
    return list(load_event_records(path, missing_ok=True).records)


def _detect_target_session_id(records: list[EventRecord]) -> str:
    target_session_ids = {
        session_id
        for record in records
        for session_id in [_canonical_session_from_event(record)]
        if session_id
    }
    if len(target_session_ids) != 1:
        return ""
    return next(iter(target_session_ids))


def _canonical_session_from_event(record: EventRecord) -> str:
    event_type = record.event_type
    data = record.data
    if event_type == "ExecutionGraphEvent":
        return string_value(data.get("session_id"))
    if event_type in {"MtpToolCallStartEvent", "MtpToolCallCompleteEvent"}:
        session_id = string_value(data.get("session_id"))
        if session_id:
            return session_id
    return ""


def _event_key(record: EventRecord) -> str:
    return serialize_event_record(record)
