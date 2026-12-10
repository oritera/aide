from __future__ import annotations

import subprocess
from pathlib import Path

from typer.testing import CliRunner

from aide.cli.cmd.task import task_app
from intent_core.executor.base import Executor
from intent_core.models.agent import AgentResponse


runner = CliRunner()


class _SubmitReportExecutor(Executor):
    def __deepcopy__(self, memo):
        cloned = type(self)(model=self.model, event_bus=None, mcp_url=self.mcp_url)
        memo[id(self)] = cloned
        return cloned

    async def run(self, prompt: str, **kwargs) -> AgentResponse:  # type: ignore[override]
        if "## Evaluation" in prompt:
            from intent_core.models.eval_state import EvalReasoned

            return AgentResponse(
                message="approved",
                raw_response="approved",
                data=EvalReasoned(title="Evaluated", summary="Route to done", route_target="done"),
                usage={},
            )

        if "Start Smoke" in prompt:
            return AgentResponse(
                data={"objective": "submit the smoke report"},
                raw_response='{"objective":"submit the smoke report"}',
                usage={},
            )

        if "Submit Report" in prompt:
            import inspect

            from intent_claw.models.runtime import RequestContext
            from intent_claw.tools.context import ToolContext, _get_ws_context
            from mtp.infra import get_context_registry

            ctx = _get_ws_context()
            metadata = dict(ctx.request.metadata) if ctx else {}
            metadata["_evaluate_mode"] = "autoapprove"
            token = (
                ctx.derive(request=ctx.request.model_copy(update={"metadata": metadata})).apply()
                if ctx
                else ToolContext(request=RequestContext(metadata=metadata)).apply()
            )
            try:
                registry = get_context_registry()
                assert registry is not None
                namespace = registry.get_namespace("aide")
                assert namespace is not None
                tool = namespace.toolsets["checkpoint"].tools["submit_checkpoint"]
                submitted = tool.wrap_callable(infra_type=namespace.infra_type or "")(
                    kind="report",
                    title="CLI Smoke Report",
                    content="submit_checkpoint reached through tool injection",
                )
                if inspect.isawaitable(submitted):
                    await submitted
            finally:
                ToolContext.restore(token)
            return AgentResponse(
                data={
                    "status": "REPORT_SUBMITTED",
                    "title": "CLI Smoke Report",
                    "content": "submit_checkpoint reached through tool injection",
                    "kind": "report",
                },
                raw_response='{"status":"REPORT_SUBMITTED"}',
                usage={},
            )

        if "Final Result" in prompt:
            return AgentResponse(
                data={
                    "status": "REPORT_SUBMITTED",
                    "title": "CLI Smoke Report",
                    "content": "submit_checkpoint reached through tool injection",
                    "kind": "report",
                },
                raw_response='{"status":"REPORT_SUBMITTED"}',
                usage={},
            )

        return AgentResponse(message="ok", raw_response="ok", usage={})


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


def _write_smoke_workspace(project: Path) -> None:
    config_root = project / ".aide"
    (config_root / "patterns").mkdir(parents=True, exist_ok=True)
    (config_root / "tasks" / "submit-report-smoke").mkdir(parents=True, exist_ok=True)

    (config_root / "patterns" / "report_checkpoint_smoke.yaml").write_text(
        "\n".join(
            [
                "name: report_checkpoint_smoke",
                "description: Minimal CLI smoke pattern that must submit a report checkpoint exactly once.",
                "max_steps: 4",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start Smoke",
                "  prompt: |",
                "    Understand the smoke-test objective and prepare to submit the required report.",
                "    Return data with:",
                "    - objective: exactly `submit the smoke report`",
                "  edge:",
                "  - to: report",
                "    condition: smoke objective understood",
                "- id: report",
                "  type: action",
                "  name: Submit Report",
                "  prompt: |",
                "    Submit the report checkpoint exactly once with the required smoke payload.",
                "    Return data with:",
                "    - status: exactly `REPORT_SUBMITTED`",
                "    - title: exactly `CLI Smoke Report`",
                "    - content: exactly `submit_checkpoint reached through tool injection`",
                "    - kind: exactly `report`",
                "  edge:",
                "  - to: done",
                "    condition: report submitted",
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

    (config_root / "tasks" / "submit-report-smoke" / "TASK.md").write_text(
        "\n".join(
            [
                "---",
                "name: submit-report-smoke",
                "description: CLI smoke test for submit_checkpoint(kind='report') tool injection.",
                "pattern: report_checkpoint_smoke",
                "max_steps: 4",
                "default_evaluate_mode: autoapprove",
                "---",
                "",
                "Run the minimal smoke verification.",
                "",
                "Requirements:",
                "- Use the pattern instructions exactly.",
                "- The tool call must happen during task execution.",
                "- Finish immediately after the report is submitted.",
                "",
            ]
        ),
        encoding="utf-8",
    )


def test_task_run_flushes_report_event_into_session_index(tmp_path, monkeypatch) -> None:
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

    project = tmp_path / "submit-report-smoke"
    project.mkdir()
    _init_git_repo(project)
    _write_smoke_workspace(project)

    def _fake_init_platform(model=None, *, executor=None, executor_name=None, need_executor=True):
        config = ConfigManager().config.model_copy(deep=True)
        config.claw.data_root = str(tmp_path / "global-data")
        event_bus = EventBus()
        cron = CronScheduler()
        runtime_executor = executor or (_SubmitReportExecutor(model=None) if need_executor else None)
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
        ["run", "submit-report-smoke", "--workspace", str(project), "-q"],
    )

    assert result.exit_code == 0, result.stdout

    index = SessionIndexStore(project / ".aide")
    session_ids = index.list_session_ids()
    assert len(session_ids) == 1

    row = index.get_session(session_ids[0])
    assert row is not None
    assert row.status == "completed"
    import json as _json
    row_checkpoints = _json.loads(row.checkpoints_json or "[]")
    assert any(cp.get("title") == "CLI Smoke Report" and cp.get("kind") == "report" for cp in row_checkpoints)
    assert "REPORT_SUBMITTED" in row.result

    records = SessionManager(project / ".aide").read_event_records(session_ids[0])
    node_completions = [
        str(record.data.get("node_id") or "")
        for record in records
        if record.event_type == "ExecutionGraphEvent"
        and record.data.get("kind") == "node"
        and record.data.get("phase") == "completed"
    ]
    assert node_completions == ["start", "report", "done"]

    eval_completions = [
        str(record.data.get("node_id") or "")
        for record in records
        if record.event_type == "ExecutionGraphEvent"
        and record.data.get("kind") == "eval"
        and record.data.get("phase") == "completed"
    ]
    # Only the ``report`` action node is evaluated; ``start`` (INTENTION)
    # and ``done`` (RESULT) execute without a trailing EvalNode review.
    assert eval_completions == ["report"]

    execution_paths = [
        record.data.get("execution_path")
        for record in records
        if record.event_type == "ExecutionResultEvent"
    ]
    assert execution_paths[-1] == ["start", "report", "done"]

