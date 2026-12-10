import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from google.protobuf.json_format import MessageToDict

from intent_claw.gateway.app import _publish_worker_event, create_app
from intent_claw.gateway.aop_service import AOPService
from intent_core.aop import (
    chat_pb2,
    content_pb2,
    event_pb2,
    protocol_pb2,
    unwrap_core,
    wrap,
)
from intent_core.tracing.models import EventRecord


class FakeSessions:
    def __init__(self) -> None:
        self.records: dict[str, list[EventRecord]] = {}

    def read_event_records(self, session_id: str) -> list[EventRecord]:
        return self.records.get(session_id, [])

    def append_event(self, session_id: str, record: EventRecord) -> None:
        self.records.setdefault(session_id, []).append(record)


class FakeWorkspaces:
    def __init__(self) -> None:
        self.bindings: dict[str, str] = {}
        self.sessions = FakeSessions()

    def find_workspace_by_binding(self, channel: str, session_id: str):
        name = self.bindings.get(session_id) if channel == "aop" else None
        return SimpleNamespace(name=name) if name else None

    def bind_workspace(self, workspace: str, channel: str, session_id: str):
        if workspace != "workspace-1":
            raise ValueError(f"Workspace '{workspace}' not found")
        self.bindings[session_id] = workspace
        return SimpleNamespace(name=workspace)

    def unbind_workspace(self, channel: str, session_id: str):
        self.bindings.pop(session_id, None)
        return []

    def session_manager(self, workspace: str):
        assert workspace == "workspace-1"
        return self.sessions


class FakeGateway:
    def __init__(self) -> None:
        self.requests = []
        self.cancelled = asyncio.Event()

    async def submit_input(self, request, *, workspace: str, wait: bool):
        self.requests.append((request, workspace, wait))
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


class FakeEventBus:
    def __init__(self) -> None:
        self.published = []

    def publish(self, event) -> None:
        self.published.append(event)

    def stream(self, **kwargs):  # pragma: no cover - WatchEvents owns this path
        raise AssertionError(f"unexpected stream: {kwargs}")


def test_worker_aop_event_is_persisted_in_registered_workspace():
    workspaces = FakeWorkspaces()
    event_bus = FakeEventBus()
    event = event_pb2.Event(
        id="event-worker-1",
        session_id="task:session-1",
        turn_id="turn-1",
        emitter="PydanticExecutor",
        seq=3,
        message=content_pb2.Message(
            id="message-worker-1",
            role="assistant",
            content=[
                content_pb2.Content(text=content_pb2.TextContent(text="worker output"))
            ],
        ),
    )
    payload = {
        "event_type": "AOPEvent",
        "session_id": event.session_id,
        "timestamp": "2026-08-13T00:00:00Z",
        "data": MessageToDict(event, preserving_proto_field_name=False),
    }

    assert _publish_worker_event(
        event_bus,
        payload,
        workspace_manager=workspaces,
        workspace="workspace-1",
    )

    records = workspaces.sessions.read_event_records(event.session_id)
    assert len(records) == 1
    assert records[0].event_type == "AOPEvent"
    assert records[0].session_id == event.session_id
    assert records[0].data["message"]["content"][0]["text"]["text"] == "worker output"
    assert event_bus.published == [event]


async def request(service: AOPService, request_id: str, **message):
    responses = [
        response
        async for response in service.dispatch(
        wrap(request_id, protocol_pb2.ProtocolMessage(**message))
        )
    ]
    assert len(responses) == 1
    assert responses[0].reply_to == request_id
    return unwrap_core(responses[0])


async def test_aop_envelopes_route_idempotently_and_list_protojson_events():
    workspaces = FakeWorkspaces()
    gateway = FakeGateway()
    service = AOPService(workspaces, gateway, FakeEventBus())

    opened = await request(
        service,
        "open-1",
        open_session_request=chat_pb2.OpenSessionRequest(
        session_id="session-1",
        node_id="workspace-1",
        ),
    )
    assert opened.open_session_response.accepted.id == "session-1"

    turn = chat_pb2.RunTurnRequest(
        session_id="session-1",
        turn_id="turn-1",
        input=content_pb2.Message(
            id="message-1",
            role="user",
            content=[content_pb2.Content(text=content_pb2.TextContent(text="hello"))],
        ),
    )
    first = await request(service, "run-1", run_turn_request=turn)
    second = await request(service, "run-1", run_turn_request=turn)
    await asyncio.sleep(0)
    assert first == second
    assert len(gateway.requests) == 1

    conflict = chat_pb2.RunTurnRequest()
    conflict.CopyFrom(turn)
    conflict.input.content[0].text.text = "different"
    rejected = await request(service, "run-1", run_turn_request=conflict)
    assert rejected.run_turn_response.rejected.code == "ALREADY_EXISTS"
    assert len(gateway.requests) == 1

    event = event_pb2.Event(
        id="event-1",
        session_id="session-1",
        turn_id="turn-1",
        emitter="executor",
        seq=1,
        message=content_pb2.Message(
            id="message-2",
            role="assistant",
            content=[content_pb2.Content(text=content_pb2.TextContent(text="world"))],
        ),
    )
    workspaces.sessions.records["session-1"].append(
        EventRecord(
        event_type="AOPEvent",
        session_id="session-1",
        data=MessageToDict(event),
        )
    )
    listed = await request(
        service,
        "list-1",
        list_events_request=chat_pb2.ListEventsRequest(
        session_id="session-1",
        ),
    )
    assert listed.list_events_response.next_cursor == "2"
    assert (
        listed.list_events_response.events[0].event.WhichOneof("payload")
        == "session_started"
    )
    assert listed.list_events_response.events[1].event == event

    canceled = await request(
        service,
        "cancel-1",
        cancel_turn_request=chat_pb2.CancelTurnRequest(
        session_id="session-1",
        turn_id="turn-1",
        ),
    )
    assert canceled.cancel_turn_response.accepted.state == "canceled"
    await asyncio.wait_for(gateway.cancelled.wait(), timeout=1)


async def test_aop_request_journal_survives_service_restart(tmp_path):
    path = tmp_path / "intent.db"
    payload = chat_pb2.OpenSessionRequest(node_id="workspace-1", title="original")
    first = await AOPService(
        FakeWorkspaces(), FakeGateway(), FakeEventBus(), path
    ).open_session(
        "open-durable",
        payload,
    )
    assert first.accepted.id

    restarted = AOPService(FakeWorkspaces(), FakeGateway(), FakeEventBus(), path)
    replayed = await restarted.open_session("open-durable", payload)
    assert replayed == first

    conflict = chat_pb2.OpenSessionRequest()
    conflict.CopyFrom(payload)
    conflict.title = "different"
    rejected = await restarted.open_session("open-durable", conflict)
    assert rejected.rejected.code == "ALREADY_EXISTS"


def test_aop_application_websocket_uses_binary_envelopes():
    app = create_app(
        workspace_manager=FakeWorkspaces(),
        event_bus=MagicMock(),
        cron_scheduler=MagicMock(),
        channel_manager=MagicMock(),
        gateway=FakeGateway(),
        enable_worker_registry=False,
    )
    outgoing = wrap(
        "open-ws",
        protocol_pb2.ProtocolMessage(
        open_session_request=chat_pb2.OpenSessionRequest(
            session_id="session-ws",
            node_id="workspace-1",
        ),
        ),
    )

    with TestClient(app).websocket_connect("/api/aop/application/ws") as websocket:
        websocket.send_bytes(outgoing.SerializeToString())
        incoming = unwrap_core(type(outgoing).FromString(websocket.receive_bytes()))

    assert incoming.open_session_response.accepted.id == "session-ws"
