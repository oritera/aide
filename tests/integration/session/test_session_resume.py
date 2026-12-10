"""Tests for session resume: contextvar propagation, JSONL/DB loading, gateway resume."""

from __future__ import annotations

import json

import pytest

from intent_claw.models.execution import ExecutionRequest
from intent_core.executor.base import Executor
from intent_core.models.agent import AgentResponse
from intent_core.runtime.aio import run_sync


class _NoopExecutor(Executor):
    def clone(self):
        return self

    async def run(
        self,
        prompt: str,
        *,
        schema=None,
        system=None,
        deps=None,
        registry=None,
        allow_tools: bool = True,
        session_id: str | None = None,
    ) -> AgentResponse:
        return AgentResponse(message="ok")


async def _run_session_request(loop, request: ExecutionRequest, *, seed_messages=None):
    """Run a direct session/chat turn through the session execution entrypoint."""
    conversation_id = request.session_id
    return await loop._run_with_request_context(
        request,
        loop._execute_session_inner(
            request,
            conversation_id,
            seed_messages=seed_messages,
        ),
        publish_final=True,
    )


# ---------------------------------------------------------------------------
# Unit tests (no LLM required)
# ---------------------------------------------------------------------------


class TestSessionIdContextvar:
    """Verify current_session_id is set during _process_event."""

    @pytest.mark.asyncio
    async def test_contextvar_propagation(self, tmp_path):
        from unittest.mock import AsyncMock
        from intent_claw.session.identity import (
            session_id_from_context as get_session_id,
        )

        captured: list[str] = []

        # Build a minimal AgentLoop with a mocked executor
        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop

        ws = tmp_path
        (ws / "memory").mkdir()
        config = AideConfig(claw={"workspace": str(ws)})

        executor = _NoopExecutor()
        loop = AgentLoop(config=config, executor=executor, workspace=ws)
        loop._publish_session_metadata = lambda session: None

        # Monkey-patch _run_turn to capture the contextvar value
        original_run_turn = loop._run_turn

        async def _capture_run_turn(session, user_message):
            captured.append(get_session_id())
            return "mocked response"

        loop._run_turn = _capture_run_turn

        await _run_session_request(
            loop,
            ExecutionRequest(
                source="session",
                channel="test",
                session_id="123",
                content="hello",
                metadata={"sender_id": "user"},
            ),
        )
        assert captured == ["123"]


class TestLoadSeedMessagesFromJsonl:
    """Verify _load_seed_messages_from_jsonl returns raw MessageDicts."""

    def test_load_valid_jsonl(self, tmp_path):
        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop
        from unittest.mock import AsyncMock

        ws = tmp_path
        (ws / "memory").mkdir()
        config = AideConfig(claw={"workspace": str(ws)})
        executor = _NoopExecutor()
        loop = AgentLoop(config=config, executor=executor, workspace=ws)
        loop._publish_session_metadata = lambda session: None

        jsonl_path = tmp_path / "test_session.jsonl"
        lines = [
            {"_type": "metadata", "id": "test:1", "created_at": "2024-01-01"},
            {"role": "user", "content": "What is CVE-2024-3094?"},
            {
                "role": "assistant",
                "content": "CVE-2024-3094 is a backdoor in xz utils.",
            },
        ]
        jsonl_path.write_text("\n".join(json.dumps(l) for l in lines), encoding="utf-8")

        result = loop._load_seed_messages_from_jsonl(jsonl_path)
        assert result is not None
        assert len(result) == 2
        assert result[0] == {"role": "user", "content": "What is CVE-2024-3094?"}
        assert result[1] == {
            "role": "assistant",
            "content": "CVE-2024-3094 is a backdoor in xz utils.",
        }

    def test_load_empty_jsonl(self, tmp_path):
        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop
        from unittest.mock import AsyncMock

        ws = tmp_path
        (ws / "memory").mkdir()
        config = AideConfig(claw={"workspace": str(ws)})
        executor = _NoopExecutor()
        loop = AgentLoop(config=config, executor=executor, workspace=ws)
        loop._publish_session_metadata = lambda session: None

        jsonl_path = tmp_path / "empty.jsonl"
        jsonl_path.write_text("", encoding="utf-8")

        result = loop._load_seed_messages_from_jsonl(jsonl_path)
        assert result is None

    def test_load_nonexistent(self, tmp_path):
        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop
        from unittest.mock import AsyncMock

        ws = tmp_path
        (ws / "memory").mkdir()
        config = AideConfig(claw={"workspace": str(ws)})
        executor = _NoopExecutor()
        loop = AgentLoop(config=config, executor=executor, workspace=ws)
        loop._publish_session_metadata = lambda session: None

        result = loop._load_seed_messages_from_jsonl(tmp_path / "nope.jsonl")
        assert result is None

    @pytest.mark.asyncio
    async def test_handle_chat_seeds_messages_from_jsonl_metadata(self, tmp_path):
        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop

        ws = tmp_path
        (ws / "memory").mkdir()
        executor = _NoopExecutor()
        loop = AgentLoop(
            config=AideConfig(claw={"workspace": str(ws)}),
            executor=executor,
            workspace=ws,
        )
        loop._publish_session_metadata = lambda session: None

        jsonl_path = tmp_path / "prior.jsonl"
        jsonl_path.write_text(
            "\n".join(
                [
                    json.dumps({"role": "user", "content": "Remember Haskell"}),
                    json.dumps({"role": "assistant", "content": "Remembered"}),
                ]
            ),
            encoding="utf-8",
        )

        captured: list[dict[str, str]] = []

        async def _capture_turn(session, user_message):
            captured.extend(session.messages)
            return "Haskell"

        loop._run_turn = _capture_turn
        response = await loop.handle_chat(
            ExecutionRequest(
                source="cli",
                channel="cli",
                session_id="jsonl-resume",
                content="What did I ask you to remember?",
                metadata={"resume_from_jsonl": str(jsonl_path)},
            )
        )

        assert captured == [
            {"role": "user", "content": "Remember Haskell"},
            {"role": "assistant", "content": "Remembered"},
        ]
        assert response.message == "Haskell"


class TestLoadSessionEventsFromJSONL:
    """Verify read_event_records returns EventRecord objects from JSONL."""

    def test_read_event_records(self, tmp_path):
        from intent_claw.session.manager import SessionManager
        from intent_claw.workspace.layout import ensure_workspace_layout
        from intent_core.tracing.models import EventRecord

        ensure_workspace_layout(tmp_path)
        manager = SessionManager(tmp_path)

        # Append event records to JSONL via SessionManager
        manager.append_event(
            "avd:CVE-2024-3094",
            EventRecord(
                event_type="ModelRequestEvent",
                session_id="avd:CVE-2024-3094",
                timestamp="2024-01-01T00:00:00",
                data={
                    "turn_id": "t1",
                    "agent_name": "test",
                    "message_index": 0,
                    "parts": [{"part_kind": "user-prompt", "content": "hello"}],
                    "timestamp": "2024-01-01T00:00:00",
                },
            ),
        )
        manager.append_event(
            "avd:CVE-2024-3094",
            EventRecord(
                event_type="ModelResponseEvent",
                session_id="avd:CVE-2024-3094",
                timestamp="2024-01-01T00:00:01",
                data={
                    "turn_id": "t1",
                    "agent_name": "test",
                    "message_index": 1,
                    "parts": [{"part_kind": "text", "content": "world"}],
                    "timestamp": "2024-01-01T00:00:01",
                },
            ),
        )
        # Different session — should not appear
        manager.append_event(
            "other:session",
            EventRecord(
                event_type="ModelRequestEvent",
                session_id="other:session",
                timestamp="2024-01-01T00:00:02",
                data={
                    "turn_id": "t2",
                    "agent_name": "test",
                    "message_index": 0,
                    "parts": [{"part_kind": "user-prompt", "content": "noise"}],
                    "timestamp": "2024-01-01T00:00:02",
                },
            ),
        )

        records = manager.read_event_records("avd:CVE-2024-3094")
        assert len(records) == 2
        assert records[0].event_type == "ModelRequestEvent"
        assert records[1].event_type == "ModelResponseEvent"
        assert records[0].data["parts"][0]["content"] == "hello"


class TestSessionRecord:
    """Verify SessionRecord register/update/list operations."""

    def test_register_session(self, tmp_path):
        from intent_core.runtime.event import EventBus
        from intent_claw.store import init_workspace_db
        from intent_claw.session.index_sink import SessionIndexSink as WorkspaceRecorder
        from intent_claw.workspace.db import SessionRecord

        init_workspace_db(tmp_path)
        eb = EventBus()
        recorder = WorkspaceRecorder(workspace=tmp_path)

        recorder.register_session(
            "avd:CVE-2024-3094",
            channel="avd",
            source="connector",
        )

        from sqlmodel import Session as DBSession
        from intent_claw.store import get_workspace_engine

        engine = get_workspace_engine(tmp_path)
        with DBSession(engine) as s:
            row = s.get(SessionRecord, "avd:CVE-2024-3094")
            assert row is not None
            assert row.channel == "avd"
            assert row.session_id == "avd:CVE-2024-3094"
            assert row.source == "connector"
            assert row.status == "active"

    def test_register_session_idempotent(self, tmp_path):
        from intent_core.runtime.event import EventBus
        from intent_claw.store import init_workspace_db
        from intent_claw.session.index_sink import SessionIndexSink as WorkspaceRecorder
        from intent_claw.workspace.db import SessionRecord

        init_workspace_db(tmp_path)
        eb = EventBus()
        recorder = WorkspaceRecorder(workspace=tmp_path)

        recorder.register_session(
            "avd:CVE-2024-3094",
            channel="avd",
            source="connector",
        )
        # Second call should not overwrite
        recorder.register_session(
            "avd:CVE-2024-3094",
            channel="avd",
            source="chat",
        )

        from sqlmodel import Session as DBSession
        from intent_claw.store import get_workspace_engine

        engine = get_workspace_engine(tmp_path)
        with DBSession(engine) as s:
            row = s.get(SessionRecord, "avd:CVE-2024-3094")
            assert row is not None
            assert row.source == "connector"  # Not overwritten

    def test_on_record_updates_session_progress_and_final_result(self, tmp_path):
        from intent_core.models.event import (
            ClawOutboundEvent,
            ExecutionCompleteEvent,
            OutboundKind,
        )
        from intent_claw.models.runtime import RequestContext
        from intent_claw.store import get_workspace_engine, init_workspace_db
        from intent_claw.session.index_sink import SessionIndexSink
        from intent_claw.workspace.db import SessionRecord
        from intent_core.tracing.models import EventRecord

        init_workspace_db(tmp_path)
        sink = SessionIndexSink(workspace=tmp_path)
        sink.register_session(
            "demo:abcd1234",
            channel="task",
            source="task",
        )

        outbound = ClawOutboundEvent(
            channel="task",
            session_id="demo:abcd1234",
            content="final answer",
            kind=OutboundKind.FINAL,
        )
        outbound.bind_request_context(
            RequestContext(channel="task", session_id="demo:abcd1234")
        )
        er = EventRecord(
            event_type="ClawOutboundEvent", timestamp="2024-01-01T00:00:00"
        )
        sink.on_record("demo:abcd1234", er, event=outbound)

        complete = ExecutionCompleteEvent(
            step_count=4, success=True, error_message=None
        )
        complete.bind_request_context(
            RequestContext(channel="task", session_id="demo:abcd1234")
        )
        er2 = EventRecord(
            event_type="ExecutionCompleteEvent", timestamp="2024-01-01T00:00:01"
        )
        sink.on_record("demo:abcd1234", er2, event=complete)

        from sqlmodel import Session as DBSession

        engine = get_workspace_engine(tmp_path)
        with DBSession(engine) as s:
            row = s.get(SessionRecord, "demo:abcd1234")
            assert row is not None
            assert row.result == "final answer"
            assert row.status == "completed"
            assert row.updated_at


class TestTriggerRequestResumeFields:
    """Verify TriggerRequest accepts resume_session field."""

    def test_with_resume_session(self):
        from intent_claw.gateway.models import TriggerRequest

        req = TriggerRequest(
            prompt="continue analysis",
            resume_session="api:resume-1",
        )
        assert req.resume_session == "api:resume-1"

    def test_without_resume_session(self):
        from intent_claw.gateway.models import TriggerRequest

        req = TriggerRequest(prompt="hello")
        assert req.resume_session is None


class TestRecorderCapturesSessionId:
    """Verify WorkspaceRecorder._on_event writes session_id."""

    def test_session_id_written(self, tmp_path):
        from intent_core.runtime.event import EventBus
        from intent_core.tracing.record import Recorder
        from intent_claw.store import init_workspace_db
        from intent_claw.session.index_sink import SessionIndexSink
        from intent_claw.context import (
            ContextAwareEventBus,
            RequestContext,
            _current_request,
        )

        init_workspace_db(tmp_path)
        eb = EventBus()
        index_sink = SessionIndexSink(workspace=tmp_path)
        recorder = Recorder(session_id="", graph_name="workspace", sinks=[index_sink])
        recorder.attach(eb)
        context_bus = ContextAwareEventBus(eb)
        index_sink._context_bus = context_bus
        recorder.start()

        # Set request context so ContextAwareEventBus captures session_id
        ctx_token = _current_request.set(
            RequestContext(channel="test", session_id="chat42"),
        )

        # Publish a runtime event
        from intent_core.models.event import ModelRequestEvent, MessagePart

        event = ModelRequestEvent(
            turn_id="t1",
            agent_name="test",
            message_index=0,
            parts=[MessagePart(part_kind="user-prompt", content="hi")],
            timestamp="2024-01-01T00:00:00",
        )
        context_bus.publish(event)
        run_sync(eb.flush(), timeout=2.0)

        # Read back SessionRecord from DB
        from sqlmodel import Session as DBSession
        from intent_claw.store import get_workspace_engine
        from intent_claw.workspace.db import SessionRecord

        engine = get_workspace_engine(tmp_path)
        with DBSession(engine) as s:
            row = s.get(SessionRecord, "chat42")
        assert row is not None
        assert row.session_id == "chat42"

        _current_request.reset(ctx_token)
        recorder.stop()

    def test_pattern_recorder_filters_to_matching_request(self, tmp_path):
        from intent_core.runtime.aio import run_sync
        from intent_core.runtime.event import EventBus
        from intent_core.tracing.record import Recorder
        from intent_claw.context import (
            ContextAwareEventBus,
            RequestContext,
            _current_request,
        )
        from intent_core.models.event import ModelRequestEvent, MessagePart

        event_bus = EventBus()
        context_bus = ContextAwareEventBus(event_bus)
        context_file = tmp_path / "demo.jsonl"
        recorder = Recorder(
            graph_name="demo",
            context_file=context_file,
            metadata={"channel": "task", "session_id": "wanted"},
        )
        recorder.attach(event_bus)
        recorder.start()

        wanted_token = _current_request.set(
            RequestContext(channel="task", session_id="wanted")
        )
        context_bus.publish(
            ModelRequestEvent(
                turn_id="wanted-turn",
                agent_name="test",
                message_index=0,
                parts=[MessagePart(part_kind="user-prompt", content="wanted")],
                timestamp="2024-01-01T00:00:00",
            )
        )
        _current_request.reset(wanted_token)

        other_token = _current_request.set(
            RequestContext(channel="task", session_id="other")
        )
        context_bus.publish(
            ModelRequestEvent(
                turn_id="other-turn",
                agent_name="test",
                message_index=0,
                parts=[MessagePart(part_kind="user-prompt", content="other")],
                timestamp="2024-01-01T00:00:01",
            )
        )
        _current_request.reset(other_token)

        run_sync(event_bus.flush(), timeout=2.0)
        recorder.stop()
        run_sync(event_bus.shutdown(), timeout=2.0)

        events = list(recorder.load_events())
        assert [event.data["turn_id"] for event in events] == ["wanted-turn"]


class TestLoadSeedMessagesFromDB:
    """Verify _load_seed_messages_from_db returns raw MessageDicts."""

    def test_returns_raw_messages(self, tmp_path):
        from unittest.mock import AsyncMock
        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop
        from intent_claw.workspace.layout import ensure_workspace_layout
        from intent_core.tracing.models import EventRecord

        ws = tmp_path
        (ws / "memory").mkdir()
        ensure_workspace_layout(ws)

        config = AideConfig(claw={"workspace": str(ws)})
        executor = _NoopExecutor()
        loop = AgentLoop(config=config, executor=executor, workspace=ws)
        loop._publish_session_metadata = lambda session: None

        # Insert event records into JSONL via SessionManager
        loop.sessions.append_event(
            "s1",
            EventRecord(
                event_type="ModelRequestEvent",
                session_id="s1",
                timestamp="2024-01-01T00:00:00",
                data={
                    "turn_id": "t1",
                    "agent_name": "test",
                    "message_index": 0,
                    "parts": [{"part_kind": "user-prompt", "content": "analyze CVE"}],
                    "timestamp": "2024-01-01T00:00:00",
                },
            ),
        )
        loop.sessions.append_event(
            "s1",
            EventRecord(
                event_type="ModelResponseEvent",
                session_id="s1",
                timestamp="2024-01-01T00:00:01",
                data={
                    "turn_id": "t1",
                    "agent_name": "test",
                    "message_index": 1,
                    "parts": [{"part_kind": "text", "content": "analysis result"}],
                    "timestamp": "2024-01-01T00:00:01",
                },
            ),
        )

        result = loop._load_seed_messages_from_db(session_id="s1")
        assert result is not None
        assert len(result) == 2
        assert result[0] == {"role": "user", "content": "analyze CVE"}
        assert result[1] == {"role": "assistant", "content": "analysis result"}


class TestSeedMessagesPersistence:
    """Verify seed messages are persisted into the target session."""

    @pytest.mark.asyncio
    async def test_seed_messages_written_to_session(self, tmp_path):
        from unittest.mock import AsyncMock
        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop

        ws = tmp_path
        (ws / "memory").mkdir()
        config = AideConfig(claw={"workspace": str(ws)})

        executor = _NoopExecutor()
        loop = AgentLoop(config=config, executor=executor, workspace=ws)
        loop._publish_session_metadata = lambda session: None

        # Monkey-patch _run_turn to return a fixed response
        async def _mock_run_turn(session, user_message):
            return "mocked response"

        loop._run_turn = _mock_run_turn

        # Create a source session with history
        source_session = loop.sessions.get_or_create("test:source")
        source_session.messages = [
            {"role": "user", "content": "prior question"},
            {"role": "assistant", "content": "prior answer"},
        ]
        loop.sessions.save(source_session)

        # Resume from source into a new session
        await _run_session_request(
            loop,
            ExecutionRequest(
                source="api",
                channel="test",
                session_id="target",
                content="follow-up question",
                resume_from_session="test:source",
                metadata={"sender_id": "user"},
            ),
            seed_messages=list(source_session.messages),
        )

        # Verify target session contains seed + new messages
        target = loop.sessions.load("target")
        assert target is not None
        assert len(target.messages) == 4
        assert target.messages[0] == {"role": "user", "content": "prior question"}
        assert target.messages[1] == {"role": "assistant", "content": "prior answer"}
        assert target.messages[2] == {"role": "user", "content": "follow-up question"}
        assert target.messages[3] == {"role": "assistant", "content": "mocked response"}

    @pytest.mark.asyncio
    async def test_second_turn_retains_context(self, tmp_path):
        """After resume, the second turn (without resume metadata) still has full history."""
        from unittest.mock import AsyncMock
        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop

        ws = tmp_path
        (ws / "memory").mkdir()
        config = AideConfig(claw={"workspace": str(ws)})

        executor = _NoopExecutor()
        loop = AgentLoop(config=config, executor=executor, workspace=ws)
        loop._publish_session_metadata = lambda session: None

        captured_sessions: list = []

        async def _capture_run_turn(session, user_message):
            captured_sessions.append(len(session.messages))
            return "mocked response"

        loop._run_turn = _capture_run_turn

        # Create source session
        source_session = loop.sessions.get_or_create("test:src")
        source_session.messages = [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "a1"},
        ]
        loop.sessions.save(source_session)

        # First turn: resume
        await _run_session_request(
            loop,
            ExecutionRequest(
                source="api",
                channel="test",
                session_id="tgt",
                content="q2",
                resume_from_session="test:src",
                metadata={"sender_id": "user"},
            ),
            seed_messages=list(source_session.messages),
        )

        # Second turn: normal (no resume metadata)
        await _run_session_request(
            loop,
            ExecutionRequest(
                source="api",
                channel="test",
                session_id="tgt",
                content="q3",
                metadata={"sender_id": "user"},
            ),
        )

        # First turn saw 2 messages (2 seed; current user msg passed as prompt)
        # Second turn saw 4 messages (2 seed + 2 from turn 1; current user msg passed as prompt)
        assert captured_sessions == [2, 4]

    @pytest.mark.asyncio
    async def test_chat_resume_passes_session_history_to_executor(self, tmp_path):
        """Interactive chat turns must execute against the resumed session context."""
        from intent_core.config.manager import AideConfig
        from intent_core.executor.base import Executor
        from intent_core.models.agent import AgentResponse
        from intent_core.models.event import ModelRequestEvent, ModelResponseEvent
        from intent_core.tracing.history import request_prompt_text, response_text
        from intent_claw.agent.loop import AgentLoop

        captured: dict[str, object] = {}

        class _CapturingExecutor(Executor):
            def clone(self):
                return self

            async def run(
                self,
                prompt: str,
                *,
                schema=None,
                system=None,
                deps=None,
                registry=None,
                allow_tools: bool = True,
                session_id: str | None = None,
            ) -> AgentResponse:
                captured["prompt"] = prompt
                captured["system"] = system
                captured["deps"] = deps
                captured["registry"] = registry
                captured["session_id"] = session_id
                return AgentResponse(message="the marker is violet")

        ws = tmp_path
        (ws / "memory").mkdir()
        config = AideConfig(claw={"workspace": str(ws)})
        loop = AgentLoop(config=config, executor=_CapturingExecutor(), workspace=ws)
        loop._publish_session_metadata = lambda session: None

        session = loop.sessions.get_or_create("task-session")
        session.messages = [
            {"role": "user", "content": "Remember marker violet."},
            {"role": "assistant", "content": "I will remember marker violet."},
        ]
        loop.sessions.save(session)

        result = await loop.handle_chat(
            ExecutionRequest(
                source="api",
                interaction_mode="chat",
                channel="test",
                session_id="incoming-thread",
                content="What marker did I ask you to remember?",
                resume_from_session="task-session",
                metadata={"sender_id": "user"},
            )
        )

        deps = captured["deps"]
        history = deps.history
        assert captured["prompt"] == "What marker did I ask you to remember?"
        assert captured["session_id"] == "task-session"
        assert result.message == "the marker is violet"
        assert loop.sessions.load("incoming-thread") is None
        assert len(history) == 2
        assert isinstance(history[0], ModelRequestEvent)
        assert isinstance(history[1], ModelResponseEvent)
        assert request_prompt_text(history[0]) == "Remember marker violet."
        assert response_text(history[1]) == "I will remember marker violet."

    @pytest.mark.asyncio
    async def test_seed_skipped_when_session_not_empty(self, tmp_path):
        """Seed messages are not applied if the target session already has messages."""
        from unittest.mock import AsyncMock
        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop

        ws = tmp_path
        (ws / "memory").mkdir()
        config = AideConfig(claw={"workspace": str(ws)})

        executor = _NoopExecutor()
        loop = AgentLoop(config=config, executor=executor, workspace=ws)
        loop._publish_session_metadata = lambda session: None

        async def _mock_run_turn(session, user_message):
            return "mocked"

        loop._run_turn = _mock_run_turn

        # Create source and pre-existing target
        source = loop.sessions.get_or_create("test:src2")
        source.messages = [
            {"role": "user", "content": "old"},
            {"role": "assistant", "content": "old reply"},
        ]
        loop.sessions.save(source)

        target = loop.sessions.get_or_create("tgt2")
        target.messages = [
            {"role": "user", "content": "existing"},
            {"role": "assistant", "content": "existing reply"},
        ]
        loop.sessions.save(target)

        await _run_session_request(
            loop,
            ExecutionRequest(
                source="api",
                channel="test",
                session_id="tgt2",
                content="new msg",
                resume_from_session="test:src2",
                metadata={"sender_id": "user"},
            ),
            seed_messages=list(source.messages),
        )

        result = loop.sessions.load("tgt2")
        assert len(result.messages) == 4  # 2 existing + 1 new user + 1 new assistant
        assert result.messages[0] == {"role": "user", "content": "existing"}


def _make_loop(tmp_path):
    from intent_core.config.manager import AideConfig, ConfigManager
    from intent_core.executor.pydantic import PydanticExecutor
    from intent_claw.agent.loop import AgentLoop

    ws = tmp_path
    (ws / "memory").mkdir(exist_ok=True)
    (ws / ".aide" / "sessions").mkdir(parents=True, exist_ok=True)

    cm = ConfigManager()
    executor = PydanticExecutor(model=cm.model)
    config = AideConfig(claw={"workspace": str(ws)})
    loop = AgentLoop(config=config, executor=executor, workspace=ws)
    return loop, executor
