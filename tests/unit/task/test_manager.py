"""Tests for TaskManager — CRUD + execution."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from intent_claw.ingress.gateway import ExecutionGateway
from intent_claw.models.execution import ExecutionRequest, ExecutorSpec
from intent_claw.models.task import TaskCreate, TaskUpdate
from intent_claw.task.manager import TaskManager
from intent_claw.store import init_global_db, reset_engines, set_global_root


class _RecordingSessionScheduler:
    def __init__(self, result: str = "ok") -> None:
        self.result = result
        self.requests: list[ExecutionRequest] = []

    async def submit(
        self,
        request: ExecutionRequest,
        *,
        wait: bool = True,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
    ) -> str | None:
        self.requests.append(request)
        return self.result


class _StaticWorkspaceManager:
    def __init__(self, executor: _RecordingSessionScheduler) -> None:
        self.executor = executor
        self.started_workspaces: list[str] = []
        self.bindings: list[tuple[str, str, str]] = []

    async def ensure_started(self, workspace: str) -> _RecordingSessionScheduler:
        self.started_workspaces.append(workspace)
        return self.executor

    def bind_workspace(self, workspace: str, channel: str, session_id: str) -> None:
        self.bindings.append((workspace, channel, session_id))


def _setup(
    tmp_path: Path,
) -> tuple[TaskManager, _RecordingSessionScheduler, _StaticWorkspaceManager]:
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()

    config_root = tmp_path / "ws"
    (config_root / "tasks").mkdir(parents=True)
    (config_root / ".aide" / "sessions").mkdir(parents=True)

    executor = _RecordingSessionScheduler()
    workspace_manager = _StaticWorkspaceManager(executor)
    gateway = ExecutionGateway(workspace_manager, default_workspace="ws")
    return (
        TaskManager(gateway, workspace_name="ws", config_root=config_root),
        executor,
        workspace_manager,
    )


class TestCRUD:
    def test_create_and_list(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        record = tm.create(
            TaskCreate(
            name="my-task",
            description="Test",
            task_md="你是一个分析师",
            )
        )
        assert record.name == "my-task"
        assert record.id

        tasks = tm.list_tasks()
        assert len(tasks) == 1

    def test_create_duplicate_name_fails(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        tm.create(TaskCreate(name="dup"))
        with pytest.raises(ValueError, match="already exists"):
            tm.create(TaskCreate(name="dup"))

    def test_get_by_name(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        created = tm.create(TaskCreate(name="find-me"))
        found = tm.get_by_name("find-me")
        assert found is not None
        assert found.id == created.id

    def test_delete(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        record = tm.create(TaskCreate(name="to-delete"))
        assert tm.delete(record.id) is True
        assert tm.get(record.id) is None

    def test_enable_disable(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        record = tm.create(TaskCreate(name="toggle"))
        assert tm.disable(record.id) is True
        assert tm.get(record.id).enabled is False
        assert tm.enable(record.id) is True
        assert tm.get(record.id).enabled is True

    def test_create_writes_task_md(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        tm.create(TaskCreate(name="with-file", task_md="My prompt"))
        task_md = tmp_path / "ws" / "tasks" / "with-file" / "TASK.md"
        assert task_md.exists()
        content = task_md.read_text(encoding="utf-8")
        assert "name: with-file" in content
        assert "My prompt" in content

    def test_create_writes_frontmatter_fields(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        record = tm.create(
            TaskCreate(
            name="scheduled",
            description="Runs daily",
            task_md="Do the work",
            session_mode="rolling",
            session_id_override="scheduled-room",
            executor=ExecutorSpec.named("deepseek"),
            pattern="explore_plan_execute",
            max_steps=8,
            context_mode="isolated",
            node_context={"plan": ["workspace_identity"]},
            default_evaluate_mode="autoapprove",
            node_evaluate_modes={"plan": "autoapprove"},
            node_evaluate_resources={"plan": ["Steps are clear and actionable"]},
            publish_outbound=False,
            cron_expr="0 9 * * *",
            enabled=False,
            )
        )
        assert record.default_evaluate_mode == "autoapprove"
        assert record.node_evaluate_modes == {"plan": "autoapprove"}
        assert record.node_evaluate_resources == {
            "plan": ["Steps are clear and actionable"]
        }
        assert record.session_id_override == "scheduled-room"
        task_md = tmp_path / "ws" / "tasks" / "scheduled" / "TASK.md"
        content = task_md.read_text(encoding="utf-8")
        assert "description: Runs daily" in content
        assert "session_mode: rolling" in content
        assert "session_id_override: scheduled-room" in content
        assert "executor: deepseek" in content
        assert "pattern: explore_plan_execute" in content
        assert "max_steps: 8" in content
        assert "context_mode: isolated" in content
        assert "node_context:" in content
        assert "default_evaluate_mode: autoapprove" in content
        assert "node_evaluate_modes:" in content
        assert "node_evaluate_resources:" in content
        assert "  - Steps are clear and actionable" in content
        assert "publish_outbound: false" in content
        assert "cron_expr:" in content
        assert "0 9 * * *" in content
        assert "enabled: false" in content

    def test_update_uses_task_file_as_source_of_truth_for_unspecified_fields(
        self, tmp_path: Path
    ) -> None:
        tm, _, _ = _setup(tmp_path)
        record = tm.create(
            TaskCreate(
            name="file-truth",
            description="Before",
            task_md="Original body",
            )
        )

        task_md = tmp_path / "ws" / "tasks" / "file-truth" / "TASK.md"
        task_md.write_text(
            (
                "---\n"
                "name: file-truth\n"
                "description: From file\n"
                "default_evaluate_mode: autoapprove\n"
                "node_context:\n"
                "  run_action:\n"
                "    - prompt:project_context\n"
                "---\n"
                "\n"
                "File body\n"
            ),
            encoding="utf-8",
        )

        updated = tm.update(record.id, TaskUpdate(description="Changed via API"))

        assert updated is not None
        refreshed = tm.get(record.id)
        assert refreshed is not None
        assert refreshed.description == "Changed via API"
        assert refreshed.default_evaluate_mode == "autoapprove"
        assert refreshed.node_context == {"run_action": ["prompt:project_context"]}
        content = task_md.read_text(encoding="utf-8")
        assert "description: Changed via API" in content
        assert "default_evaluate_mode: autoapprove" in content
        assert "prompt:project_context" in content

    def test_enable_disable_syncs_task_md(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        record = tm.create(TaskCreate(name="toggle-file"))
        task_md = tmp_path / "ws" / "tasks" / "toggle-file" / "TASK.md"

        assert tm.disable(record.id) is True
        content = task_md.read_text(encoding="utf-8")
        assert "enabled: false" in content

        assert tm.enable(record.id) is True
        content = task_md.read_text(encoding="utf-8")
        assert "enabled: false" not in content

    def test_delete_removes_task_directory(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        record = tm.create(TaskCreate(name="delete-file"))
        task_dir = tmp_path / "ws" / "tasks" / "delete-file"

        assert task_dir.exists()
        assert tm.delete(record.id) is True
        assert not task_dir.exists()


class TestImport:
    def test_import_from_file(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        task_file = tmp_path / "external" / "TASK.md"
        task_file.parent.mkdir(parents=True)
        task_file.write_text(
            "---\nname: imported\ndescription: From file\n---\nAnalyze data\n",
            encoding="utf-8",
        )
        record = tm.import_from_file(task_file)
        assert record.name == "imported"
        assert record.description == "From file"
        assert "Analyze data" in record.task_md

    def test_import_from_file_preserves_task_settings(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        task_file = tmp_path / "external-typed" / "TASK.md"
        task_file.parent.mkdir(parents=True)
        task_file.write_text(
            (
                "---\n"
                "name: imported-typed\n"
                "session_mode: rolling\n"
                "executor: qa\n"
                "pattern: explore_plan_execute\n"
                "max_steps: 6\n"
                "context_mode: isolated\n"
                "node_context:\n"
                "  plan:\n"
                "    - workspace_identity\n"
                "default_evaluate_mode: autoapprove\n"
                "node_evaluate_modes:\n"
                "  plan: autoapprove\n"
                "node_evaluate_resources:\n"
                "  plan:\n"
                "    - prompt:plan-review\n"
                "publish_outbound: false\n"
                'cron_expr: "15 10 * * 1"\n'
                "enabled: false\n"
                "---\n"
                "Analyze drift\n"
            ),
            encoding="utf-8",
        )

        record = tm.import_from_file(task_file)
        assert record.session_mode == "rolling"
        assert ExecutorSpec.model_validate(record.executor) == ExecutorSpec.named("qa")
        assert record.pattern == "explore_plan_execute"
        assert record.max_steps == 6
        assert record.context_mode == "isolated"
        assert record.node_context == {"plan": ["workspace_identity"]}
        assert record.default_evaluate_mode == "autoapprove"
        assert record.node_evaluate_modes == {"plan": "autoapprove"}
        assert record.node_evaluate_resources == {"plan": ["prompt:plan-review"]}
        assert record.publish_outbound is False
        assert record.cron_expr == "15 10 * * 1"
        assert record.enabled is False

    def test_startup_auto_import(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        task_dir = tmp_path / "ws" / "tasks" / "auto-task"
        task_dir.mkdir(parents=True)
        (task_dir / "TASK.md").write_text(
            "---\nname: auto-task\n---\nAuto-discovered prompt\n",
            encoding="utf-8",
        )

        tm.startup()
        tasks = tm.list_tasks()
        names = {t.name for t in tasks}
        assert "auto-task" in names

    def test_startup_syncs_file_to_index_without_rewriting_task_file(
        self, tmp_path: Path
    ) -> None:
        tm, _, _ = _setup(tmp_path)
        task_dir = tmp_path / "ws" / "tasks" / "canonical-task"
        task_dir.mkdir(parents=True)
        task_file = task_dir / "TASK.md"
        original = (
            "---\n"
            "name: canonical-task\n"
            "description: Comes from file\n"
            "default_evaluate_mode: autoapprove\n"
            "---\n"
            "\n"
            "Prompt from file\n"
        )
        task_file.write_text(original, encoding="utf-8")

        tm.startup()

        record = tm.get_by_name("canonical-task")
        assert record is not None
        assert record.description == "Comes from file"
        assert record.default_evaluate_mode == "autoapprove"
        assert task_file.read_text(encoding="utf-8") == original

    def test_startup_creates_default_task(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        tm.startup()
        default = tm.get_by_name("__default__")
        assert default is not None
        assert (
            default.description == "Default task for ordinary workspace interactions."
        )
        assert "default task" in default.task_md

        task_file = tmp_path / "ws" / "tasks" / "__default__" / "TASK.md"
        content = task_file.read_text(encoding="utf-8")
        assert "Default task for ordinary workspace interactions." in content
        assert "standard execution entrypoint" in content
        assert "in ws" in content

    def test_startup_idempotent(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        tm.startup()
        tm.startup()  # second call should not create duplicate
        defaults = [t for t in tm.list_tasks() if t.name == "__default__"]
        assert len(defaults) == 1

    def test_startup_preserves_explicit_default_task(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        tm.create(TaskCreate(name="__default__", publish_outbound=False))

        tm.startup()

        default = tm.get_by_name("__default__")
        assert default is not None
        assert default.publish_outbound is False

    def test_startup_uses_workspace_task_default_prompt_template(
        self, tmp_path: Path
    ) -> None:
        tm, _, _ = _setup(tmp_path)
        prompts_dir = tmp_path / "ws" / "prompts"
        prompts_dir.mkdir(parents=True)
        (prompts_dir / "task_default.md").write_text(
            "Workspace default for {{ workspace_name }} via {{ task_name }}.",
            encoding="utf-8",
        )

        tm.startup()

        default = tm.get_by_name("__default__")
        assert default is not None
        assert default.task_md == "Workspace default for ws via __default__."

    def test_startup_backfills_historical_default_task_prompt(
        self, tmp_path: Path
    ) -> None:
        tm, _, _ = _setup(tmp_path)
        tm.create(
            TaskCreate(
            name="__default__",
            description="Default fallback task for unmatched requests.",
            task_md="",
            )
        )

        tm.startup()

        default = tm.get_by_name("__default__")
        assert default is not None
        assert (
            default.description == "Default task for ordinary workspace interactions."
        )
        assert "standard execution entrypoint" in default.task_md

    def test_reindex_prunes_deleted_task_rows(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        record = tm.create(TaskCreate(name="stale-task", task_md="Hello"))
        task_dir = tmp_path / "ws" / "tasks" / "stale-task"
        assert task_dir.exists()

        shutil.rmtree(task_dir)
        stats = tm.reindex()

        assert stats.deleted == 1
        assert tm.get(record.id) is None

    def test_ensure_default_task_restores_missing_file_and_persists_task_dir(
        self, tmp_path: Path
    ) -> None:
        tm, _, _ = _setup(tmp_path)
        created = tm.create(
            TaskCreate(
            name="__default__",
            description="Default task for ordinary workspace interactions.",
            task_md="This is the workspace's default task.",
            )
        )
        task_dir = tmp_path / "ws" / "tasks" / "__default__"
        task_file = task_dir / "TASK.md"
        assert task_file.exists()

        created.task_dir = ""
        tm._store.save(created)
        task_file.unlink()
        task_dir.rmdir()

        restored = tm.ensure_default_task()
        reloaded = tm.get(restored.id)

        assert restored.task_dir == str(task_dir)
        assert reloaded is not None
        assert reloaded.task_dir == str(task_dir)
        assert task_file.exists()
        assert "This is the workspace's default task." in task_file.read_text(
            encoding="utf-8"
        )


class TestExecution:
    @pytest.mark.asyncio
    async def test_run_by_id(self, tmp_path: Path) -> None:
        tm, executor, workspace_manager = _setup(tmp_path)
        record = tm.create(TaskCreate(name="runnable", task_md="Go"))

        result = await tm.run(
            record.id,
            source_data="do stuff",
            metadata={"source_marker": "msg-root"},
        )
        assert result["task_id"] == record.id
        assert result["task_name"] == record.name
        assert result["session_id"].startswith("runnable:")
        assert workspace_manager.started_workspaces == ["ws"]
        assert len(executor.requests) == 1
        request = executor.requests[0]
        assert request.task_id == record.id
        assert request.channel == "task"
        assert request.session_id.startswith("runnable:")
        assert request.content == "do stuff"
        assert request.trigger == "manual"
        assert request.metadata["source_marker"] == "msg-root"
        assert request.metadata["task_md"] == "Go"
        assert request.workspace_name == "ws"
        assert request.task_name == "runnable"
        assert request.task_pattern == record.pattern
        assert "task_id" not in request.metadata
        assert request.resolved_task_session_id == request.session_id

    @pytest.mark.asyncio
    async def test_run_by_name(self, tmp_path: Path) -> None:
        tm, executor, workspace_manager = _setup(tmp_path)
        tm.create(TaskCreate(name="by-name", task_md="Go"))
        result = await tm.run_by_name("by-name")
        assert result["task_name"] == "by-name"
        assert workspace_manager.started_workspaces == ["ws"]
        assert len(executor.requests) == 1
        assert executor.requests[0].content == ""

    @pytest.mark.asyncio
    async def test_run_passes_executor_override_metadata(self, tmp_path: Path) -> None:
        tm, executor, _ = _setup(tmp_path)
        record = tm.create(TaskCreate(name="override-executor", task_md="Go"))

        await tm.run(
            record.id,
            executor=ExecutorSpec.named(
                "codex",
                model="o3",
                reasoning_effort="xhigh",
            ),
        )

        request = executor.requests[0]
        assert request.executor == ExecutorSpec.named(
            "codex",
            model="o3",
            reasoning_effort="xhigh",
        )

    @pytest.mark.asyncio
    async def test_run_passes_selected_skills_as_execution_overlay(
        self, tmp_path: Path
    ) -> None:
        tm, executor, _ = _setup(tmp_path)
        record = tm.create(TaskCreate(name="skill-run", task_md="Go"))

        await tm.run(record.id, skills=["reviewer", "reviewer", "team"])

        request = executor.requests[0]
        assert request.execution is not None
        assert request.execution.skills == ["reviewer", "team"]

    @pytest.mark.asyncio
    async def test_run_rejects_sandbox_runtime_location(self, tmp_path: Path) -> None:
        tm, executor, _ = _setup(tmp_path)
        record = tm.create(TaskCreate(name="sandbox-old-path", task_md="Go"))

        with pytest.raises(RuntimeError, match="worker --sandbox"):
            await tm.run(record.id, runtime_location="sandbox")

        assert executor.requests == []

    @pytest.mark.asyncio
    async def test_run_uses_pre_resolved_session_id(self, tmp_path: Path) -> None:
        tm, executor, _ = _setup(tmp_path)
        record = tm.create(TaskCreate(name="resolved-session", task_md="Go"))

        result = await tm.run(
            record.id,
            resolved_session_id="session:override",
        )

        request = executor.requests[0]
        assert result["session_id"] == "session:override"
        assert request.session_id == "session:override"
        assert request.resolved_task_session_id == "session:override"

    @pytest.mark.asyncio
    async def test_run_nonexistent_raises(self, tmp_path: Path) -> None:
        tm, _, _ = _setup(tmp_path)
        with pytest.raises(ValueError, match="not found"):
            await tm.run("nonexistent")
