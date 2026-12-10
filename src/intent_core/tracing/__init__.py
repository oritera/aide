"""Tracing package — event recording, reconstitution, and history extraction."""

from __future__ import annotations

from importlib import import_module

_EXPORTS: dict[str, str] = {
    "Recorder": "intent_core.tracing.record",
    "EventRecord": "intent_core.tracing.record",
    "ParseError": "intent_core.tracing.record",
    "EventRecordPayload": "intent_core.tracing.jsonl",
    "JsonlEventLoadResult": "intent_core.tracing.jsonl",
    "JsonlLine": "intent_core.tracing.jsonl",
    "append_event_record": "intent_core.tracing.jsonl",
    "iter_jsonl_lines": "intent_core.tracing.jsonl",
    "load_event_records": "intent_core.tracing.jsonl",
    "parse_event_record_line": "intent_core.tracing.jsonl",
    "serialize_event_record": "intent_core.tracing.jsonl",
    "write_event_records": "intent_core.tracing.jsonl",
    "Tracing": "intent_core.tracing.analysis",
    "Tracer": "intent_core.tracing.tracer",
    "Snapshot": "intent_core.tracing.tracer",
    "reconstitute_event": "intent_core.tracing.reconstitute",
    "extract_message_history": "intent_core.tracing.history",
    "messages_to_events": "intent_core.tracing.history",
    "events_to_pydantic_history": "intent_core.tracing.history",
}

__all__ = [
    "Recorder",
    "EventRecord",
    "ParseError",
    "EventRecordPayload",
    "JsonlEventLoadResult",
    "JsonlLine",
    "append_event_record",
    "iter_jsonl_lines",
    "load_event_records",
    "parse_event_record_line",
    "serialize_event_record",
    "write_event_records",
    "Tracing",
    "Tracer",
    "Snapshot",
    "reconstitute_event",
    "extract_message_history",
    "messages_to_events",
    "events_to_pydantic_history",
]


def __getattr__(name: str) -> object:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(module_name)
    return getattr(module, name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
