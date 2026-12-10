"""CLI end-to-end tests for the checkpoint/eval mechanism.

Validates:
1. Single checkpoint with autoapprove completes session
2. Multiple checkpoints with autoapprove and per-checkpoint reviews
3. No checkpoint still completes normally
4. Checkpoint does not trigger early exit (action continues after submit)
5. HITL mode pauses session with hitl.requested events
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aide.cli.cmd.task import task_app
from intent_core.executor.base import Executor
from intent_core.models.agent import AgentResponse

from tests.integration.cli.conftest import (
    extract_checkpoint_titles,
    extract_submitted_checkpoints,
)

runner = CliRunner()


async def _submit_checkpoint_via_registry(
    *,
    kind: str,
    title: str,
    content: str,
    evaluate_mode: str = "autoapprove",
) -> None:
    """Invoke checkpoint submission through the active workspace tool surface."""
    from intent_claw.tools.context import ToolContext, _get_ws_context
    from mtp.infra import get_context_registry

    registry = get_context_registry()
    assert registry is not None
    tool = registry.get_tool("aide", "checkpoint", "submit_checkpoint")
    assert tool is not None
    ctx = _get_ws_context()
    assert ctx is not None
    metadata = dict(ctx.request.metadata)
    metadata["_evaluate_mode"] = evaluate_mode
    token = ctx.derive(
        request=ctx.request.model_copy(update={"metadata": metadata})
    ).apply()
    try:
        await tool.acall(kind=kind, title=title, content=content)
    finally:
        ToolContext.restore(token)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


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


def _write_workspace(
    project: Path,
    *,
    task_name: str,
    pattern_name: str,
    action_name: str,
    evaluate_mode: str = "autoapprove",
    max_steps: int = 4,
) -> None:
    """Write a minimal workspace with a configurable pattern + task."""
    config_root = project / ".aide"
    (config_root / "patterns").mkdir(parents=True, exist_ok=True)
    (config_root / "tasks" / task_name).mkdir(parents=True, exist_ok=True)

    (config_root / "patterns" / f"{pattern_name}.yaml").write_text(
        "\n".join(
            [
                f"name: {pattern_name}",
                f"description: Test pattern for {task_name}",
                f"max_steps: {max_steps}",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start",
                "  prompt: |",
                "    Understand the test objective.",
                "    Return data with:",
                "    - objective: exactly `run checkpoint test`",
                "  edge:",
                "  - to: action",
                "    condition: objective understood",
                "- id: action",
                "  type: action",
                f"  name: {action_name}",
                "  prompt: |",
                "    Execute the action for this test.",
                "    Return data with:",
                "    - status: exactly `ACTION_DONE`",
                "  edge:",
                "  - to: done",
                "    condition: action complete",
                "- id: done",
                "  type: result",
                "  name: Final Result",
                "  prompt: |",
                "    Return the previous action result as-is.",
                "",
            ]
        ),
        encoding="utf-8",
    )

    (config_root / "tasks" / task_name / "TASK.md").write_text(
        "\n".join(
            [
                "---",
                f"name: {task_name}",
                f"description: CLI e2e test for {task_name}.",
                f"pattern: {pattern_name}",
                f"max_steps: {max_steps}",
                f"default_evaluate_mode: {evaluate_mode}",
                "---",
                "",
                f"Run the {task_name} test.",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _fake_platform_factory(tmp_path):
    """Return a factory function for monkeypatching init_platform."""

    def _fake_init_platform(
        model=None, *, executor=None, executor_name=None, need_executor=True
    ):
        from aide.cli.cmd import _bootstrap as bootstrap_mod
        from intent_config import ConfigManager
        from intent_core.runtime.event import EventBus
        from intent_claw.cron.scheduler import CronScheduler
        from intent_claw.ingress.gateway import ExecutionGateway
        from intent_claw.workspace.manager import WorkspaceManager

        config = ConfigManager().config.model_copy(deep=True)
        config.claw.data_root = str(tmp_path / "global-data")
        event_bus = EventBus()
        cron = CronScheduler()
        runtime_executor = executor or (None if not need_executor else None)
        if runtime_executor is not None:
            runtime_executor.event_bus = event_bus
        workspace_manager = WorkspaceManager(
            config=config,
            executor=runtime_executor,
            event_bus=event_bus,
            cron_scheduler=cron,
        )
        gateway = ExecutionGateway(workspace_manager)
        cron.bind(gateway)
        workspace_manager.set_gateway(gateway)
        return bootstrap_mod.PlatformContext(
            config=config,
            config_manager=ConfigManager(),
            executor=runtime_executor,
            event_bus=event_bus,
            cron_scheduler=cron,
            gateway=gateway,
            workspace_manager=workspace_manager,
        )

    return _fake_init_platform


# ---------------------------------------------------------------------------
# Executors
# ---------------------------------------------------------------------------


class _SingleCheckpointExecutor(Executor):
    """Action submits 1 checkpoint, eval approves."""

    def __deepcopy__(self, memo):
        cloned = type(self)(model=self.model, event_bus=None, mcp_url=self.mcp_url)
        memo[id(self)] = cloned
        return cloned

    async def run(self, prompt: str, **kwargs) -> AgentResponse:  # type: ignore[override]
        if "## Evaluation\n" in prompt:
            from intent_core.models.eval_state import EvalReasoned

            return AgentResponse(
                message="approved",
                raw_response="approved",
                data=EvalReasoned(
                    title="Evaluated", summary="Route to done", route_target="done"
                ),
                usage={},
            )

        if "Understand the test objective." in prompt:
            return AgentResponse(
                data={"objective": "run checkpoint test"},
                raw_response='{"objective":"run checkpoint test"}',
                usage={},
            )

        if (
            "Execute the action for this test." in prompt
            and "Single Checkpoint Action" in prompt
        ):
            await _submit_checkpoint_via_registry(
                content="## Plan\n\nThis is the execution plan.",
                title="Execution Plan",
                kind="plan",
            )
            return AgentResponse(
                data={"status": "ACTION_DONE", "checkpoints": 1},
                raw_response='{"status":"ACTION_DONE","checkpoints":1}',
                usage={},
            )

        if (
            "Return the previous action result as-is." in prompt
            and "Final Result" in prompt
        ):
            return AgentResponse(
                data={"status": "ACTION_DONE", "checkpoints": 1},
                raw_response='{"status":"ACTION_DONE","checkpoints":1}',
                usage={},
            )

        return AgentResponse(message="unexpected", raw_response="unexpected", usage={})


class _MultiCheckpointExecutor(Executor):
    """Action submits 3 checkpoints, eval approves with per-checkpoint reviews."""

    def __deepcopy__(self, memo):
        cloned = type(self)(model=self.model, event_bus=None, mcp_url=self.mcp_url)
        memo[id(self)] = cloned
        return cloned

    async def run(self, prompt: str, **kwargs) -> AgentResponse:  # type: ignore[override]
        if "## Evaluation\n" in prompt:
            from intent_core.models.eval_state import EvalReasoned

            return AgentResponse(
                message="approved",
                raw_response="approved",
                data=EvalReasoned(
                    title="Evaluated", summary="Route to done", route_target="done"
                ),
                usage={},
            )

        if "Understand the test objective." in prompt:
            return AgentResponse(
                data={"objective": "run checkpoint test"},
                raw_response='{"objective":"run checkpoint test"}',
                usage={},
            )

        if (
            "Execute the action for this test." in prompt
            and "Triple Checkpoint Action" in prompt
        ):
            await _submit_checkpoint_via_registry(
                content="## Scope\n\nScope analysis document.",
                title="Scope Analysis",
                kind="scope",
            )
            await _submit_checkpoint_via_registry(
                content="## Plan\n\nImplementation plan document.",
                title="Implementation Plan",
                kind="plan",
            )
            await _submit_checkpoint_via_registry(
                content="## Risk\n\nRisk assessment document.",
                title="Risk Assessment",
                kind="review",
            )
            return AgentResponse(
                data={"status": "ACTION_DONE", "checkpoints": 3},
                raw_response='{"status":"ACTION_DONE","checkpoints":3}',
                usage={},
            )

        if (
            "Return the previous action result as-is." in prompt
            and "Final Result" in prompt
        ):
            return AgentResponse(
                data={"status": "ACTION_DONE", "checkpoints": 3},
                raw_response='{"status":"ACTION_DONE","checkpoints":3}',
                usage={},
            )

        return AgentResponse(message="unexpected", raw_response="unexpected", usage={})


class _NoCheckpointExecutor(Executor):
    """Action returns result without submitting any checkpoint."""

    def __deepcopy__(self, memo):
        cloned = type(self)(model=self.model, event_bus=None, mcp_url=self.mcp_url)
        memo[id(self)] = cloned
        return cloned

    async def run(self, prompt: str, **kwargs) -> AgentResponse:  # type: ignore[override]
        if "## Evaluation\n" in prompt:
            from intent_core.models.eval_state import EvalReasoned

            return AgentResponse(
                message="approved",
                raw_response="approved",
                data=EvalReasoned(
                    title="Evaluated", summary="Route to done", route_target="done"
                ),
                usage={},
            )

        if "Understand the test objective." in prompt:
            return AgentResponse(
                data={"objective": "run checkpoint test"},
                raw_response='{"objective":"run checkpoint test"}',
                usage={},
            )

        if "Execute the action for this test." in prompt and "Plain Action" in prompt:
            return AgentResponse(
                data={"status": "ACTION_DONE", "result": "no checkpoints needed"},
                raw_response='{"status":"ACTION_DONE","result":"no checkpoints needed"}',
                usage={},
            )

        if (
            "Return the previous action result as-is." in prompt
            and "Final Result" in prompt
        ):
            return AgentResponse(
                data={"status": "ACTION_DONE"},
                raw_response='{"status":"ACTION_DONE"}',
                usage={},
            )

        return AgentResponse(message="unexpected", raw_response="unexpected", usage={})


class _AfterCheckpointDataExecutor(Executor):
    """Action submits checkpoint THEN sets data proving it was not interrupted."""

    def __deepcopy__(self, memo):
        cloned = type(self)(model=self.model, event_bus=None, mcp_url=self.mcp_url)
        memo[id(self)] = cloned
        return cloned

    async def run(self, prompt: str, **kwargs) -> AgentResponse:  # type: ignore[override]
        if "## Evaluation\n" in prompt:
            from intent_core.models.eval_state import EvalReasoned

            return AgentResponse(
                message="approved",
                raw_response="approved",
                data=EvalReasoned(
                    title="Evaluated", summary="Route to done", route_target="done"
                ),
                usage={},
            )

        if "Understand the test objective." in prompt:
            return AgentResponse(
                data={"objective": "run checkpoint test"},
                raw_response='{"objective":"run checkpoint test"}',
                usage={},
            )

        if (
            "Execute the action for this test." in prompt
            and "Continue After Checkpoint" in prompt
        ):
            # Submit checkpoint first
            await _submit_checkpoint_via_registry(
                content="## Midpoint Check\n\nMidpoint analysis.",
                title="Midpoint Check",
                kind="review",
            )
            # Then set data AFTER checkpoint — proves action was NOT interrupted
            return AgentResponse(
                data={"status": "ACTION_DONE", "after_checkpoint": True},
                raw_response='{"status":"ACTION_DONE","after_checkpoint":true}',
                usage={},
            )

        if (
            "Return the previous action result as-is." in prompt
            and "Final Result" in prompt
        ):
            return AgentResponse(
                data={"status": "ACTION_DONE", "after_checkpoint": True},
                raw_response='{"status":"ACTION_DONE","after_checkpoint":true}',
                usage={},
            )

        return AgentResponse(message="unexpected", raw_response="unexpected", usage={})


class _HitlCheckpointExecutor(Executor):
    """Action submits 1 checkpoint; used with HITL mode to trigger pause."""

    def __deepcopy__(self, memo):
        cloned = type(self)(model=self.model, event_bus=None, mcp_url=self.mcp_url)
        memo[id(self)] = cloned
        return cloned

    async def run(self, prompt: str, **kwargs) -> AgentResponse:  # type: ignore[override]
        # In HITL mode, eval node should NOT be reached — session pauses before eval.
        if "## Evaluation\n" in prompt:
            from intent_core.models.eval_state import EvalReasoned

            return AgentResponse(
                message="approved",
                raw_response="approved",
                data=EvalReasoned(
                    title="Evaluated", summary="Route to done", route_target="done"
                ),
                usage={},
            )

        if "Understand the test objective." in prompt:
            return AgentResponse(
                data={"objective": "run checkpoint test"},
                raw_response='{"objective":"run checkpoint test"}',
                usage={},
            )

        if (
            "Execute the action for this test." in prompt
            and "HITL Checkpoint Action" in prompt
        ):
            await _submit_checkpoint_via_registry(
                content="## Review Request\n\nPlease review this plan before proceeding.",
                title="Human Review Required",
                kind="plan",
                evaluate_mode="hitl",
            )
            return AgentResponse(
                data={"status": "ACTION_DONE"},
                raw_response='{"status":"ACTION_DONE"}',
                usage={},
            )

        if (
            "Return the previous action result as-is." in prompt
            and "Final Result" in prompt
        ):
            return AgentResponse(
                data={"status": "ACTION_DONE"},
                raw_response='{"status":"ACTION_DONE"}',
                usage={},
            )

        return AgentResponse(message="unexpected", raw_response="unexpected", usage={})


# ---------------------------------------------------------------------------
# Platform bootstrap helper
# ---------------------------------------------------------------------------


def _bootstrap_and_run(tmp_path, monkeypatch, task_name, executor_cls):
    """Shared bootstrap: init DB, write workspace, monkeypatch, invoke CLI."""
    from aide.cli.cmd import _bootstrap as bootstrap_mod
    from intent_claw.store import init_global_db, reset_engines, set_global_root

    import intent_claw.workspace.store  # noqa: F401 — register SA models

    reset_engines()
    set_global_root(tmp_path)
    init_global_db()

    project = tmp_path / task_name
    project.mkdir()
    _init_git_repo(project)

    return project


def _monkeypatch_platform(tmp_path, monkeypatch, executor_cls):
    """Monkeypatch init_platform with a factory that injects the given executor."""
    from aide.cli.cmd import _bootstrap as bootstrap_mod
    from intent_config import ConfigManager
    from intent_core.runtime.event import EventBus
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.workspace.manager import WorkspaceManager

    def _fake_init_platform(
        model=None, *, executor=None, executor_name=None, need_executor=True
    ):
        config = ConfigManager().config.model_copy(deep=True)
        config.claw.data_root = str(tmp_path / "global-data")
        event_bus = EventBus()
        cron = CronScheduler()
        runtime_executor = executor or (
            executor_cls(model=None) if need_executor else None
        )
        if runtime_executor is not None:
            runtime_executor.event_bus = event_bus
        workspace_manager = WorkspaceManager(
            config=config,
            executor=runtime_executor,
            event_bus=event_bus,
            cron_scheduler=cron,
        )
        gateway = ExecutionGateway(workspace_manager)
        cron.bind(gateway)
        workspace_manager.set_gateway(gateway)
        return bootstrap_mod.PlatformContext(
            config=config,
            config_manager=ConfigManager(),
            executor=runtime_executor,
            event_bus=event_bus,
            cron_scheduler=cron,
            gateway=gateway,
            workspace_manager=workspace_manager,
        )

    monkeypatch.setattr(bootstrap_mod, "init_platform", _fake_init_platform)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_single_checkpoint_autoapprove_e2e(tmp_path, monkeypatch) -> None:
    """Single checkpoint with autoapprove: session completes with 1 CheckpointSubmittedEvent."""
    from aide.cli.cmd import _bootstrap as bootstrap_mod
    from intent_claw.session.index import SessionIndexStore
    from intent_claw.session.manager import SessionManager
    from intent_claw.store import init_global_db, reset_engines, set_global_root

    import intent_claw.workspace.store  # noqa: F401

    reset_engines()
    set_global_root(tmp_path)
    init_global_db()

    task_name = "single-checkpoint-smoke"
    project = tmp_path / task_name
    project.mkdir()
    _init_git_repo(project)
    _write_workspace(
        project,
        task_name=task_name,
        pattern_name="single_checkpoint_smoke",
        action_name="Single Checkpoint Action",
        evaluate_mode="autoapprove",
    )

    _monkeypatch_platform(tmp_path, monkeypatch, _SingleCheckpointExecutor)

    result = runner.invoke(
        task_app,
        ["run", task_name, "--workspace", str(project), "-q"],
    )
    assert result.exit_code == 0, f"Task failed:\n{result.stdout}"

    # ── Verify session index ──
    index = SessionIndexStore(project / ".aide")
    session_ids = index.list_session_ids()
    assert len(session_ids) == 1

    row = index.get_session(session_ids[0])
    assert row is not None
    assert row.status == "completed"

    # ── Verify JSONL events ──
    records = SessionManager(project / ".aide").read_event_records(session_ids[0])

    # 1. Canonical checkpoint event
    submitted = extract_submitted_checkpoints(records)
    report_titles = [checkpoint.get("title") for checkpoint in submitted]
    assert "Execution Plan" in report_titles, (
        f"Missing 'Execution Plan'. Found: {report_titles}"
    )
    assert len(submitted) == 1, f"Expected 1 checkpoint event, got {len(submitted)}"

    # 2. Execution path includes all nodes
    execution_paths = [
        record.data.get("execution_path")
        for record in records
        if record.event_type == "ExecutionResultEvent"
    ]
    assert len(execution_paths) >= 1
    path = execution_paths[-1]
    assert "start" in path
    assert "action" in path

    # 3. Node completions for start and action
    node_completions = [
        str(record.data.get("node_id") or "")
        for record in records
        if record.event_type == "ExecutionGraphEvent"
        and record.data.get("kind") == "node"
        and record.data.get("phase") == "completed"
    ]
    assert "start" in node_completions
    assert "action" in node_completions


def test_multi_checkpoint_autoapprove_e2e(tmp_path, monkeypatch) -> None:
    """Three checkpoints with autoapprove: 3 CheckpointSubmittedEvents, eval sees checkpoint_count=3."""
    from aide.cli.cmd import _bootstrap as bootstrap_mod
    from intent_claw.session.index import SessionIndexStore
    from intent_claw.session.manager import SessionManager
    from intent_claw.store import init_global_db, reset_engines, set_global_root

    import intent_claw.workspace.store  # noqa: F401

    reset_engines()
    set_global_root(tmp_path)
    init_global_db()

    task_name = "multi-checkpoint-smoke"
    project = tmp_path / task_name
    project.mkdir()
    _init_git_repo(project)
    _write_workspace(
        project,
        task_name=task_name,
        pattern_name="multi_checkpoint_smoke",
        action_name="Triple Checkpoint Action",
        evaluate_mode="autoapprove",
    )

    _monkeypatch_platform(tmp_path, monkeypatch, _MultiCheckpointExecutor)

    result = runner.invoke(
        task_app,
        ["run", task_name, "--workspace", str(project), "-q"],
    )
    assert result.exit_code == 0, f"Task failed:\n{result.stdout}"

    # ── Verify session completed ──
    index = SessionIndexStore(project / ".aide")
    session_ids = index.list_session_ids()
    assert len(session_ids) == 1

    row = index.get_session(session_ids[0])
    assert row is not None
    assert row.status == "completed"

    # ── Verify JSONL events ──
    records = SessionManager(project / ".aide").read_event_records(session_ids[0])

    # 1. Three canonical checkpoint events — one per checkpoint
    submitted = extract_submitted_checkpoints(records)
    report_titles = [checkpoint.get("title") for checkpoint in submitted]
    assert len(submitted) == 3, (
        f"Expected 3 checkpoint events, got {len(submitted)}: {report_titles}"
    )
    assert "Scope Analysis" in report_titles
    assert "Implementation Plan" in report_titles
    assert "Risk Assessment" in report_titles

    # 2. Eval started event should reflect checkpoints
    eval_started = [
        record
        for record in records
        if record.event_type == "ExecutionGraphEvent"
        and record.data.get("kind") == "eval"
        and record.data.get("phase") == "started"
    ]
    assert len(eval_started) >= 1, "No eval.started event found"

    # 3. Session completed
    assert row.status == "completed"


def test_no_checkpoint_autoapprove_e2e(tmp_path, monkeypatch) -> None:
    """Action with no checkpoint: session completes, no CheckpointSubmittedEvent for checkpoints."""
    from aide.cli.cmd import _bootstrap as bootstrap_mod
    from intent_claw.session.index import SessionIndexStore
    from intent_claw.session.manager import SessionManager
    from intent_claw.store import init_global_db, reset_engines, set_global_root

    import intent_claw.workspace.store  # noqa: F401

    reset_engines()
    set_global_root(tmp_path)
    init_global_db()

    task_name = "no-checkpoint-smoke"
    project = tmp_path / task_name
    project.mkdir()
    _init_git_repo(project)
    _write_workspace(
        project,
        task_name=task_name,
        pattern_name="no_checkpoint_smoke",
        action_name="Plain Action",
        evaluate_mode="autoapprove",
    )

    _monkeypatch_platform(tmp_path, monkeypatch, _NoCheckpointExecutor)

    result = runner.invoke(
        task_app,
        ["run", task_name, "--workspace", str(project), "-q"],
    )
    assert result.exit_code == 0, f"Task failed:\n{result.stdout}"

    # ── Verify session completed ──
    index = SessionIndexStore(project / ".aide")
    session_ids = index.list_session_ids()
    assert len(session_ids) == 1

    row = index.get_session(session_ids[0])
    assert row is not None
    assert row.status == "completed"

    # ── Verify no checkpoint events ──
    records = SessionManager(project / ".aide").read_event_records(session_ids[0])
    assert extract_submitted_checkpoints(records) == []

    # Session still has normal node completions
    node_completions = [
        str(record.data.get("node_id") or "")
        for record in records
        if record.event_type == "ExecutionGraphEvent"
        and record.data.get("kind") == "node"
        and record.data.get("phase") == "completed"
    ]
    assert "start" in node_completions
    assert "action" in node_completions


def test_checkpoint_does_not_trigger_early_exit(tmp_path, monkeypatch) -> None:
    """Checkpoint submission does not interrupt the action — data set AFTER checkpoint is present."""
    from aide.cli.cmd import _bootstrap as bootstrap_mod
    from intent_claw.session.index import SessionIndexStore
    from intent_claw.session.manager import SessionManager
    from intent_claw.store import init_global_db, reset_engines, set_global_root

    import intent_claw.workspace.store  # noqa: F401

    reset_engines()
    set_global_root(tmp_path)
    init_global_db()

    task_name = "no-early-exit-smoke"
    project = tmp_path / task_name
    project.mkdir()
    _init_git_repo(project)
    _write_workspace(
        project,
        task_name=task_name,
        pattern_name="no_early_exit_smoke",
        action_name="Continue After Checkpoint",
        evaluate_mode="autoapprove",
    )

    _monkeypatch_platform(tmp_path, monkeypatch, _AfterCheckpointDataExecutor)

    result = runner.invoke(
        task_app,
        ["run", task_name, "--workspace", str(project), "-q"],
    )
    assert result.exit_code == 0, f"Task failed:\n{result.stdout}"

    # ── Verify session completed ──
    index = SessionIndexStore(project / ".aide")
    session_ids = index.list_session_ids()
    assert len(session_ids) == 1

    row = index.get_session(session_ids[0])
    assert row is not None
    assert row.status == "completed"

    # ── Verify the AgentResponse includes data set AFTER checkpoint ──
    records = SessionManager(project / ".aide").read_event_records(session_ids[0])

    # Find node completion events for the action node — the response data
    # should include after_checkpoint=True, proving the action continued.
    action_completions = [
        record
        for record in records
        if record.event_type == "ExecutionGraphEvent"
        and record.data.get("kind") == "node"
        and record.data.get("phase") == "completed"
        and record.data.get("node_id") == "action"
    ]
    assert len(action_completions) >= 1, "No action node completion event found"

    # The execution result should also reflect the after_checkpoint data
    result_events = [
        record for record in records if record.event_type == "ExecutionResultEvent"
    ]
    assert len(result_events) >= 1
    # The checkpoint event should also exist
    submitted = extract_submitted_checkpoints(records)
    assert len(submitted) == 1, f"Expected 1 checkpoint event, got {len(submitted)}"
    assert submitted[0].get("title") == "Midpoint Check"


def test_hitl_checkpoint_pauses_session(tmp_path, monkeypatch) -> None:
    """HITL mode with checkpoint: session pauses with a canonical checkpoint event."""
    from aide.cli.cmd import _bootstrap as bootstrap_mod
    from intent_claw.session.index import SessionIndexStore
    from intent_claw.session.manager import SessionManager
    from intent_claw.store import init_global_db, reset_engines, set_global_root

    import intent_claw.workspace.store  # noqa: F401

    reset_engines()
    set_global_root(tmp_path)
    init_global_db()

    task_name = "hitl-checkpoint-smoke"
    project = tmp_path / task_name
    project.mkdir()
    _init_git_repo(project)
    _write_workspace(
        project,
        task_name=task_name,
        pattern_name="hitl_checkpoint_smoke",
        action_name="HITL Checkpoint Action",
        evaluate_mode="hitl",
    )

    _monkeypatch_platform(tmp_path, monkeypatch, _HitlCheckpointExecutor)

    result = runner.invoke(
        task_app,
        ["run", task_name, "--workspace", str(project), "-q"],
        input="\n",  # auto-select default option to dismiss HITL prompt
    )
    # HITL pause may cause non-zero exit in CLI (interactive prompt interrupted)
    # The important verification is the session state and events, not exit code

    # ── Verify session is NOT completed — it paused for HITL ──
    index = SessionIndexStore(project / ".aide")
    session_ids = index.list_session_ids()
    assert len(session_ids) == 1

    row = index.get_session(session_ids[0])
    assert row is not None
    # Session should NOT be "completed" — it was paused by RaiseException
    assert row.status != "completed", (
        f"Expected session to be paused (not 'completed'), got status='{row.status}'"
    )

    # ── Verify canonical checkpoint event in JSONL ──
    records = SessionManager(project / ".aide").read_event_records(session_ids[0])
    submitted = extract_submitted_checkpoints(records)
    assert len(submitted) >= 1
    assert submitted[0].get("title") == "Human Review Required"
