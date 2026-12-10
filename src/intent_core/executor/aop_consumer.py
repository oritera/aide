"""State observer and publisher for generated AOP events."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from intent_core.aop.event_pb2 import Event

from intent_core.models.types import UsageMetrics

if TYPE_CHECKING:
    from intent_core.runtime.event import EventPublisher


class AOPConsumer:
    """Publish protobuf AOP and retain only executor result/accounting state."""

    __slots__ = (
        "event_bus", "text_parts", "usage", "count", "errors",
        "completed", "_stream_text",
    )

    def __init__(self, event_bus: EventPublisher | None):
        self.event_bus = event_bus
        self.text_parts: list[str] = []
        self.usage: UsageMetrics = {}
        self.count = 0
        self.errors: list[str] = []
        self.completed = False
        self._stream_text = ""

    @property
    def final_text(self) -> str:
        return self._stream_text or (self.text_parts[-1] if self.text_parts else "")

    @property
    def error_message(self) -> str:
        return "; ".join(self.errors)

    def handle(self, event: Event) -> None:
        self.count += 1
        if self.event_bus:
            self.event_bus.publish(event)

        payload = event.WhichOneof("payload")
        if payload == "message_delta" and event.message_delta.WhichOneof("value") == "text":
            self._stream_text += event.message_delta.text
        elif payload == "message" and event.message.role in ("", "assistant"):
            content = "".join(part.text.text for part in event.message.content if part.WhichOneof("value") == "text")
            if content:
                if self._stream_text and not _text_payloads_match(self._stream_text, content):
                    raise ValueError(
                        "AOP final text does not match streamed text: "
                        f"streamed={self._stream_text!r}, final={content!r}"
                    )
                self.text_parts.append(content)
                self._stream_text = ""
        elif payload == "usage":
            self._on_usage(event.usage)
        elif payload == "error":
            if event.error.message:
                self.errors.append(event.error.message)
        elif payload == "turn_ended":
            self.completed = not event.turn_ended.HasField("error")
            if event.turn_ended.HasField("error") and event.turn_ended.error.message:
                self.errors.append(event.turn_ended.error.message)
        elif payload == "session_ended":
            self.completed = True

    def _on_usage(self, usage: object) -> None:
        values = (
            ("input_tokens", int(getattr(usage, "input_tokens", 0))),
            ("output_tokens", int(getattr(usage, "output_tokens", 0))),
            ("total_tokens", int(getattr(usage, "total_tokens", 0))),
            ("cached_input_tokens", int(getattr(usage, "detail", {}).get("cache_read_tokens", 0))),
        )
        for target, value in values:
            if value:
                self.usage[target] = self.usage.get(target, 0) + value


def _text_payloads_match(streamed: str, final: str) -> bool:
    if streamed == final:
        return True
    try:
        return json.loads(streamed) == json.loads(final)
    except (json.JSONDecodeError, TypeError, ValueError):
        return False
