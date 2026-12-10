"""E2E tests (no mocks) for memory dual-layer, session metadata,
and workspace CLI commands."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aide.cli.cmd.workspace import workspace_app
from intent_claw.memory.markdown import MarkdownMemory
from intent_claw.memory.loader import MemoryLoader
from intent_claw.models.session import Session
from intent_claw.session.manager import SessionManager
from intent_claw.workspace.layout import migrate_workspace_layout


runner = CliRunner()


def _init_git_repo(project: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(project), capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "user.email", "tests@example.com"],
        cwd=str(project),
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Aide Tests"],
        cwd=str(project),
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "commit", "--allow-empty", "-m", "initial"],
        cwd=str(project),
        capture_output=True,
        check=True,
    )


# ── 1. MarkdownMemory: read_long_term / write_long_term / append_history ──


class TestMarkdownMemoryLongTerm:
    @pytest.fixture
    def mem(self, tmp_path):
        return MarkdownMemory(tmp_path)

    def test_read_long_term_empty(self, mem):
        assert mem.read_long_term() == ""

    def test_write_then_read_long_term(self, mem):
        mem.write_long_term("# Facts\n- user prefers dark mode")
        result = mem.read_long_term()
        assert "dark mode" in result

    def test_write_long_term_overwrites(self, mem):
        mem.write_long_term("v1")
        mem.write_long_term("v2")
        assert mem.read_long_term() == "v2"

    def test_append_history(self, mem):
        mem.append_history("User asked about weather")
        mem.append_history("Discussed project plan")
        text = mem._history_path.read_text(encoding="utf-8")
        assert "User asked about weather" in text
        assert "Discussed project plan" in text
        # Verify timestamps present (format: [YYYY-MM-DD HH:MM])
        import re
        assert re.search(r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}\]", text)


# ── 2. SessionManager: JSONL metadata round-trip ─────────────────────


class TestSessionMetadata:
    @pytest.fixture
    def sm(self, tmp_path):
        return SessionManager(tmp_path)

    def test_metadata_event_round_trip_ignores_historical_last_consolidated(self, sm):
        from intent_core.tracing.models import EventRecord
        sm.append_event("test:1", EventRecord(
            event_type="SessionMetadataEvent",
            session_id="test:1",
            timestamp="2025-01-01T00:00:00",
            data={"session_id": "test:1", "created_at": "2025-01-01T00:00:00", "last_consolidated": 3},
        ))

        loaded = sm.load("test:1")
        assert loaded is not None
        assert loaded.created_at == "2025-01-01T00:00:00"
        assert not hasattr(loaded, "last_consolidated")

    def test_load_restores_messages_from_events(self, sm):
        from intent_core.tracing.models import EventRecord
        sm.append_event("s1", EventRecord(
            event_type="SessionMetadataEvent", session_id="s1",
            timestamp="2025-06-15T12:00:00",
            data={"session_id": "s1", "created_at": "2025-06-15T12:00:00", "last_consolidated": 5},
        ))
        sm.append_event("s1", EventRecord(
            event_type="ConversationTurnStartEvent", session_id="s1",
            timestamp="2025-06-15T12:00:01",
            data={"turn_id": "t1", "agent_name": "test", "user_prompt": "hello", "timestamp": "2025-06-15T12:00:01"},
        ))
        sm.append_event("s1", EventRecord(
            event_type="ConversationTurnCompleteEvent", session_id="s1",
            timestamp="2025-06-15T12:00:02",
            data={
                "turn_id": "t1", "agent_name": "test", "total_messages": 2,
                "messages": [
                    {"message_kind": "request", "parts": [{"content": "hello"}]},
                    {"message_kind": "response", "parts": [{"content": "hi"}]},
                ],
                "timestamp": "2025-06-15T12:00:02",
            },
        ))

        loaded = sm.load("s1")
        assert loaded is not None
        assert loaded.created_at == "2025-06-15T12:00:00"
        assert not hasattr(loaded, "last_consolidated")
        assert len(loaded.messages) == 2
        assert loaded.messages[0] == {"role": "user", "content": "hello"}
        assert loaded.messages[1] == {"role": "assistant", "content": "hi"}

    def test_all_jsonl_records_are_events(self, sm):
        from intent_core.tracing.models import EventRecord
        sm.append_event("s2", EventRecord(
            event_type="SessionMetadataEvent", session_id="s2",
            timestamp="t",
            data={"session_id": "s2", "created_at": "t"},
        ))
        path = sm._path("s2")
        with path.open() as f:
            for line in f:
                record = json.loads(line.strip())
                assert record["event_type"] == "SessionMetadataEvent"
                assert record["session_id"] == "s2"
                assert record["data"] == {"session_id": "s2", "created_at": "t"}

    def test_load_report_from_checkpoint_submitted_event(self, sm):
        path = sm._path("report_event")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "\n".join([
                json.dumps({
                    "_type": "event",
                    "event_type": "CheckpointSubmittedEvent",
                    "session_id": "report_event",
                    "timestamp": "2025-01-01T00:00:01",
                    "data": {
                        "control": {
                            "session_id": "report_event",
                            "execution_id": "exec",
                        },
                        "checkpoint": {
                            "kind": "report",
                            "title": "Frontier Live E2E Report",
                            "content": "frontier workspace ready",
                            "options": [],
                            "source_node_id": "",
                            "created_at_step": 0,
                        },
                    },
                }, ensure_ascii=False),
            ]),
            encoding="utf-8",
        )

        loaded = sm.load("report_event")
        assert loaded is not None
        assert len(loaded.checkpoints) == 1
        assert loaded.checkpoints[0].title == "Frontier Live E2E Report"
        assert loaded.checkpoints[0].content == "frontier workspace ready"
        assert loaded.checkpoints[0].kind == "report"


# ── 3. MemoryLoader: long-term memory injection ─────────────────────


class TestMemoryLoaderLongTerm:
    async def test_load_context_includes_long_term(self, tmp_path):
        mem = MarkdownMemory(tmp_path)
        mem.write_long_term("# Facts\n- user name is Alice\n- prefers Python")
        loader = MemoryLoader()

        ctx = await loader.load_context(mem, "hello")
        assert "Workspace Memory" in ctx
        assert "Alice" in ctx

    async def test_load_context_empty_when_no_memory(self, tmp_path):
        mem = MarkdownMemory(tmp_path)
        loader = MemoryLoader()
        ctx = await loader.load_context(mem, "hello")
        assert ctx == ""


class TestWorkspaceLayoutMigration:
    def test_rejects_historical_memory_layout(self, tmp_path):
        historical_root = tmp_path / ".aide"
        historical_root.mkdir()
        (historical_root / "MEMORY.md").write_text("# Facts\n\n- prefers tea\n", encoding="utf-8")
        (historical_root / "HISTORY.md").write_text("[2026-01-01 10:00] created\n", encoding="utf-8")
        (historical_root / "memory").mkdir()
        (historical_root / "memory" / "2026-01-01.md").write_text("- **daily**: note\n", encoding="utf-8")

        with pytest.raises(RuntimeError, match="Unsupported workspace layout is no longer supported"):
            migrate_workspace_layout(historical_root)

    def test_rejects_historical_pattern_traces_and_session_files(self, tmp_path):
        historical_root = tmp_path / ".aide"
        historical_root.mkdir()
        conversations_dir = historical_root / "sessions" / "conversations"
        traces_dir = historical_root / "sessions" / "traces"
        conversations_dir.mkdir(parents=True)
        traces_dir.mkdir(parents=True)
        (conversations_dir / "cli_demo.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({
                        "_type": "metadata",
                        "id": "cli:demo",
                        "created_at": "2026-03-31T12:00:00+00:00",
                        "task_id": "",
                        "trigger": "",
                        "report_title": "",
                        "report_content": "",
                        "report_type": "",
                    }, ensure_ascii=False),
                    json.dumps({"_type": "message", "role": "user", "content": "run"}, ensure_ascii=False),
                ]
            ),
            encoding="utf-8",
        )
        (traces_dir / "trace_ralphloop_202603311200-1.jsonl").write_text(
            json.dumps(
                {
                    "event_type": "ExecutionStartEvent",
                    "session_id": "cli:demo",
                    "timestamp": "2026-03-31T12:00:01+00:00",
                    "data": {"graph_name": "ralphloop", "total_steps": 2},
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

        with pytest.raises(RuntimeError, match="Unsupported workspace layout is no longer supported"):
            migrate_workspace_layout(historical_root)


# ── 4. Workspace CLI commands ────────────────────────────────────────


class TestWorkspaceCommand:
    """Tests for current workspace CLI commands (attach/list/status)."""

    @pytest.fixture(autouse=True)
    def patch_db(self, tmp_path, monkeypatch):
        """Initialize a fresh global DB for workspace tests."""
        from intent_claw.store import init_global_db, reset_engines, set_global_root

        # Ensure WorkspaceRecord is registered before init_global_db creates tables
        import intent_claw.workspace.store  # noqa: F401

        reset_engines()
        set_global_root(tmp_path)
        init_global_db()
        self.root = tmp_path

        # Prevent init_platform from overriding the test DB root
        import aide.cli.cmd._bootstrap as _bootstrap_mod

        def _fake_init_platform(model=None, *, executor=None, executor_name=None, need_executor=True):
            from intent_core.config.manager import ConfigManager
            from intent_core.runtime.event import EventBus
            from intent_claw.cron.scheduler import CronScheduler
            from intent_claw.workspace.manager import WorkspaceManager
            from unittest.mock import MagicMock

            cm = ConfigManager()
            config = cm.config
            # Do NOT reset engine_manager.root — keep test tmp_path
            event_bus = EventBus()
            cron = CronScheduler()
            workspace_manager = WorkspaceManager(
                config=config, executor=None,
                event_bus=event_bus, cron_scheduler=cron,
            )
            return _bootstrap_mod.PlatformContext(
                config=config, config_manager=cm,
                executor=None, event_bus=event_bus,
                cron_scheduler=cron, gateway=MagicMock(), workspace_manager=workspace_manager,
            )

        monkeypatch.setattr(_bootstrap_mod, "init_platform", _fake_init_platform)
        yield
        reset_engines()

    def test_attach_creates_workspace_dir(self):
        project = self.root / "test-project"
        project.mkdir()
        _init_git_repo(project)

        result = runner.invoke(
            workspace_app,
            ["attach", str(project), "--name", "test-ws"],
        )

        assert result.exit_code == 0, result.stdout
        ws_dir = project / ".aide"
        assert ws_dir.exists()
        for d in ("skills", "patterns", "connectors", "tools", "prompts", "tasks"):
            assert (ws_dir / d).is_dir()
        assert (ws_dir / "sessions").is_dir()
        assert not (ws_dir / "sessions" / "conversations").exists()
        assert not (ws_dir / "sessions" / "traces").exists()
        assert not (ws_dir / "memories").exists()
        assert (ws_dir / "memory.md").exists()
        assert (ws_dir / "history.md").exists()
        assert (ws_dir / "memory.md").read_text(encoding="utf-8") == "# Memory\n\n"
        assert (ws_dir / "history.md").read_text(encoding="utf-8") == "# History\n\n"

    def test_list_shows_workspaces(self, capsys):
        for name in ("alpha", "beta"):
            project = self.root / name
            project.mkdir()
            _init_git_repo(project)
            attach_result = runner.invoke(
                workspace_app,
                ["attach", str(project), "--name", name],
            )
            assert attach_result.exit_code == 0, attach_result.stdout

        result = runner.invoke(workspace_app, ["list"])

        assert result.exit_code == 0, result.stdout
        assert "alpha" in result.stdout
        assert "beta" in result.stdout

    def test_status_displays_info(self):
        project = self.root / "demo"
        project.mkdir()
        _init_git_repo(project)

        attach_result = runner.invoke(
            workspace_app,
            ["attach", str(project), "--name", "demo"],
        )
        assert attach_result.exit_code == 0, attach_result.stdout

        result = runner.invoke(workspace_app, ["status", "demo"])

        assert result.exit_code == 0, result.stdout
        assert "Workspace: demo" in result.stdout
        assert ".aide" in result.stdout

    def test_status_nonexistent(self):
        result = runner.invoke(workspace_app, ["status", "nope"])

        assert result.exit_code == 1
        assert "workspace not found" in result.stdout.lower()

