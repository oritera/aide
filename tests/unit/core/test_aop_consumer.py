from __future__ import annotations

from typing import Any

import pytest

from intent_core.aop import AOPEmitter
from intent_core.aop.event_pb2 import Event
from intent_core.executor.aop_consumer import AOPConsumer


class EventCollector:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def publish(self, event: object, *, detached: bool = False) -> None:
        self.events.append(event)


def emitter() -> AOPEmitter:
    return AOPEmitter("session-1", "executor", "turn-1")


def test_generated_events_are_published_without_projection() -> None:
    bus = EventCollector()
    consumer = AOPConsumer(bus)
    source = emitter().message("done")
    consumer.handle(source)
    assert bus.events == [source]
    assert isinstance(bus.events[0], Event)
    assert consumer.final_text == "done"


def test_delta_and_complete_message_converge() -> None:
    consumer = AOPConsumer(None)
    out = emitter()
    consumer.handle(out.message_delta("hel", "message-1"))
    consumer.handle(out.message_delta("lo", "message-1"))
    consumer.handle(out.message("hello", message_id="message-1"))
    assert consumer.final_text == "hello"


def test_reasoning_delta_does_not_contaminate_final_text() -> None:
    consumer = AOPConsumer(None)
    out = emitter()
    reasoning = out.reasoning_delta("The", "message-1")

    consumer.handle(reasoning)
    consumer.handle(out.message_delta("PONG", "message-1"))
    consumer.handle(out.message("PONG", message_id="message-1"))

    assert reasoning.message_delta.WhichOneof("value") == "reasoning"
    assert consumer.final_text == "PONG"


def test_mismatched_complete_message_is_rejected() -> None:
    consumer = AOPConsumer(None)
    out = emitter()
    consumer.handle(out.message_delta("hello", "message-1"))
    with pytest.raises(ValueError, match="does not match"):
        consumer.handle(out.message("different", message_id="message-1"))


def test_usage_and_terminal_error_are_accumulated() -> None:
    consumer = AOPConsumer(None)
    out = emitter()
    consumer.handle(
        out.usage(
            {
                "input_tokens": 10,
                "output_tokens": 2,
                "total_tokens": 12,
                "cache_read_tokens": 4,
            }
        )
    )
    consumer.handle(out.turn_ended("error", "provider failed"))
    assert consumer.usage == {
        "input_tokens": 10,
        "output_tokens": 2,
        "total_tokens": 12,
        "cached_input_tokens": 4,
    }
    assert consumer.error_message == "provider failed"


def test_tool_payloads_remain_generated_and_structured() -> None:
    bus = EventCollector()
    consumer = AOPConsumer(bus)
    out = emitter()
    consumer.handle(out.tool_call("call-1", "scan", {"target": "example.com"}))
    consumer.handle(out.tool_result("call-1", "scan", {"message": "denied"}, True))
    assert bus.events[0].WhichOneof("payload") == "tool_call"
    assert bus.events[1].tool_result.is_error is True
