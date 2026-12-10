from __future__ import annotations


def test_workspace_recorder_sanitizes_unknown_tool_return_content(tmp_path):
    from sqlmodel import Session as DBSession, select

    from intent_claw.context import RequestContext, _current_request
    from intent_claw.session.index_sink import SessionIndexSink
    from intent_claw.workspace.db import SessionRecord
    from intent_claw.store import get_workspace_engine, init_workspace_db
    from intent_core.models.event import ToolReturnPartEvent
    from intent_core.tracing.models import EventRecord
    from mtp.infra.registry import Registry
    from mtp.tools import _NamespaceProxy

    init_workspace_db(tmp_path)
    sink = SessionIndexSink(workspace=tmp_path)

    registry = Registry()
    registry.register_namespace("calc", None)
    registry.register_namespace_tool("calc", "ping", lambda: "pong")
    proxy = _NamespaceProxy(registry.get_namespace("calc"))

    token = _current_request.set(
        RequestContext(channel="api", session_id="serialization-test")
    )
    try:
        event = ToolReturnPartEvent(
            turn_id="turn-1",
            agent_name="test",
            message_index=0,
            part_kind="tool-return",
            tool_name="python_exec",
            content={"result": proxy},
            tool_call_id="call-1",
            timestamp="2026-03-25T00:00:00Z",
        )
        dumped = event.model_dump(mode="json")
        assert "_NamespaceProxy" in dumped["content"]["result"]
        event_record = EventRecord(
            event_type=type(event).__name__,
            session_id="api:serialization-test",
            timestamp="2026-03-25T00:00:00Z",
            data=dumped,
        )
        sink.on_record("api:serialization-test", event_record, event=event)
    finally:
        _current_request.reset(token)

    engine = get_workspace_engine(tmp_path)
    with DBSession(engine) as session:
        row = session.exec(select(SessionRecord)).first()

    assert row is not None
    assert row.session_id == "serialization-test"
    assert row.updated_at


def test_recorder_persists_only_durable_agent_events(tmp_path):
    from intent_core.models.event import MessagePart, ModelRequestEvent, TextPartEvent
    from intent_core.runtime.aio import run_sync
    from intent_core.runtime.event import EventBus
    from intent_core.tracing.record import Recorder

    context_file = tmp_path / "session.jsonl"
    event_bus = EventBus()
    recorder = Recorder(
        session_id="sess-1",
        graph_name="workspace",
        context_file=context_file,
    )
    recorder.attach(event_bus)
    recorder.start()

    event_bus.publish(
        ModelRequestEvent(
            turn_id="turn-1",
            agent_name="test",
            message_index=0,
            parts=[MessagePart(part_kind="user-prompt", content="hello")],
            timestamp="2026-04-15T00:00:00Z",
        )
    )
    event_bus.publish(
        TextPartEvent(
            turn_id="turn-1",
            agent_name="test",
            message_index=1,
            content="world",
            timestamp="2026-04-15T00:00:01Z",
        )
    )

    run_sync(event_bus.flush(), timeout=2.0)
    recorder.stop()
    run_sync(event_bus.shutdown(), timeout=2.0)

    events, errors = Recorder.parse_events(context_file)
    assert errors == []
    assert [event.event_type for event in events] == ["ModelRequestEvent"]


def test_recorder_persists_matching_protobuf_aop_events(tmp_path):
    from intent_core.aop import AOPEmitter
    from intent_core.runtime.aio import run_sync
    from intent_core.runtime.event import EventBus
    from intent_core.tracing.journal import JournalSink
    from intent_core.tracing.record import Recorder

    sessions_dir = tmp_path / "sessions"
    event_bus = EventBus()
    recorder = Recorder(
        session_id="sess-aop",
        graph_name="workspace",
        sinks=[JournalSink(session_id="sess-aop", base_dir=sessions_dir)],
    )
    recorder.attach(event_bus)
    recorder.start()

    event_bus.publish(AOPEmitter("other-session", "test").message("ignore me"))
    event_bus.publish(AOPEmitter("sess-aop", "test").message("persist me"))

    run_sync(event_bus.flush(), timeout=2.0)
    recorder.stop()
    run_sync(event_bus.shutdown(), timeout=2.0)

    events, errors = Recorder.parse_events(sessions_dir / "sess-aop.jsonl")
    assert errors == []
    assert len(events) == 1
    assert events[0].event_type == "AOPEvent"
    assert events[0].session_id == "sess-aop"
    assert events[0].data["sessionId"] == "sess-aop"
    assert events[0].data["message"]["content"][0]["text"]["text"] == "persist me"


def test_session_index_uses_typed_event_request_context(tmp_path):
    from sqlmodel import Session as DBSession, select

    from intent_claw.models.checkpoint import Checkpoint
    from intent_claw.models.checkpoint import CheckpointSubmittedEvent
    from intent_claw.session.index_sink import SessionIndexSink
    from intent_claw.store import get_workspace_engine, init_workspace_db
    from intent_claw.workspace.db import SessionRecord
    from intent_core.models.event import EventRequestContext
    from intent_core.tracing.models import EventRecord

    init_workspace_db(tmp_path)
    sink = SessionIndexSink(workspace=tmp_path)
    event = CheckpointSubmittedEvent(
        checkpoint=Checkpoint(
            entity_id="cp-1",
            kind="plan",
            title="Plan",
            content="Review this plan",
        )
    )
    event.bind_request_context(
        EventRequestContext(
            channel="task",
            session_id="sess-ctx",
            task_id="task-ctx",
            trigger="remote",
            workspace_name="aide",
            task_name="real-task",
            task_pattern="ralphloop",
        )
    )

    sink.on_record(
        "task:sess-ctx",
        EventRecord(
            event_type=type(event).__name__,
            session_id="task:sess-ctx",
            timestamp="2026-05-17T00:00:00Z",
            data=event.model_dump(mode="json"),
        ),
        event=event,
    )

    engine = get_workspace_engine(tmp_path)
    with DBSession(engine) as session:
        row = session.exec(select(SessionRecord)).first()

    assert row is not None
    assert row.session_id == "sess-ctx"
    assert row.channel == "task"
    assert row.task_id == "task-ctx"
    assert row.source == "remote"
    assert row.get_checkpoints()[0].entity_id == "cp-1"
