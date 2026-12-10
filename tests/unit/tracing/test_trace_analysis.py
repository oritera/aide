from __future__ import annotations

import json
from pathlib import Path

import pytest

from intent_core.tracing.analysis import Tracing
from intent_core.tracing.jsonl import (
    JsonlLine,
    load_event_records,
    parse_event_record_line,
    serialize_event_record,
    write_event_records,
)
from intent_core.tracing.models import EventRecord


def test_tracing_builds_tool_projection_without_workspace(tmp_path: Path) -> None:
    records = [
        EventRecord(
            event_type="NodeStartEvent",
            session_id="session-1",
            timestamp="2026-04-08T12:00:01Z",
            data={
                "node_id": "run_action",
                "node_name": "Run Action",
                "node_type": "action",
                "step": 1,
                "total": 1,
            },
        ),
        EventRecord(
            event_type="MtpToolCallCompleteEvent",
            session_id="session-1",
            timestamp="2026-04-08T12:00:02Z",
            data={
                "call_id": "call-1",
                "namespace": "mapping",
                "toolset": "cli",
                "tool_name": "scan",
                "qualified_name": "mapping.cli.scan",
                "result": {"assets": 4},
                "error": "",
                "duration_ms": 32,
            },
        ),
    ]
    path = tmp_path / "session-1.jsonl"
    write_event_records(path, records)

    trace = Tracing.from_jsonl(path)
    result = trace.evidence(node_id="run_action")

    assert result["summary"]["matched_tool_calls"] == 1
    assert result["tool_calls"][0]["qualified_name"] == "mapping.cli.scan"
    assert result["tool_calls"][0]["node_id"] == "run_action"


def test_load_event_records_collects_errors_and_normalizes_events(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps({"_type": "metadata", "id": "ignored"}),
                "{bad json",
                json.dumps(
                    {
                        "_type": "event",
                        "event_type": "SessionMetadataEvent",
                        "session_id": "",
                        "timestamp": "2026-04-08T12:00:00Z",
                        "data": {"created_at": "2026-04-08T12:00:00Z"},
                    }
                ),
            ]
        ),
        encoding="utf-8",
    )

    loaded = load_event_records(path, default_session_id="session-1")

    assert [record.event_type for record in loaded.records] == ["SessionMetadataEvent"]
    assert loaded.records[0].session_id == "session-1"
    assert len(loaded.errors) == 2


def test_event_record_payload_parser_is_the_atomic_trace_boundary() -> None:
    line = JsonlLine(
        line_number=1,
        raw=json.dumps(
            {
                "_type": "event",
                "event_type": "ConversationTurnStartEvent",
                "timestamp": "2026-04-08T12:00:00Z",
                "data": {"turn_id": "turn-1"},
            }
        ),
    )

    record = parse_event_record_line(line, default_session_id="session-1")

    assert record.event_type == "ConversationTurnStartEvent"
    assert record.session_id == "session-1"
    assert record.data == {"turn_id": "turn-1"}


def test_event_record_serializes_through_wire_model() -> None:
    record = EventRecord(
        event_type="SessionMetadataEvent",
        session_id="session-1",
        timestamp="2026-04-08T12:00:00Z",
        data={"created_at": "2026-04-08T12:00:00Z"},
    )

    payload = json.loads(serialize_event_record(record))

    assert payload == {
        "_type": "event",
        "event_type": "SessionMetadataEvent",
        "session_id": "session-1",
        "timestamp": "2026-04-08T12:00:00Z",
        "data": {"created_at": "2026-04-08T12:00:00Z"},
    }


def test_event_record_rejects_non_json_data_at_construction() -> None:
    with pytest.raises(ValueError):
        EventRecord(event_type="BadEvent", data={"bad": object()})
