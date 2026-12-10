"""Tests for TaskStore SQLite persistence."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text

from intent_claw.models.task import TaskRecord, TaskUpdate
from intent_claw.task.store import TaskStore
from intent_claw.store import get_global_engine, init_global_db, reset_engines, set_global_root


def _setup_db(tmp_path: Path) -> TaskStore:
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()
    return TaskStore()


def _make_record(**overrides) -> TaskRecord:
    defaults = dict(
        id="t1",
        name="test-task",
        workspace="ws1",
        description="A test task",
        task_md="你是一个安全分析师",
        session_mode="new",
        enabled=True,
        created_at="2025-01-01T00:00:00Z",
        updated_at="2025-01-01T00:00:00Z",
    )
    defaults.update(overrides)
    return TaskRecord(**defaults)


class TestTaskStore:
    def test_save_and_get(self, tmp_path: Path) -> None:
        store = _setup_db(tmp_path)
        record = _make_record()
        store.save(record)

        loaded = store.get("t1")
        assert loaded is not None
        assert loaded.id == "t1"
        assert loaded.name == "test-task"
        assert loaded.workspace == "ws1"
        assert loaded.task_md == "你是一个安全分析师"

    def test_get_by_name(self, tmp_path: Path) -> None:
        store = _setup_db(tmp_path)
        store.save(_make_record(id="t1", name="alpha", workspace="ws1"))
        store.save(_make_record(id="t2", name="alpha", workspace="ws2"))

        result = store.get_by_name("ws1", "alpha")
        assert result is not None
        assert result.id == "t1"

        assert store.get_by_name("ws1", "nonexistent") is None

    def test_list_by_workspace(self, tmp_path: Path) -> None:
        store = _setup_db(tmp_path)
        store.save(_make_record(id="t1", workspace="ws1"))
        store.save(_make_record(id="t2", workspace="ws1", name="task2"))
        store.save(_make_record(id="t3", workspace="ws2", name="task3"))

        ws1_tasks = store.list_by_workspace("ws1")
        assert len(ws1_tasks) == 2

    def test_update(self, tmp_path: Path) -> None:
        store = _setup_db(tmp_path)
        store.save(_make_record())

        updated = store.update("t1", TaskUpdate(description="Updated"))
        assert updated is not None
        assert updated.description == "Updated"

    def test_update_nonexistent(self, tmp_path: Path) -> None:
        store = _setup_db(tmp_path)
        assert store.update("nonexistent", TaskUpdate(description="x")) is None

    def test_delete(self, tmp_path: Path) -> None:
        store = _setup_db(tmp_path)
        store.save(_make_record())
        assert store.delete("t1") is True
        assert store.get("t1") is None
        assert store.delete("t1") is False

    def test_enable_disable(self, tmp_path: Path) -> None:
        store = _setup_db(tmp_path)
        store.save(_make_record(enabled=True))

        assert store.disable("t1") is True
        assert store.get("t1").enabled is False

        assert store.enable("t1") is True
        assert store.get("t1").enabled is True

    def test_update_last_run(self, tmp_path: Path) -> None:
        store = _setup_db(tmp_path)
        store.save(_make_record(run_count=0, error_count=0))

        store.update_last_run("t1", success=True)
        loaded = store.get("t1")
        assert loaded.run_count == 1
        assert loaded.error_count == 0

        store.update_last_run("t1", success=False, error="timeout")
        loaded = store.get("t1")
        assert loaded.run_count == 2
        assert loaded.error_count == 1
        assert loaded.last_error == "timeout"

        store.update_last_run("t1", success=True)
        loaded = store.get("t1")
        assert loaded.run_count == 3
        assert loaded.error_count == 1
        assert loaded.last_error is None

    @pytest.mark.parametrize("prompt_column", ["task_md", "prompt_template"])
    def test_init_global_db_migrates_historical_tasks_without_missing_prompt_column(
        self,
        tmp_path: Path,
        prompt_column: str,
    ) -> None:
        reset_engines()
        set_global_root(tmp_path)
        engine = get_global_engine()

        with engine.begin() as conn:
            conn.execute(text(f"""
                CREATE TABLE tasks (
                    id VARCHAR NOT NULL PRIMARY KEY,
                    name VARCHAR NOT NULL,
                    workspace VARCHAR NOT NULL,
                    {prompt_column} VARCHAR,
                    pattern_depth INTEGER,
                    enabled BOOLEAN,
                    run_count INTEGER,
                    created_at VARCHAR,
                    updated_at VARCHAR
                )
            """))
            conn.execute(
                text(f"""
                    INSERT INTO tasks (
                        id,
                        name,
                        workspace,
                        {prompt_column},
                        pattern_depth,
                        enabled,
                        run_count,
                        created_at,
                        updated_at
                    )
                    VALUES (
                        :id,
                        :name,
                        :workspace,
                        :prompt,
                        :pattern_depth,
                        :enabled,
                        :run_count,
                        :created_at,
                        :updated_at
                    )
                """),
                {
                    "id": "historical-task",
                    "name": "historical",
                    "workspace": "ws1",
                    "prompt": "historical prompt",
                    "pattern_depth": 7,
                    "enabled": 1,
                    "run_count": 3,
                    "created_at": "2025-01-01T00:00:00Z",
                    "updated_at": "2025-01-02T00:00:00Z",
                },
            )

        init_global_db()

        loaded = TaskStore().get("historical-task")
        assert loaded is not None
        assert loaded.task_md == "historical prompt"
        assert loaded.max_steps == 7
        assert loaded.context_mode == "continuous"
        assert loaded.node_context == {}
        assert loaded.run_count == 3
        assert loaded.enabled is True

    def test_init_global_db_drops_obsolete_evaluate_columns_and_keeps_canonical_defaults(
        self,
        tmp_path: Path,
    ) -> None:
        reset_engines()
        set_global_root(tmp_path)
        engine = get_global_engine()

        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE tasks (
                    id VARCHAR NOT NULL PRIMARY KEY,
                    name VARCHAR NOT NULL,
                    workspace VARCHAR NOT NULL,
                    description VARCHAR NOT NULL,
                    task_dir VARCHAR NOT NULL,
                    task_md VARCHAR NOT NULL,
                    session_mode VARCHAR NOT NULL,
                    executor VARCHAR NOT NULL,
                    pattern VARCHAR NOT NULL,
                    max_steps INTEGER NOT NULL,
                    context_mode VARCHAR NOT NULL,
                    node_context JSON NOT NULL,
                    publish_outbound BOOLEAN NOT NULL,
                    cron_expr VARCHAR NOT NULL,
                    enabled BOOLEAN NOT NULL,
                    last_run_at VARCHAR,
                    run_count INTEGER NOT NULL,
                    error_count INTEGER NOT NULL,
                    last_error VARCHAR,
                    created_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL,
                    autoapprove BOOLEAN NOT NULL DEFAULT 0,
                    acceptance_prompts JSON NOT NULL DEFAULT '{}'
                )
            """))
            conn.execute(text("""
                INSERT INTO tasks (
                    id,
                    name,
                    workspace,
                    description,
                    task_dir,
                    task_md,
                    session_mode,
                    executor,
                    pattern,
                    max_steps,
                    context_mode,
                    node_context,
                    publish_outbound,
                    cron_expr,
                    enabled,
                    last_run_at,
                    run_count,
                    error_count,
                    last_error,
                    created_at,
                    updated_at,
                    autoapprove,
                    acceptance_prompts
                )
                VALUES (
                    't1',
                    'task',
                    'ws1',
                    '',
                    '',
                    'prompt',
                    'new',
                    '',
                    'ralphloop',
                    0,
                    'continuous',
                    '{}',
                    1,
                    '',
                    1,
                    NULL,
                    0,
                    0,
                    NULL,
                    '2025-01-01T00:00:00Z',
                    '2025-01-01T00:00:00Z',
                    1,
                    '{"plan":["Review the plan for completeness"],"review":["Require reviewer judgment"]}'
                )
            """))

        init_global_db()

        conn = sqlite3.connect(tmp_path / "intent.db")
        columns = [row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()]
        indexes = {
            row[1]: row[2]
            for row in conn.execute("PRAGMA index_list(tasks)").fetchall()
        }
        workspace_name_index = [
            row[2]
            for row in conn.execute("PRAGMA index_info(ix_tasks_workspace_name)").fetchall()
        ]
        conn.close()

        assert "default_evaluate_mode" in columns
        assert "default_evaluate_resources" in columns
        assert "node_evaluate_modes" in columns
        assert "node_evaluate_resources" in columns
        assert "acceptance_prompts" not in columns
        assert "autoapprove" not in columns
        assert "ix_tasks_workspace_name" in indexes
        assert workspace_name_index == ["workspace", "name"]

        loaded = TaskStore().list_by_workspace("ws1")
        assert len(loaded) == 1
        assert loaded[0].default_evaluate_mode == "hitl"
        assert loaded[0].default_evaluate_resources == []
        assert loaded[0].node_evaluate_modes == {}
        assert loaded[0].node_evaluate_resources == {}

    def test_init_global_db_drops_obsolete_acceptance_columns_without_defaults(
        self,
        tmp_path: Path,
    ) -> None:
        reset_engines()
        set_global_root(tmp_path)
        engine = get_global_engine()

        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE tasks (
                    id VARCHAR NOT NULL PRIMARY KEY,
                    name VARCHAR NOT NULL,
                    workspace VARCHAR NOT NULL,
                    description VARCHAR NOT NULL,
                    task_dir VARCHAR NOT NULL,
                    task_md VARCHAR NOT NULL,
                    session_mode VARCHAR NOT NULL,
                    executor VARCHAR NOT NULL,
                    pattern VARCHAR NOT NULL,
                    max_steps INTEGER NOT NULL,
                    context_mode VARCHAR NOT NULL,
                    node_context JSON NOT NULL,
                    default_evaluate_mode VARCHAR NOT NULL DEFAULT 'hitl',
                    default_evaluate_resources JSON NOT NULL DEFAULT '[]',
                    node_evaluate_modes JSON NOT NULL DEFAULT '{}',
                    node_evaluate_resources JSON NOT NULL DEFAULT '{}',
                    publish_outbound BOOLEAN NOT NULL,
                    cron_expr VARCHAR NOT NULL,
                    enabled BOOLEAN NOT NULL,
                    last_run_at VARCHAR,
                    run_count INTEGER NOT NULL,
                    error_count INTEGER NOT NULL,
                    last_error VARCHAR,
                    created_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL,
                    acceptance_prompts JSON NOT NULL,
                    autoapprove BOOLEAN NOT NULL DEFAULT 0
                )
            """))

        init_global_db()

        conn = sqlite3.connect(tmp_path / "intent.db")
        columns = [row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()]
        conn.close()

        assert "acceptance_prompts" not in columns
        assert "autoapprove" not in columns

        store = TaskStore()
        store.save(_make_record(id="t3", name="no-obsolete-columns"))

        loaded = store.get("t3")
        assert loaded is not None
        assert loaded.name == "no-obsolete-columns"

    def test_init_global_db_adds_session_id_override_and_allows_saving(
        self,
        tmp_path: Path,
    ) -> None:
        reset_engines()
        set_global_root(tmp_path)
        engine = get_global_engine()

        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE tasks (
                    id VARCHAR NOT NULL PRIMARY KEY,
                    name VARCHAR NOT NULL,
                    workspace VARCHAR NOT NULL,
                    description VARCHAR NOT NULL,
                    task_dir VARCHAR NOT NULL,
                    task_md VARCHAR NOT NULL,
                    session_mode VARCHAR NOT NULL,
                    executor VARCHAR NOT NULL,
                    pattern VARCHAR NOT NULL,
                    max_steps INTEGER NOT NULL,
                    context_mode VARCHAR NOT NULL,
                    node_context JSON NOT NULL,
                    publish_outbound BOOLEAN NOT NULL,
                    cron_expr VARCHAR NOT NULL,
                    enabled BOOLEAN NOT NULL,
                    last_run_at VARCHAR,
                    run_count INTEGER NOT NULL,
                    error_count INTEGER NOT NULL,
                    last_error VARCHAR,
                    created_at VARCHAR NOT NULL,
                    updated_at VARCHAR NOT NULL
                )
            """))

        init_global_db()

        conn = sqlite3.connect(tmp_path / "intent.db")
        columns = [row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()]
        conn.close()
        assert "session_id_override" in columns

        store = TaskStore()
        store.save(_make_record(id="t2", name="post-migration"))

        loaded = store.get("t2")
        assert loaded is not None
        assert loaded.session_id_override == ""

