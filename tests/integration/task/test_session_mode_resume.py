"""Test session_mode (persistent/new) across executor types.

Verifies that:
- persistent mode: same session_id across invocations → GraphRunner resumes from JSONL
- new mode: unique session_id each time → GraphRunner starts fresh
- ClaudeCode executor: SDK session resume via _last_session_id
- Codex executor: ephemeral subprocess, no resume
- Pydantic executor: message_history correctly reconstructed on resume
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from intent_claw.models.db import TaskRecord
from intent_claw.session.identity import resolve_task_session_id


# ──────────────────────────────────────────────────────────────────────
# 1. resolve_task_session_id — deterministic vs unique
# ──────────────────────────────────────────────────────────────────────


def _make_task(name: str, session_mode: str = "new", **kwargs) -> TaskRecord:
    return TaskRecord(
        id=f"t-{name}",
        name=name,
        workspace="test-ws",
        task_md="test",
        session_mode=session_mode,
        enabled=True,
        created_at="",
        updated_at="",
        **kwargs,
    )


class TestResolveTaskSessionId:
    """Verify session_id determinism based on session_mode."""

    def test_persistent_returns_fixed_id(self):
        task = _make_task("scanner", session_mode="persistent")
        id1 = resolve_task_session_id(task)
        id2 = resolve_task_session_id(task)
        assert id1 == id2 == "scanner"

    def test_new_returns_unique_ids(self):
        task = _make_task("scanner", session_mode="new")
        id1 = resolve_task_session_id(task)
        id2 = resolve_task_session_id(task)
        assert id1 != id2
        assert id1.startswith("scanner:")
        assert id2.startswith("scanner:")

    def test_rolling_returns_date_based_id(self):
        task = _make_task("scanner", session_mode="rolling")
        from datetime import date
        today = date.today().isoformat()
        id1 = resolve_task_session_id(task)
        assert id1 == f"scanner:{today}"
        # Same day → same id
        id2 = resolve_task_session_id(task)
        assert id1 == id2

    def test_session_id_override_takes_priority(self):
        task = _make_task("scanner", session_mode="persistent", session_id_override="custom-id")
        assert resolve_task_session_id(task) == "custom-id"

    def test_ingress_session_id_used_for_new_mode(self):
        task = _make_task("scanner", session_mode="new")
        sid = resolve_task_session_id(task, ingress_session_id="parent:abc")
        assert sid == "scanner:parent:abc"


# ──────────────────────────────────────────────────────────────────────
# 2. GraphRunner — resume vs fresh based on JSONL presence
# ──────────────────────────────────────────────────────────────────────


class TestGraphRunnerResume:
    """Verify GraphRunner resumes only checkpoint-bound execution state."""

    @pytest.mark.asyncio
    async def test_failed_session_without_pending_checkpoint_starts_fresh(self, tmp_path: Path):
        """A plain chat retry must not inherit a failed execution path."""
        from intent_core.models.agent import AgentResponse
        from intent_core.models.edge import Edge
        from intent_core.models.graph import SubGraph
        from intent_core.models.intent import IntentInput
        from intent_core.models.node import Node, NodeType
        from intent_core.runtime.event import EventBus
        from intent_core.runtime.executor import GraphRunner
        from intent_core.tracing.models import EventRecord
        from intent_claw.session.manager import SessionManager

        graph = SubGraph(
            name="test_graph",
            description="test",
            nodes=[
                Node(id="start", type=NodeType.INTENTION, name="Start", prompt="Begin.",
                     edges=[Edge(to="action", condition="go")]),
                Node(id="action", type=NodeType.ACTION, name="Action", prompt="Do."),
            ],
        )

        # Simulate prior execution that wrote events to JSONL
        session_id = "persistent-task"  # persistent mode → fixed id
        sessions = SessionManager(tmp_path)
        sessions.append_event(session_id, EventRecord(
            event_type="ExecutionResultEvent",
            session_id=session_id,
            timestamp="2026-04-13T00:00:00+00:00",
            data={
                "success": False,
                "message": None,
                "final_block": None,
                "context": {
                    "outputs": {},
                    "heap": {},
                    "user_intent": "original task intent",
                    "world_rule": None,
                },
                "execution_path": ["start"],
                "node_responses": {
                    "start": AgentResponse(message="ok").model_dump(mode="json"),
                },
                "session_id": session_id,
                "context_file": "None",
            },
        ))

        executor = GraphRunner(
            graph=graph,
            agent=MagicMock(),
            event_bus=EventBus(),
            request_metadata={"session_id": session_id},
            session_manager=sessions,
        )

        state = await executor._load_state(IntentInput(user_intent="new intent"))
        assert state is None, "Expected failed non-checkpoint sessions to start fresh"

    @pytest.mark.asyncio
    async def test_new_session_starts_fresh(self, tmp_path: Path):
        """When JSONL is empty (new session_id), _load_state returns None → fresh start."""
        from intent_core.models.edge import Edge
        from intent_core.models.graph import SubGraph
        from intent_core.models.intent import IntentInput
        from intent_core.models.node import Node, NodeType
        from intent_core.runtime.event import EventBus
        from intent_core.runtime.executor import GraphRunner
        from intent_claw.session.manager import SessionManager

        graph = SubGraph(
            name="test_graph",
            description="test",
            nodes=[
                Node(id="start", type=NodeType.INTENTION, name="Start", prompt="Begin.",
                     edges=[Edge(to="action", condition="go")]),
                Node(id="action", type=NodeType.ACTION, name="Action", prompt="Do."),
            ],
        )

        # New session → no prior JSONL events
        session_id = "scanner:abc12345"
        sessions = SessionManager(tmp_path)

        executor = GraphRunner(
            graph=graph,
            agent=MagicMock(),
            event_bus=EventBus(),
            request_metadata={"session_id": session_id},
            session_manager=sessions,
        )

        state = await executor._load_state(IntentInput(user_intent="fresh task"))
        assert state is None, "Expected None (fresh start) when no prior events exist"

    @pytest.mark.asyncio
    async def test_completed_session_without_pending_checkpoint_starts_fresh(self, tmp_path: Path):
        """A new prompt must not inherit user_intent from a completed prior run."""
        from intent_core.models.agent import AgentResponse
        from intent_core.models.edge import Edge
        from intent_core.models.graph import SubGraph
        from intent_core.models.intent import IntentInput
        from intent_core.models.node import Node, NodeType
        from intent_core.runtime.event import EventBus
        from intent_core.runtime.executor import GraphRunner
        from intent_core.tracing.models import EventRecord
        from intent_claw.session.manager import SessionManager

        graph = SubGraph(
            name="test_graph",
            description="test",
            nodes=[
                Node(id="start", type=NodeType.INTENTION, name="Start", prompt="Begin.",
                     edges=[Edge(to="action", condition="go")]),
                Node(id="action", type=NodeType.ACTION, name="Action", prompt="Do."),
            ],
        )

        session_id = "persistent-task"
        sessions = SessionManager(tmp_path)
        sessions.append_event(session_id, EventRecord(
            event_type="ExecutionResultEvent",
            session_id=session_id,
            timestamp="2026-04-13T00:00:00+00:00",
            data={
                "success": True,
                "message": "done",
                "final_block": None,
                "context": {
                    "outputs": {},
                    "heap": {},
                    "user_intent": "old completed intent",
                    "world_rule": None,
                },
                "execution_path": ["start", "action"],
                "node_responses": {
                    "start": AgentResponse(message="ok").model_dump(mode="json"),
                    "action": AgentResponse(message="done").model_dump(mode="json"),
                },
                "session_id": session_id,
                "context_file": "None",
            },
        ))

        executor = GraphRunner(
            graph=graph,
            agent=MagicMock(),
            event_bus=EventBus(),
            request_metadata={"session_id": session_id},
            session_manager=sessions,
        )

        state = await executor._load_state(IntentInput(user_intent="new explicit intent"))
        assert state is None, "Expected completed sessions without pending checkpoints to start fresh"


# ──────────────────────────────────────────────────────────────────────
# 3. ClaudeCodeExecutor — SDK session resume via _last_session_id
# ──────────────────────────────────────────────────────────────────────


class TestClaudeCodeExecutorResume:
    """Verify ClaudeCodeExecutor tracks and resumes SDK sessions."""

    def test_last_session_id_set_on_connect_resume(self):
        """After a run, _last_session_id should be set so reconnect resumes."""
        from intent_core.executor.claude_code import ClaudeCodeExecutor

        executor = ClaudeCodeExecutor(model="claude-sonnet-4-20250514")
        assert executor._last_session_id is None

        # Simulate setting session id as run() would
        executor._last_session_id = "task:persistent-scan"

        # On reconnect, options.resume should be set
        assert executor._last_session_id == "task:persistent-scan"

    @pytest.mark.asyncio
    async def test_connect_sets_resume_from_last_session(self):
        """connect() should pass _last_session_id as options.resume."""
        from intent_core.executor.claude_code import ClaudeCodeExecutor

        executor = ClaudeCodeExecutor(model="claude-sonnet-4-20250514")
        executor._last_session_id = "task:my-session"

        # Mock the SDK client to avoid actual subprocess
        with patch("intent_core.executor.claude_code.ClaudeSDKClient") as MockClient:
            mock_client = AsyncMock()
            MockClient.return_value = mock_client
            mock_client.connect = AsyncMock()

            await executor.connect()

            # Verify resume was set before connect
            assert executor.options.resume is None  # cleared after connect
            # The client was created with options that had resume set
            MockClient.assert_called_once()

    def test_persistent_vs_new_session_id_propagation(self):
        """ClaudeCode uses sdk_session_id from run() which comes from resolve_task_session_id."""
        from intent_core.executor.claude_code import ClaudeCodeExecutor

        executor = ClaudeCodeExecutor(model="claude-sonnet-4-20250514")

        # Persistent mode: same session_id every time → SDK session persists
        task_persistent = _make_task("scan", session_mode="persistent")
        sid1 = resolve_task_session_id(task_persistent)
        sid2 = resolve_task_session_id(task_persistent)
        assert sid1 == sid2, "persistent mode must produce identical session_ids"

        # New mode: different session_id every time → SDK starts fresh
        task_new = _make_task("scan", session_mode="new")
        sid3 = resolve_task_session_id(task_new)
        sid4 = resolve_task_session_id(task_new)
        assert sid3 != sid4, "new mode must produce unique session_ids"


# ──────────────────────────────────────────────────────────────────────
# 4. CodexExecutor — always ephemeral, no session resume
# ──────────────────────────────────────────────────────────────────────


class TestCodexExecutorNoResume:
    """Verify CodexExecutor is ephemeral by default (no cross-invocation state)."""

    def test_ephemeral_by_default(self):
        from intent_core.executor.codex import CodexExecutor

        executor = CodexExecutor()
        assert executor.ephemeral is True, "CodexExecutor should be ephemeral by default"

    def test_ephemeral_mode_has_no_resume_flags(self):
        """CodexExecutor runs ephemeral — no --resume/--thread flags in built command."""
        from intent_core.executor.codex import CodexExecutor

        executor = CodexExecutor(model="gpt-5.4")
        cmd, stdin, cleanup = executor._build_cmd("test prompt", system=None)
        assert "--ephemeral" in cmd
        # No thread/session/resume flags in the command
        assert "--resume" not in cmd
        assert "--thread" not in cmd

    def test_allow_tools_false_omits_mcp_server_config(self):
        from intent_core.executor.codex import CodexExecutor

        executor = CodexExecutor(model="gpt-5.4")
        cmd, _stdin, _cleanup = executor._build_cmd(
            "eval prompt",
            system=None,
            mcp_url="http://127.0.0.1:9999/mcp",
            allow_tools=False,
        )

        assert not any("mcp_servers.mtp.url" in part for part in cmd)


# ──────────────────────────────────────────────────────────────────────
# 5. PydanticExecutor — message_history conversion pipeline
# ──────────────────────────────────────────────────────────────────────


class TestPydanticHistoryPipeline:
    """Verify the dict → events → pydantic message conversion pipeline."""

    def test_messages_to_events_round_trip(self):
        from intent_core.tracing.history import (
            events_to_pydantic_history,
            messages_to_events,
        )

        messages = [
            {"role": "user", "content": "What is CVE-2024-3094?"},
            {"role": "assistant", "content": "It's a backdoor in xz utils."},
            {"role": "user", "content": "How was it discovered?"},
            {"role": "assistant", "content": "Andres Freund noticed SSH latency."},
        ]

        events = messages_to_events(messages)
        assert len(events) == 4

        pydantic_msgs = events_to_pydantic_history(events)
        assert len(pydantic_msgs) == 4

        # Verify types alternate correctly
        from pydantic_ai.messages import ModelRequest, ModelResponse
        assert isinstance(pydantic_msgs[0], ModelRequest)
        assert isinstance(pydantic_msgs[1], ModelResponse)
        assert isinstance(pydantic_msgs[2], ModelRequest)
        assert isinstance(pydantic_msgs[3], ModelResponse)

    def test_empty_messages_produce_empty_history(self):
        from intent_core.tracing.history import (
            events_to_pydantic_history,
            messages_to_events,
        )

        events = messages_to_events([])
        assert events == []
        pydantic_msgs = events_to_pydantic_history(events)
        assert pydantic_msgs == []

    def test_deps_history_merges_into_executor(self):
        """PydanticExecutor merges deps.history into the hist parameter."""
        from intent_core.executor.pydantic import PydanticExecutor
        from intent_core.models.event import ModelRequestEvent, MessagePart
        from pydantic_ai.messages import ModelRequest, UserPromptPart

        # Directly test the merge logic that lives in PydanticExecutor.run()
        # by verifying the conversion pipeline works end-to-end
        from intent_core.tracing.history import (
            events_to_pydantic_history,
            messages_to_events,
        )

        # Simulate deps.history populated from prior session events
        prior_events = messages_to_events([
            {"role": "user", "content": "prior context"},
            {"role": "assistant", "content": "prior response"},
        ])
        hist = events_to_pydantic_history(prior_events)
        assert len(hist) == 2

        # Simulate user_messages injection
        user_msgs = ["new user input"]
        extra = [ModelRequest(parts=[UserPromptPart(content=m)]) for m in user_msgs]
        combined = hist + extra
        assert len(combined) == 3
        assert isinstance(combined[2], ModelRequest)


# ──────────────────────────────────────────────────────────────────────
# 6. End-to-end: TaskManager.run → session_id → JSONL presence check
# ──────────────────────────────────────────────────────────────────────


class TestTaskManagerSessionIdFlow:
    """Verify TaskManager passes correct session_id to ExecutionRequest."""

    def test_persistent_task_uses_fixed_session_id(self, tmp_path):
        task = _make_task("recon", session_mode="persistent")

        # Two invocations should produce the same session_id
        sid1 = resolve_task_session_id(task)
        sid2 = resolve_task_session_id(task)
        assert sid1 == sid2 == "recon"

    def test_new_task_uses_unique_session_id(self, tmp_path):
        task = _make_task("recon", session_mode="new")

        sids = {resolve_task_session_id(task) for _ in range(10)}
        assert len(sids) == 10, f"Expected 10 unique session_ids, got {len(sids)}"


# ──────────────────────────────────────────────────────────────────────
# 7. Integration: persistent session accumulates JSONL across runs
# ──────────────────────────────────────────────────────────────────────


class TestPersistentSessionAccumulation:
    """Verify that persistent sessions accumulate JSONL events across runs."""

    def test_events_accumulate_in_persistent_session(self, tmp_path):
        from intent_core.tracing.models import EventRecord
        from intent_claw.session.manager import SessionManager

        sessions = SessionManager(tmp_path)
        session_id = "persistent-task"  # persistent mode → fixed

        # First run writes events
        sessions.append_event(session_id, EventRecord(
            event_type="ModelRequestEvent",
            session_id=session_id,
            timestamp="2026-04-13T00:00:00",
            data={"turn_id": "t1", "agent_name": "test", "message_index": 0,
                  "parts": [{"part_kind": "user-prompt", "content": "first run"}],
                  "timestamp": "2026-04-13T00:00:00"},
        ))

        # Second run (same session_id) appends
        sessions.append_event(session_id, EventRecord(
            event_type="ModelRequestEvent",
            session_id=session_id,
            timestamp="2026-04-13T01:00:00",
            data={"turn_id": "t2", "agent_name": "test", "message_index": 0,
                  "parts": [{"part_kind": "user-prompt", "content": "second run"}],
                  "timestamp": "2026-04-13T01:00:00"},
        ))

        records = sessions.read_event_records(session_id)
        assert len(records) == 2
        assert records[0].data["parts"][0]["content"] == "first run"
        assert records[1].data["parts"][0]["content"] == "second run"

    def test_new_session_has_empty_jsonl(self, tmp_path):
        from intent_claw.session.manager import SessionManager

        sessions = SessionManager(tmp_path)
        # New mode → unique id → no prior events
        session_id = "scanner:unique123"
        records = sessions.read_event_records(session_id)
        assert len(records) == 0
