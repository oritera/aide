"""AOP protobuf construction shared by all Aide executors."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from threading import Lock
from uuid import uuid4
from weakref import WeakKeyDictionary

from google.protobuf.timestamp_pb2 import Timestamp

from . import content_pb2, event_pb2, value_pb2


def _timestamp() -> Timestamp:
    value = Timestamp()
    value.GetCurrentTime()
    return value


def json_value(value: object) -> value_pb2.EncodedValue:
    return value_pb2.EncodedValue(
        data=json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(),
        media_type="application/json",
    )


def text_content(text: str) -> content_pb2.Content:
    return content_pb2.Content(text=content_pb2.TextContent(text=text))


@dataclass
class _SessionState:
    seq: int = 0
    started: bool = False
    ended: bool = False


_states: WeakKeyDictionary[object, dict[str, _SessionState]] = WeakKeyDictionary()
_states_lock = Lock()


def _session_state(event_bus: object | None, session_id: str) -> _SessionState:
    if event_bus is None:
        return _SessionState()
    event_bus = getattr(event_bus, "_real", event_bus)
    with _states_lock:
        sessions = _states.setdefault(event_bus, {})
        return sessions.setdefault(session_id, _SessionState())


class AOPEmitter:
    """Own IDs, sequence numbers, and generated Event construction."""

    def __init__(
        self,
        session_id: str,
        emitter: str,
        turn_id: str = "",
        event_bus: object | None = None,
    ) -> None:
        self.session_id = session_id
        self.emitter = emitter
        self.turn_id = turn_id
        self._state = _session_state(event_bus, session_id)

    def _event(self, **payload: object) -> event_pb2.Event:
        with _states_lock:
            self._state.seq += 1
            seq = self._state.seq
        return event_pb2.Event(
            id=uuid4().hex,
            emitted_at=_timestamp(),
            session_id=self.session_id,
            turn_id=self.turn_id,
            emitter=self.emitter,
            seq=seq,
            **payload,
        )

    def session_started(self, model: str = "") -> event_pb2.Event | None:
        with _states_lock:
            if self._state.started:
                return None
            self._state.started = True
        return self._event(session_started=event_pb2.SessionStarted(model=model))

    def session_ended(self, reason: str = "completed") -> event_pb2.Event | None:
        with _states_lock:
            if self._state.ended:
                return None
            self._state.ended = True
        return self._event(session_ended=event_pb2.SessionEnded(reason=reason))

    def turn_started(self) -> event_pb2.Event:
        return self._event(turn_started=event_pb2.TurnStarted())

    def turn_ended(self, reason: str = "completed", error: str = "") -> event_pb2.Event:
        ended = event_pb2.TurnEnded(stop_reason=reason)
        if error:
            ended.error.CopyFrom(
                event_pb2.ProtocolError(code="EXECUTOR_ERROR", message=error)
            )
        return self._event(turn_ended=ended)

    def message(
        self, text: str, role: str = "assistant", message_id: str = ""
    ) -> event_pb2.Event:
        return self._event(
            message=content_pb2.Message(
            id=message_id or uuid4().hex,
            role=role,
            content=[text_content(text)],
            )
        )

    def message_delta(self, text: str, message_id: str) -> event_pb2.Event:
        return self._event(
            message_delta=event_pb2.MessageDelta(
            message_id=message_id,
            operation=event_pb2.DELTA_OPERATION_APPEND,
            text=text,
            )
        )

    def reasoning_delta(self, reasoning: str, message_id: str) -> event_pb2.Event:
        return self._event(
            message_delta=event_pb2.MessageDelta(
                message_id=message_id,
                operation=event_pb2.DELTA_OPERATION_APPEND,
                reasoning=reasoning,
            )
        )

    def tool_call(
        self, call_id: str, name: str, arguments: Mapping[str, object]
    ) -> event_pb2.Event:
        return self._event(
            tool_call=content_pb2.ToolCall(
            id=call_id,
            name=name,
            arguments=json_value(dict(arguments)),
            )
        )

    def tool_result(
        self, call_id: str, name: str, output: object, is_error: bool = False
    ) -> event_pb2.Event:
        text = (
            output
            if isinstance(output, str)
            else json.dumps(output, ensure_ascii=False, default=str)
        )
        return self._event(
            tool_result=content_pb2.ToolResult(
            call_id=call_id,
            name=name,
            output=[text_content(text)],
            is_error=is_error,
            )
        )

    def usage(self, values: Mapping[str, object], model: str = "") -> event_pb2.Event:
        details: dict[str, int] = {}
        for key, value in values.items():
            if key not in {
                "input_tokens",
                "output_tokens",
                "total_tokens",
            } and isinstance(value, int):
                details[key] = value
        return self._event(
            usage=event_pb2.TokenUsage(
            input_tokens=int(values.get("input_tokens", 0) or 0),
            output_tokens=int(values.get("output_tokens", 0) or 0),
            total_tokens=int(values.get("total_tokens", 0) or 0),
            model=model,
            detail=details,
            )
        )

    def error(self, message: str, code: str = "EXECUTOR_ERROR") -> event_pb2.Event:
        return self._event(error=event_pb2.ProtocolError(code=code, message=message))

    def provider_frame(
        self, provider: str, protocol: str, payload: bytes
    ) -> event_pb2.Event:
        return self._event(
            provider_frame=event_pb2.ProviderFrame(
            provider=provider,
            protocol=protocol,
            direction=event_pb2.DIRECTION_RESPONSE,
            transport="stdio",
            payload=payload,
            media_type="application/jsonl",
            )
        )
