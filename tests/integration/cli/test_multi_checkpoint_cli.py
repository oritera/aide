"""CLI end-to-end test for multi-checkpoint evaluation flow.

Validates that:
1. An action can submit multiple checkpoints without early exit
2. All checkpoints appear in the JSONL event stream
3. EvalNode reviews all checkpoints and produces correct events
4. Session index reflects successful completion
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aide.cli.cmd.task import task_app
from intent_core.executor.base import Executor
from intent_core.models.agent import AgentResponse
from tests.integration.cli.conftest import extract_submitted_checkpoints


runner = CliRunner()


async def _submit_checkpoint_via_registry(
    *, kind: str, title: str, content: str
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
    metadata["_evaluate_mode"] = "autoapprove"
    token = ctx.derive(
        request=ctx.request.model_copy(update={"metadata": metadata})
    ).apply()
    try:
        await tool.acall(kind=kind, title=title, content=content)
    finally:
        ToolContext.restore(token)


class _MultiCheckpointExecutor(Executor):
    """Executor that submits two checkpoints during the action node."""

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

        if "Understand the multi-checkpoint test objective." in prompt:
            return AgentResponse(
                data={"objective": "submit multiple checkpoints"},
                raw_response='{"objective":"submit multiple checkpoints"}',
                usage={},
            )

        if "Submit two checkpoints: a plan and a security review." in prompt:
            await _submit_checkpoint_via_registry(
                content="## Plan\n\nThis is the execution plan.",
                title="Execution Plan",
                kind="plan",
            )
            await _submit_checkpoint_via_registry(
                content="## Security Review\n\nNo vulnerabilities found.",
                title="Security Review",
                kind="review",
            )
            return AgentResponse(
                data={"status": "CHECKPOINTS_SUBMITTED", "count": 2},
                raw_response='{"status":"CHECKPOINTS_SUBMITTED","count":2}',
                usage={},
            )

        if (
            "Return the previous action result as-is." in prompt
            and "Final Result" in prompt
        ):
            return AgentResponse(
                data={"status": "CHECKPOINTS_SUBMITTED", "count": 2},
                raw_response='{"status":"CHECKPOINTS_SUBMITTED","count":2}',
                usage={},
            )

        return AgentResponse(
            message="unexpected prompt", raw_response="unexpected prompt", usage={}
        )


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


def _write_multi_checkpoint_workspace(project: Path) -> None:
    config_root = project / ".aide"
    (config_root / "patterns").mkdir(parents=True, exist_ok=True)
    (config_root / "tasks" / "multi-checkpoint-smoke").mkdir(
        parents=True, exist_ok=True
    )

    (config_root / "patterns" / "multi_checkpoint_smoke.yaml").write_text(
        "\n".join(
            [
                "name: multi_checkpoint_smoke",
                "description: Test pattern for multiple checkpoints per action",
                "max_steps: 4",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start",
                "  prompt: |",
                "    Understand the multi-checkpoint test objective.",
                "    Return data with:",
                "    - objective: exactly `submit multiple checkpoints`",
                "  edge:",
                "  - to: action",
                "    condition: objective understood",
                "- id: action",
                "  type: action",
                "  name: Multi Checkpoint Action",
                "  prompt: |",
                "    Submit two checkpoints: a plan and a security review.",
                "    Return data with:",
                "    - status: exactly `CHECKPOINTS_SUBMITTED`",
                "    - count: exactly `2`",
                "  edge:",
                "  - to: done",
                "    condition: checkpoints submitted",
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

    (config_root / "tasks" / "multi-checkpoint-smoke" / "TASK.md").write_text(
        "\n".join(
            [
                "---",
                "name: multi-checkpoint-smoke",
                "description: CLI smoke test for multiple checkpoints in a single action.",
                "pattern: multi_checkpoint_smoke",
                "max_steps: 4",
                "default_evaluate_mode: autoapprove",
                "---",
                "",
                "Run the multi-checkpoint smoke test.",
                "",
                "Requirements:",
                "- Submit two checkpoints during the action node.",
                "- Both checkpoints should be reviewed and approved.",
                "- Finish after checkpoints are approved.",
                "",
            ]
        ),
        encoding="utf-8",
    )


def test_multi_checkpoint_events_in_session_jsonl(tmp_path, monkeypatch) -> None:
    """Multi-checkpoint action produces correct JSONL events and session state."""
    from aide.cli.cmd import _bootstrap as bootstrap_mod
    from intent_config import ConfigManager
    from intent_core.runtime.event import EventBus
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.session.index import SessionIndexStore
    from intent_claw.session.manager import SessionManager
    from intent_claw.store import init_global_db, reset_engines, set_global_root
    from intent_claw.workspace.manager import WorkspaceManager

    import intent_claw.workspace.store  # noqa: F401

    reset_engines()
    set_global_root(tmp_path)
    init_global_db()

    project = tmp_path / "multi-checkpoint-smoke"
    project.mkdir()
    _init_git_repo(project)
    _write_multi_checkpoint_workspace(project)

    def _fake_init_platform(
        model=None, *, executor=None, executor_name=None, need_executor=True
    ):
        config = ConfigManager().config.model_copy(deep=True)
        config.claw.data_root = str(tmp_path / "global-data")
        event_bus = EventBus()
        cron = CronScheduler()
        runtime_executor = executor or (
            _MultiCheckpointExecutor(model=None) if need_executor else None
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

    result = runner.invoke(
        task_app,
        ["run", "multi-checkpoint-smoke", "--workspace", str(project), "-q"],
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

    # 1. Node completion events
    node_completions = [
        str(record.data.get("node_id") or "")
        for record in records
        if record.event_type == "ExecutionGraphEvent"
        and record.data.get("kind") == "node"
        and record.data.get("phase") == "completed"
    ]
    assert "start" in node_completions
    assert "action" in node_completions

    # 2. Eval events
    eval_completions = [
        str(record.data.get("node_id") or "")
        for record in records
        if record.event_type == "ExecutionGraphEvent"
        and record.data.get("kind") == "eval"
        and record.data.get("phase") == "completed"
    ]
    assert len(eval_completions) >= 1, (
        f"No eval completions found. Events: {[r.data.get('kind') for r in records]}"
    )

    # 3. Execution path in final result event
    execution_paths = [
        record.data.get("execution_path")
        for record in records
        if record.event_type == "ExecutionResultEvent"
    ]
    assert len(execution_paths) >= 1
    assert execution_paths[-1] == ["start", "action", "done"]

    # 4. Verify canonical checkpoint events
    submitted = extract_submitted_checkpoints(records)
    report_titles = [checkpoint.get("title") for checkpoint in submitted]
    assert "Execution Plan" in report_titles, (
        f"Missing 'Execution Plan' report. Found: {report_titles}"
    )
    assert "Security Review" in report_titles, (
        f"Missing 'Security Review' report. Found: {report_titles}"
    )
