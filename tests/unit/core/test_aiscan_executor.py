from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from google.protobuf import any_pb2
from google.protobuf.json_format import MessageToJson, Parse
from google.protobuf.message import Message
from pydantic import BaseModel

from intent_core.aop import (
    chat_pb2,
    content_pb2,
    envelope_pb2,
    event_pb2,
    exec_protocol_pb2,
    parse_json_envelope,
    protocol_pb2,
    unwrap_core,
    wrap,
)
from intent_core.executor.aiscan import AiscanExecutor


class StructuredResult(BaseModel):
    answer: str


class EventCollector:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def publish(self, event: Any) -> None:
        self.events.append(event)

    def of_type(self, event_type: type) -> list[Any]:
        return [event for event in self.events if isinstance(event, event_type)]


class AsyncLineIter:
    def __init__(self, frames: list[Message]) -> None:
        self.lines = [
            (
                MessageToJson(frame, preserving_proto_field_name=False, indent=None)
                + "\n"
            ).encode()
            for frame in frames
        ]
        self.index = 0

    def __aiter__(self) -> "AsyncLineIter":
        return self

    async def __anext__(self) -> bytes:
        if self.index >= len(self.lines):
            raise StopAsyncIteration
        line = self.lines[self.index]
        self.index += 1
        return line


class AsyncChunkReader:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def read(self, _size: int = -1) -> bytes:
        data, self.data = self.data, b""
        return data


def mock_process(
    frames: list[Message], *, returncode: int = 0, stderr: bytes = b""
) -> AsyncMock:
    proc = AsyncMock()
    proc.stdin = AsyncMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.stdin.close = MagicMock()
    proc.stdin.wait_closed = AsyncMock()
    proc.stdout = AsyncLineIter(frames)
    proc.stderr = AsyncChunkReader(stderr)
    proc.wait = AsyncMock(return_value=returncode)
    proc.returncode = returncode
    return proc


def agent_events(events: list[event_pb2.Event]) -> list[envelope_pb2.Envelope]:
    return [
        wrap(f"frame-{index}", protocol_pb2.ProtocolMessage(event=event))
        for index, event in enumerate(events, start=1)
    ]


def aop_event(seq: int, **payload: Message) -> event_pb2.Event:
    return event_pb2.Event(
        id=f"event-{seq}",
        session_id="turn-1",
        turn_id="turn-1",
        emitter="aiscan",
        seq=seq,
        **payload,
    )


def successful_events() -> list[envelope_pb2.Envelope]:
    return agent_events(
        [
            aop_event(1, session_started=event_pb2.SessionStarted(model="test")),
            aop_event(
                2,
                message_delta=event_pb2.MessageDelta(
                    message_id="message-1", text="hel"
                ),
            ),
            aop_event(
                3,
                message_delta=event_pb2.MessageDelta(message_id="message-1", text="lo"),
            ),
            aop_event(
                4,
                message=content_pb2.Message(
                    id="message-1",
                    role="assistant",
                    content=[
                        content_pb2.Content(text=content_pb2.TextContent(text="hello"))
                    ],
                ),
            ),
            aop_event(
                5,
                usage=event_pb2.TokenUsage(
                    input_tokens=4, output_tokens=1, total_tokens=5
                ),
            ),
            aop_event(6, turn_ended=event_pb2.TurnEnded(stop_reason="completed")),
        ]
    )


def written_server_frames(
    proc: AsyncMock,
) -> list[tuple[envelope_pb2.Envelope, protocol_pb2.ProtocolMessage]]:
    return [
        (envelope, unwrap_core(envelope))
        for line in proc.stdin.write.call_args.args[0].decode().splitlines()
        for envelope in [Parse(line, envelope_pb2.Envelope())]
    ]


def test_build_cmd_contains_only_runtime_configuration() -> None:
    executor = AiscanExecutor(model="deepseek-chat", base_url="https://api.example/v1")

    assert executor._build_cmd() == [
        "aiscan",
        "agent",
        "--transport",
        "stdio",
        "--model",
        "deepseek-chat",
        "--base-url",
        "https://api.example/v1",
    ]
    frames = [
        unwrap_core(Parse(line, envelope_pb2.Envelope()))
        for line in executor._build_input("turn-1", "user", "system", None, "session-1")
        .decode()
        .splitlines()
    ]
    assert [frame.WhichOneof("message") for frame in frames] == [
        "open_session_request",
        "run_turn_request",
    ]
    assert frames[0].open_session_request == chat_pb2.OpenSessionRequest(
        session_id="session-1"
    )
    assert frames[1].run_turn_request.session_id == "session-1"
    assert frames[1].run_turn_request.turn_id == "turn-1"
    assert frames[1].run_turn_request.input.content[0].text.text == (
        "<system-instructions>\nsystem\n</system-instructions>\n\nuser"
    )


def test_parse_json_envelope_discards_only_unknown_any_extensions() -> None:
    known_extension = any_pb2.Any()
    known_extension.Pack(
        exec_protocol_pb2.ProtocolMessage(
            output=exec_protocol_pb2.Output(
                stream=exec_protocol_pb2.STREAM_STDOUT,
                data=b"ok",
            )
        )
    )
    event = aop_event(1, status=event_pb2.Status(state="running"))
    event.extensions.append(known_extension)
    frame = agent_events([event])[0]
    value = json.loads(MessageToJson(frame))
    value["payload"]["event"]["extensions"].append(
        {
            "@type": "type.googleapis.com/aiscan.agent.LLMRequestDetail",
            "model": "test-model",
            "messages": 2,
        }
    )

    message = unwrap_core(parse_json_envelope(json.dumps(value)))

    assert message.event.status.state == "running"
    assert len(message.event.extensions) == 1
    parsed_extension = exec_protocol_pb2.ProtocolMessage()
    assert message.event.extensions[0].Unpack(parsed_extension)
    assert parsed_extension.output.data == b"ok"


@pytest.mark.asyncio
async def test_run_uses_stdio_aop_and_workspace_cwd(tmp_path: Path) -> None:
    bus = EventCollector()
    executor = AiscanExecutor(
        model="test-model",
        api_key="secret",
        workspace=tmp_path,
        event_bus=bus,
    )
    proc = mock_process(successful_events())

    with (
        patch.object(AiscanExecutor, "_make_turn_id", return_value="turn-1"),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)) as create,
    ):
        response = await executor.run("hello", system="be concise")

    assert response.message == "hello"
    frames = written_server_frames(proc)
    assert [message.WhichOneof("message") for _, message in frames] == [
        "open_session_request",
        "run_turn_request",
    ]
    assert (
        frames[1][1].run_turn_request.input.content[0].text.text.endswith("\n\nhello")
    )
    kwargs = create.await_args.kwargs
    assert kwargs["cwd"] == str(tmp_path)
    assert kwargs["env"]["AISCAN_API_KEY"] == "secret"
    records = bus.of_type(event_pb2.Event)
    assert [record.WhichOneof("payload") for record in records] == [
        "session_started",
        "message_delta",
        "message_delta",
        "message",
        "usage",
        "turn_ended",
    ]
    assert [record.seq for record in records] == list(range(1, 7))


@pytest.mark.asyncio
async def test_run_rejects_non_aop_stdout() -> None:
    executor = AiscanExecutor()
    proc = mock_process([])
    proc.stdout = AsyncLineIter([])

    async def invalid_lines():
        yield b"human output\n"

    proc.stdout = invalid_lines()
    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
        with pytest.raises(RuntimeError, match="invalid AOP Envelope JSON stdout"):
            await executor.run("hello")


@pytest.mark.asyncio
async def test_run_surfaces_aop_session_error() -> None:
    executor = AiscanExecutor()
    proc = mock_process(
        agent_events(
            [
                aop_event(
                    1,
                    turn_ended=event_pb2.TurnEnded(
                        stop_reason="error",
                        error=event_pb2.ProtocolError(
                            code="provider_error", message="provider failed"
                        ),
                    ),
                ),
            ]
        )
    )

    with (
        patch.object(AiscanExecutor, "_make_turn_id", return_value="turn-1"),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)),
    ):
        with pytest.raises(RuntimeError, match="provider failed"):
            await executor.run("hello")


@pytest.mark.asyncio
async def test_run_validates_structured_output_with_pydantic() -> None:
    final = '{"answer":"ok"}'
    proc = mock_process(
        agent_events(
            [
                aop_event(
                    1,
                    message=content_pb2.Message(
                        id="message-1",
                        role="assistant",
                        content=[
                            content_pb2.Content(
                                text=content_pb2.TextContent(text=final)
                            )
                        ],
                    ),
                ),
                aop_event(2, turn_ended=event_pb2.TurnEnded(stop_reason="completed")),
            ]
        )
    )
    executor = AiscanExecutor()

    with (
        patch.object(AiscanExecutor, "_make_turn_id", return_value="turn-1"),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)),
    ):
        response = await executor.run("return json", schema=StructuredResult)

    assert response.data == StructuredResult(answer="ok")
    prompt = (
        written_server_frames(proc)[1][1].run_turn_request.input.content[0].text.text
    )
    assert prompt.endswith("</output-schema>\n\nreturn json")
    assert '"title":"StructuredResult"' in prompt
    assert '"required":["answer"]' in prompt
