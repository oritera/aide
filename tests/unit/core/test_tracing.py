"""Tests for intent_core.tracing package."""

from __future__ import annotations

import pytest


# ---------------------------------------------------------------------------
# reconstitute_event
# ---------------------------------------------------------------------------

class TestReconstituteEvent:
    def test_reconstitute_model_request_event(self):
        from intent_core.tracing.reconstitute import reconstitute_event
        from intent_core.models.event import ModelRequestEvent

        data = {
            "turn_id": "t1",
            "agent_name": "test",
            "message_index": 0,
            "parts": [{"part_kind": "user-prompt", "content": "hello"}],
            "timestamp": "2024-01-01T00:00:00",
        }
        event = reconstitute_event("ModelRequestEvent", data)
        assert isinstance(event, ModelRequestEvent)
        assert event.turn_id == "t1"
        assert event.parts[0].content == "hello"

    def test_reconstitute_model_response_event(self):
        from intent_core.tracing.reconstitute import reconstitute_event
        from intent_core.models.event import ModelResponseEvent

        data = {
            "turn_id": "t2",
            "agent_name": "test",
            "message_index": 1,
            "parts": [{"part_kind": "text", "content": "world"}],
            "timestamp": "2024-01-01T00:00:01",
        }
        event = reconstitute_event("ModelResponseEvent", data)
        assert isinstance(event, ModelResponseEvent)
        assert event.parts[0].content == "world"

    def test_reconstitute_unknown_type(self):
        from intent_core.tracing.reconstitute import reconstitute_event

        result = reconstitute_event("NoSuchEvent", {"foo": "bar"})
        assert result is None


# ---------------------------------------------------------------------------
# extract_message_history
# ---------------------------------------------------------------------------

class TestExtractMessageHistory:
    def test_extract_message_history(self):
        from intent_core.tracing.history import extract_message_history
        from intent_core.models.event import ModelRequestEvent, ModelResponseEvent

        records = [
            ("ModelRequestEvent", {
                "turn_id": "t1", "agent_name": "a", "message_index": 0,
                "parts": [{"part_kind": "user-prompt", "content": "hi"}],
                "timestamp": "2024-01-01T00:00:00",
            }),
            ("NodeStartEvent", {
                "node_id": "n1", "node_name": "x", "node_type": "y",
                "step": 1, "total": 2,
            }),
            ("ModelResponseEvent", {
                "turn_id": "t1", "agent_name": "a", "message_index": 1,
                "parts": [{"part_kind": "text", "content": "hey"}],
                "timestamp": "2024-01-01T00:00:01",
            }),
        ]
        result = extract_message_history(records)
        assert len(result) == 2
        assert isinstance(result[0], ModelRequestEvent)
        assert isinstance(result[1], ModelResponseEvent)


# ---------------------------------------------------------------------------
# messages_to_events
# ---------------------------------------------------------------------------

class TestMessagesToEvents:
    def test_messages_to_events(self):
        from intent_core.tracing.history import messages_to_events
        from intent_core.models.event import ModelRequestEvent, ModelResponseEvent

        messages = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi there"},
            {"role": "user", "content": "bye"},
        ]
        events = messages_to_events(messages)
        assert len(events) == 3
        assert isinstance(events[0], ModelRequestEvent)
        assert isinstance(events[1], ModelResponseEvent)
        assert isinstance(events[2], ModelRequestEvent)
        assert events[0].parts[0].content == "hello"
        assert events[1].parts[0].content == "hi there"

    def test_messages_to_events_empty(self):
        from intent_core.tracing.history import messages_to_events

        events = messages_to_events([])
        assert events == []

    def test_messages_to_events_skips_empty_content(self):
        from intent_core.tracing.history import messages_to_events

        events = messages_to_events([{"role": "user", "content": ""}])
        assert events == []


# ---------------------------------------------------------------------------
# round-trip: event → serialize → reconstitute → pydantic_history
# ---------------------------------------------------------------------------

class TestRoundTrip:
    def test_round_trip(self):
        from intent_core.tracing.history import messages_to_events, events_to_pydantic_history
        from pydantic_ai.messages import ModelRequest, ModelResponse

        messages = [
            {"role": "user", "content": "question"},
            {"role": "assistant", "content": "answer"},
        ]
        events = messages_to_events(messages)
        assert len(events) == 2

        # Serialize and reconstitute
        from intent_core.tracing.reconstitute import reconstitute_event
        reconstituted = []
        for evt in events:
            data = evt.model_dump(mode="json")
            r = reconstitute_event(type(evt).__name__, data)
            assert r is not None
            reconstituted.append(r)

        history = events_to_pydantic_history(reconstituted)
        assert len(history) == 2
        assert isinstance(history[0], ModelRequest)
        assert isinstance(history[1], ModelResponse)


# ---------------------------------------------------------------------------
# tracing imports
# ---------------------------------------------------------------------------

class TestTracingImports:
    def test_tracing_imports(self):
        from intent_core.tracing import (
            Recorder,
            EventRecord,
            ParseError,
            Tracer,
            Snapshot,
            reconstitute_event,
            extract_message_history,
            messages_to_events,
            events_to_pydantic_history,
        )
        assert all(x is not None for x in [
            Recorder, EventRecord, ParseError,
            Tracer, Snapshot,
            reconstitute_event, extract_message_history,
            messages_to_events, events_to_pydantic_history,
        ])
