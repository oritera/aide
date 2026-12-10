"""aide task — Task management subcommands.

Provides list/show/run/import for workspace tasks without needing
the full gateway HTTP server.
"""

import asyncio
import logging
import sys
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

if TYPE_CHECKING:
    from intent_claw.models.task import TaskCreate

task_app = typer.Typer(name="task", help="Task management")
console = Console(file=sys.__stdout__)
log = logging.getLogger(__name__)

_TASK_SANDBOX_UNSUPPORTED = (
    "Task-level sandbox execution is no longer supported. "
    "Start a full sandboxed worker with `aide worker --sandbox` "
    "and submit work to that worker instead."
)


# ── Helpers ──────────────────────────────────────────────────────────


def _init_task_manager(
    workspace: str,
    *,
    need_executor: bool = False,
    model: str | None = None,
    sync_index: bool = True,
):
    """Bootstrap platform and return (PlatformContext|WorkspaceContext, TaskManager).

    When *need_executor* is False we skip LLM init (fast, for CRUD).
    When True we do the full bootstrap (needed for run).
    """
    from aide.cli.cmd._bootstrap import ensure_workspace_registered, init_platform
    from intent_claw.task.manager import TaskManager

    pctx = init_platform(model, need_executor=need_executor)
    ws_name, _ = ensure_workspace_registered(workspace, pctx.workspace_manager)
    config_root = pctx.workspace_manager.resolve_config_root(ws_name)
    data_root = pctx.workspace_manager.resolve_data_root(ws_name)

    tm = TaskManager(
        pctx.gateway if need_executor else None,
        workspace_name=ws_name,
        config_root=config_root,
        data_root=data_root,
        cron_scheduler=pctx.cron_scheduler if need_executor else None,
    )
    if sync_index:
        tm.startup()  # sync derived task index from TASK.md files

    return pctx, ws_name, tm


def _parse_evaluate_mode(
    *,
    evaluate_mode: str | None,
    default: str | None,
) -> str | None:
    """Parse CLI flags to the canonical task evaluate mode."""
    if evaluate_mode is None:
        return default

    candidate = evaluate_mode.strip().lower()
    if candidate not in {"autoapprove", "hitl"}:
        raise typer.BadParameter("evaluate mode must be 'autoapprove' or 'hitl'")
    return candidate


def _task_file_path_for_workspace(
    workspace: str,
    name: str,
) -> Path:
    from aide.cli.cmd.utils import resolve_workspace_data_root
    from intent_claw.task.loader import TASK_FILENAME

    return resolve_workspace_data_root(workspace) / "tasks" / name / TASK_FILENAME


def _load_task_definition(
    workspace: str,
    name: str,
) -> "TaskCreate | None":
    from aide.cli.cmd.utils import resolve_workspace_data_root
    from intent_claw.task.loader import TaskLoader, parse_task_file

    task_file = _task_file_path_for_workspace(workspace, name)
    if task_file.exists():
        return parse_task_file(task_file)

    loader = TaskLoader(resolve_workspace_data_root(workspace))
    loader.discover()
    entry = loader.get(name)
    if entry is not None:
        return entry[0]

    builtin_task = _builtin_task_file_path(name)
    return parse_task_file(builtin_task) if builtin_task is not None else None


def _builtin_task_file_path(name: str) -> Path | None:
    """Return the built-in TASK.md path for *name*, when shipped by Aide."""
    from intent_claw.paths import builtin_resource_dir
    from intent_claw.task.loader import TASK_FILENAME

    task_file = builtin_resource_dir("tasks") / name / TASK_FILENAME
    return task_file if task_file.exists() else None


def _builtin_task_family_names(name: str) -> list[str]:
    """Return a built-in task and same-prefix worker tasks.

    A coordinator task such as ``debate`` can depend on ``debate-pro`` and
    ``debate-con`` without hard-coding those names in the CLI.
    """
    from intent_claw.paths import builtin_resource_dir
    from intent_claw.task.loader import TASK_FILENAME

    root = builtin_resource_dir("tasks")
    names: list[str] = []
    if (root / name / TASK_FILENAME).exists():
        names.append(name)
    prefix = f"{name}-"
    for task_file in sorted(root.glob(f"{prefix}*/{TASK_FILENAME}")):
        task_name = task_file.parent.name
        if task_name not in names:
            names.append(task_name)
    return names


def _ensure_builtin_task_available(tm, name: str) -> bool:
    builtin_task = _builtin_task_file_path(name)
    if builtin_task is None:
        return False

    from intent_claw.models.task import TaskUpdate
    from intent_claw.task.loader import parse_task_file

    data = parse_task_file(builtin_task)
    existing = tm.get_by_name(name)
    if existing is None:
        tm.create(data)
        return True

    payload = data.model_dump(exclude={"routes"})
    changed = any(getattr(existing, key) != value for key, value in payload.items())
    if not changed:
        return False

    tm.update(existing.id, TaskUpdate(**payload))
    return True


def _ensure_builtin_task_family_available(tm, name: str) -> list[str]:
    created: list[str] = []
    for task_name in _builtin_task_family_names(name):
        if _ensure_builtin_task_available(tm, task_name):
            created.append(task_name)
    return created


def _task_family_names_for_run(name: str) -> list[str]:
    names = _builtin_task_family_names(name)
    return names if names else [name]


def _collect_task_toolset_keys(tm, task_names: list[str]) -> list[str]:
    toolsets: list[str] = []
    for task_name in task_names:
        task = tm.get_by_name(task_name)
        if task is None:
            continue
        for toolset_key in task.tools:
            item = str(toolset_key).strip()
            if item and item not in toolsets:
                toolsets.append(item)
    return toolsets


def _merge_workspace_toolsets(config_root: Path, toolset_keys: list[str]) -> bool:
    requested = [name for name in toolset_keys if name]
    if not requested:
        return False

    import yaml

    tools_file = config_root / "tools.yaml"
    payload: dict[str, object] = {}
    if tools_file.exists():
        raw = yaml.safe_load(tools_file.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValueError(
                f"Workspace tools.yaml must contain a mapping: {tools_file}"
            )
        payload = dict(raw)

    raw_toolsets = payload.get("toolsets", [])
    toolsets = (
        [str(item).strip() for item in raw_toolsets]
        if isinstance(raw_toolsets, list)
        else []
    )
    changed = False
    for name in requested:
        if name not in toolsets:
            toolsets.append(name)
            changed = True
    if not changed:
        return False

    payload["toolsets"] = toolsets
    tools_file.parent.mkdir(parents=True, exist_ok=True)
    tools_file.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return True


def _prepare_task_runtime_assets(ctx, tm, name: str) -> list[str]:
    """Materialize built-in task family and declared workspace toolsets."""
    _ensure_builtin_task_family_available(tm, name)
    task_names = _task_family_names_for_run(name)
    toolsets = _collect_task_toolset_keys(tm, task_names)
    config_root = ctx.workspace_manager.resolve_config_root(ctx.workspace_name)
    _merge_workspace_toolsets(config_root, toolsets)
    return task_names


def _runtime_provider_scope(
    *,
    api_key: str | None,
    base_url: str | None,
    provider: str | None,
    model: str | None,
    executor_name: str | None = None,
) -> AbstractContextManager[object]:
    api_key = (api_key or "").strip() or None
    base_url = (base_url or "").strip() or None
    provider = (provider or "").strip() or None
    model = (model or "").strip() or None
    if api_key is None and base_url is None and provider is None and model is None:
        return nullcontext()

    from intent_config import ConfigManager, runtime_config_scope

    cm = ConfigManager()
    config = cm.config.model_copy(deep=True)
    selected = (executor_name or "").strip()
    provider_name = "default"
    if selected and selected != "default":
        executor_config = config.executors.get(selected)
        if executor_config is not None:
            provider_name = executor_config.provider
        elif selected in config.providers:
            provider_name = selected

    selected_provider = config.providers[provider_name].model_copy(deep=True)
    if api_key is not None:
        selected_provider.api_key = api_key
    if base_url is not None:
        selected_provider.base_url = base_url
    if provider is not None:
        selected_provider.provider = provider
    if model is not None:
        selected_provider.model = model
    config.providers[provider_name] = selected_provider
    return runtime_config_scope(config)


def _resolve_output_path(output: Path | None) -> Path | None:
    if output is None:
        return None
    output = output.expanduser()
    if output.is_absolute():
        return output
    return (Path.cwd() / output).resolve()


def _write_task_result(output: Path | None, result: dict[str, object]) -> None:
    if output is None:
        return
    import json

    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)


def _parse_task_run_request(
    workspace: str,
    name: str | None,
    content: str | None,
) -> tuple[str, str]:
    """Resolve CLI positional args to (task_name, content).

    Behavior:
    - no name -> run __default__
    - explicit name + content -> use both as-is
    - single positional arg -> treat it as a task name when it matches an
      existing task; otherwise treat it as content for __default__
    """
    from intent_claw.session.identity import DEFAULT_TASK_NAME

    task_name = (name or "").strip()
    if not task_name:
        return DEFAULT_TASK_NAME, content or ""
    if content is not None:
        return task_name, content

    if _task_file_path_for_workspace(workspace, task_name).exists():
        return task_name, ""
    if _load_task_definition(workspace, task_name) is not None:
        return task_name, ""

    return DEFAULT_TASK_NAME, task_name


def _task_uses_ioa(workspace: str, name: str) -> bool:
    task = _load_task_definition(workspace, name)
    if task is not None and "aide/ioa" in set(task.tools):
        return True

    tools_yaml = (
        _task_file_path_for_workspace(workspace, name).parents[2] / "tools.yaml"
    )
    if not tools_yaml.exists():
        return False
    try:
        import yaml

        payload = yaml.safe_load(tools_yaml.read_text(encoding="utf-8")) or {}
    except Exception:
        return False
    toolsets = payload.get("toolsets") if isinstance(payload, dict) else None
    return isinstance(toolsets, list) and "aide/ioa" in {
        str(item).strip() for item in toolsets
    }


def _client_host(host: str) -> str:
    value = (host or "").strip()
    if value in {"", "0.0.0.0", "::", "[::]"}:
        return "127.0.0.1"
    if ":" in value and not (value.startswith("[") and value.endswith("]")):
        return f"[{value}]"
    return value


def _configured_ioa_url(ctx) -> str:
    runtime = ctx.workspace_manager.get_runtime_state(ctx.workspace_name)
    if (
        runtime is not None
        and runtime.port
        and str(getattr(runtime, "mode", "")) == "ioa"
    ):
        return f"http://{_client_host(runtime.host)}:{runtime.port}"
    return str(ctx.config.claw.ioa.base_url or "").strip().rstrip("/")


def _require_ioa_service(ctx, task_name: str, task_uses_ioa: bool) -> str:
    if not task_uses_ioa:
        return ""
    ioa_url = _configured_ioa_url(ctx)
    if ioa_url:
        return ioa_url
    raise RuntimeError(
        f"Task '{task_name}' declares the aide/ioa toolset, but no IOA service is configured. "
        "Start one first with `ioa serve --host 127.0.0.1 --port 8231`, "
        "or configure claw.ioa.base_url in aide.yaml."
    )


def _build_executor_spec(
    *,
    executor_name: str | None,
    model: str | None,
    reasoning_effort: str | None,
    task_executor=None,
):
    """Build an ExecutorSpec from CLI flags, optionally overlaying a task executor."""
    from intent_claw.models.execution import ExecutorSpec

    executor_name = (executor_name or "").strip() or None
    model = (model or "").strip() or None
    reasoning_effort = (reasoning_effort or "").strip() or None

    if executor_name is not None:
        if executor_name == "default":
            return ExecutorSpec.default(
                model=model,
                reasoning_effort=reasoning_effort,
            )
        return ExecutorSpec.named(
            executor_name,
            model=model,
            reasoning_effort=reasoning_effort,
        )

    if task_executor is None:
        if model is not None or reasoning_effort is not None:
            return ExecutorSpec.default(
                model=model,
                reasoning_effort=reasoning_effort,
            )
        return ExecutorSpec.inherit()

    if model is None and reasoning_effort is None:
        return ExecutorSpec.inherit()

    base_spec = ExecutorSpec.model_validate(task_executor)
    if not base_spec.is_explicit():
        base_spec = ExecutorSpec.default()
    return base_spec.model_copy(
        update={
            "model": model,
            "reasoning_effort": reasoning_effort,
        },
    )


def _format_executor(spec) -> str:
    from intent_claw.models.execution import ExecutorSpec

    executor = ExecutorSpec.model_validate(spec)
    parts = [executor.display_value()]
    if executor.model:
        parts.append(f"model={executor.model}")
    if executor.reasoning_effort:
        parts.append(f"reasoning={executor.reasoning_effort}")
    return " ".join(parts)


def _serialize_executor(spec) -> dict[str, object]:
    from intent_claw.models.execution import ExecutorSpec

    return ExecutorSpec.model_validate(spec).model_dump(mode="json", exclude_none=True)


def _format_evaluate_mode(mode: str) -> str:
    if mode == "autoapprove":
        return "[green]AI[/green]"
    return "[yellow]HITL[/yellow]"


def rebuild_task_index(workspace: str):
    from aide.cli.cmd.utils import auto_detect_workspace

    workspace = auto_detect_workspace(workspace)
    _, _, tm = _init_task_manager(
        workspace,
        need_executor=False,
        sync_index=False,
    )
    return tm.reindex()


# ── Commands ─────────────────────────────────────────────────────────


@task_app.command("list")
def task_list(
    workspace: str = typer.Option(
        "", "--workspace", "-w", help="Workspace path or name"
    ),
    json_out: bool = typer.Option(False, "--json", help="JSON output"),
) -> None:
    """List tasks in a workspace."""
    from aide.cli.cmd.utils import auto_detect_workspace

    workspace = auto_detect_workspace(workspace)
    _, ws_name, tm = _init_task_manager(workspace, need_executor=False)

    tasks = tm.list_tasks()
    if not tasks:
        if json_out:
            console.print("[]")
        else:
            console.print("[dim]No tasks found.[/dim]")
        return

    if json_out:
        import json as _json

        out = [
            {
                "id": t.id,
                "name": t.name,
                "pattern": t.pattern,
                "executor": _serialize_executor(t.executor),
                "session_mode": t.session_mode,
                "max_steps": t.max_steps,
                "evaluate_mode": t.default_evaluate_mode,
                "enabled": t.enabled,
                "run_count": t.run_count,
                "last_run_at": t.last_run_at,
            }
            for t in tasks
        ]
        console.print(_json.dumps(out, indent=2, ensure_ascii=False))
        return

    table = Table(title=f"Tasks in {ws_name}", show_header=True)
    table.add_column("ID", style="dim", no_wrap=True)
    table.add_column("Name", style="cyan", no_wrap=True)
    table.add_column("Pattern")
    table.add_column("Session", no_wrap=True)
    table.add_column("Exec", no_wrap=True)
    table.add_column("Steps", justify="right")
    table.add_column("Eval", justify="center")
    table.add_column("On", justify="center")
    table.add_column("Runs", justify="right")

    for t in tasks:
        table.add_row(
            t.id[:8],
            t.name,
            t.pattern,
            t.session_mode,
            _format_executor(t.executor),
            str(t.max_steps) if t.max_steps else "-",
            _format_evaluate_mode(t.default_evaluate_mode),
            "[green]Y[/green]" if t.enabled else "[red]N[/red]",
            str(t.run_count),
        )
    console.print(table)


@task_app.command("show")
def task_show(
    name: str = typer.Argument(..., help="Task name"),
    workspace: str = typer.Option(
        "", "--workspace", "-w", help="Workspace path or name"
    ),
) -> None:
    """Show task details."""
    from aide.cli.cmd.utils import auto_detect_workspace

    workspace = auto_detect_workspace(workspace)
    _, ws_name, tm = _init_task_manager(workspace, need_executor=False)

    # Find task by name
    tasks = tm.list_tasks()
    task = next((t for t in tasks if t.name == name), None)
    if task is None:
        console.print(f"[red]Task '{name}' not found in workspace '{ws_name}'[/red]")
        raise typer.Exit(1)

    lines = [
        f"[bold cyan]{task.name}[/bold cyan]  [dim]({task.id})[/dim]",
        f"  description:    {task.description or '(none)'}",
        f"  pattern:        {task.pattern}",
        f"  session_mode:   {task.session_mode}",
        f"  executor:       {_format_executor(task.executor)}",
        f"  max_steps:      {task.max_steps or 'unlimited'}",
        f"  context_mode:   {task.context_mode}",
        f"  evaluate_mode:  {task.default_evaluate_mode}",
        f"  enabled:        {task.enabled}",
        f"  cron_expr:      {task.cron_expr or '(none)'}",
        f"  run_count:      {task.run_count}",
        f"  last_run_at:    {task.last_run_at or 'never'}",
        f"  task_dir:       {task.task_dir}",
    ]
    if task.default_evaluate_resources:
        lines.append(f"  eval_res:       {task.default_evaluate_resources}")
    if task.node_evaluate_modes:
        lines.append(f"  node_modes:     {task.node_evaluate_modes}")
    if task.node_evaluate_resources:
        lines.append(f"  node_eval_res:  {task.node_evaluate_resources}")
    if task.node_context:
        lines.append(f"  bindings:       {task.node_context}")

    console.print(Panel("\n".join(lines), title="Task Details"))

    if task.task_md:
        console.print()
        console.print(
            Panel(task.task_md.strip()[:500], title="Task Prompt", border_style="dim")
        )


@task_app.command("run")
def task_run(
    name: Optional[str] = typer.Argument(
        None,
        help=(
            "Task name; defaults to __default__ when omitted. "
            "A single non-task argument is treated as __default__ content."
        ),
    ),
    content: Optional[str] = typer.Argument(
        None, help="Input content / prompt override"
    ),
    workspace: str = typer.Option(
        "", "--workspace", "-w", help="Workspace path or name"
    ),
    executor: Optional[str] = typer.Option(
        None, "--executor", "-e", help="Executor name or provider override"
    ),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="Model override"),
    base_url: Optional[str] = typer.Option(
        None, "--base-url", help="Provider base URL override for this run"
    ),
    api_key: Optional[str] = typer.Option(
        None, "--api-key", help="Provider API key override for this run"
    ),
    provider: Optional[str] = typer.Option(
        None,
        "--provider",
        help="Provider type override for this run (default: openai-compatible)",
    ),
    reasoning_effort: Optional[str] = typer.Option(
        None,
        "--reasoning-effort",
        help="Reasoning effort override (for Codex-compatible executors)",
    ),
    no_wait: bool = typer.Option(False, "--no-wait", help="Fire-and-forget"),
    verbose_count: int = typer.Option(
        0,
        "--verbose",
        "-v",
        count=True,
        help="Verbose output (-v=nodes+tools, -vv=full conversation)",
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Minimal output"),
    sandbox: bool = typer.Option(
        False,
        "--sandbox",
        help="Deprecated: sandbox is worker-only; use `aide worker --sandbox`.",
    ),
    sandbox_image: Optional[str] = typer.Option(
        None,
        "--sandbox-image",
        help="Deprecated: sandbox is worker-only; use `aide worker --sandbox-image`.",
    ),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Save result to file"
    ),
) -> None:
    """Execute a task by name, defaulting to __default__ when omitted."""
    from aide.cli.cmd.utils import auto_detect_workspace

    sandbox_value: str | None = None
    if sandbox_image is not None:
        sandbox_value = sandbox_image
    elif sandbox:
        sandbox_value = ""

    workspace = auto_detect_workspace(workspace)
    if sandbox_value is not None:
        console.print(f"[red]{_TASK_SANDBOX_UNSUPPORTED}[/red]")
        raise typer.Exit(1)
    output = _resolve_output_path(output)

    task_name, task_content = _parse_task_run_request(workspace, name, content)
    runtime_executor_name = executor
    if not (runtime_executor_name or "").strip():
        task_definition = _load_task_definition(workspace, task_name)
        task_executor = getattr(task_definition, "executor", None)
        if task_executor is not None and task_executor.is_named():
            runtime_executor_name = task_executor.name
    with _runtime_provider_scope(
        api_key=api_key,
        base_url=base_url,
        provider=provider,
        model=model,
        executor_name=runtime_executor_name,
    ):
        asyncio.run(
            _task_run(
                workspace,
                task_name,
                task_content,
                model,
                reasoning_effort=reasoning_effort,
                no_wait=no_wait,
                executor_name=executor,
                verbose_count=verbose_count,
                quiet=quiet,
                sandbox=sandbox_value,
                output=output,
            )
        )


async def _task_run(
    workspace_str: str,
    name: str,
    content: str,
    model: str | None,
    *,
    reasoning_effort: str | None,
    executor_name: str | None,
    no_wait: bool,
    verbose_count: int,
    quiet: bool,
    sandbox: str | None,
    output: Path | None,
) -> None:
    if sandbox is not None:
        raise RuntimeError(_TASK_SANDBOX_UNSUPPORTED)

    from aide.cli.cmd._bootstrap import bootstrap_workspace
    from aide.cli.display import AideDisplay, VerboseLevel
    from aide.cli.display.event_adapter import EventDisplayAdapter
    from intent_claw.models.execution import ExecutorSpec
    from intent_claw.task.manager import TaskManager

    task_executor = ExecutorSpec.inherit()
    if not (executor_name or "").strip():
        task = _load_task_definition(workspace_str, name)
        if task is not None:
            task_executor = task.executor

    executor = _build_executor_spec(
        executor_name=executor_name,
        model=model,
        reasoning_effort=reasoning_effort,
        task_executor=task_executor,
    )
    ctx = bootstrap_workspace(workspace_str)

    try:
        if ctx.config.claw.sandbox.enabled:
            raise RuntimeError(
                "claw.sandbox.enabled is worker-only. "
                "Run `aide worker --sandbox` for sandboxed execution, or "
                "disable claw.sandbox.enabled before using `aide task run`.",
            )

        config_root = ctx.workspace_manager.resolve_config_root(ctx.workspace_name)
        data_root = ctx.workspace_manager.resolve_data_root(ctx.workspace_name)
        preflight_tm = TaskManager(
            ctx.gateway,
            workspace_name=ctx.workspace_name,
            config_root=config_root,
            data_root=data_root,
            cron_scheduler=ctx.cron_scheduler,
        )
        preflight_tm.startup()
        task_names = _prepare_task_runtime_assets(ctx, preflight_tm, name)
        task_uses_ioa = "aide/ioa" in set(
            _collect_task_toolset_keys(preflight_tm, task_names)
        )
        ioa_url = _require_ioa_service(ctx, name, task_uses_ioa)

        # Set up real-time display layer (same as pattern run)
        verbose_level = VerboseLevel.from_count(0 if quiet else verbose_count)
        display = AideDisplay(console=console, verbose_level=verbose_level)
        adapter = EventDisplayAdapter(
            display, ctx.event_bus
        )  # noqa: F841 — must stay alive

        await ctx.workspace_manager.ensure_started(ctx.workspace_name)

        tm = TaskManager(
            ctx.gateway,
            workspace_name=ctx.workspace_name,
            config_root=config_root,
            data_root=data_root,
            cron_scheduler=ctx.cron_scheduler,
        )
        tm.startup()

        # Show task info header
        if not quiet:
            display.show_header("Task Runner", f"{name} @ {ctx.workspace_name}")
            if ioa_url:
                console.print(f"[dim]IOA: {ioa_url}[/dim]")

        await _task_run_default(
            ctx,
            tm,
            name,
            content,
            executor,
            display,
            no_wait,
            quiet,
            output,
        )

    except (RuntimeError, ValueError) as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)
    finally:
        await ctx.workspace_manager.stop()
        if ctx.executor:
            try:
                await ctx.executor.disconnect()
            except Exception:
                pass


async def _task_run_default(
    ctx,
    tm,
    name,
    content,
    executor,
    display,
    no_wait,
    quiet,
    output,
):
    """Run task with terminal display and interactive checkpoint review."""
    from aide.cli.interactive.checkpoint import CheckpointReviewTUI
    from intent_claw.models.checkpoint import (
        Checkpoint,
        CheckpointReply,
        CheckpointSubmittedEvent,
        checkpoint_reply_decision,
    )
    from intent_claw.models.execution import ExecutionRequest
    from intent_claw.session.manager import SessionManager
    from intent_core.models.checkpoint_resume import CheckpointResume

    checkpoint_tui = CheckpointReviewTUI()
    last_submitted: Checkpoint | None = None
    session_manager = SessionManager(
        ctx.workspace_manager.resolve_data_root(ctx.workspace_name)
    )

    def _latest_pending_checkpoint(session_id: str) -> Checkpoint | None:
        session = session_manager.load(session_id)
        if session is None:
            return None
        for cp in reversed(session.checkpoints):
            if not cp.human_feedback:
                return cp
        return None

    def _session_requires_hitl_review(session_id: str) -> bool:
        session = session_manager.load(session_id)
        if session is None or session.completed:
            return False
        return any(not cp.human_feedback for cp in session.checkpoints)

    def _on_event(event):
        nonlocal last_submitted
        if isinstance(event, CheckpointSubmittedEvent):
            last_submitted = event.checkpoint.model_copy(deep=True)

    ctx.event_bus.subscribe_all(_on_event)

    try:
        # Initial run
        result = await tm.run_by_name(
            name,
            source_data=content,
            executor=executor,
            trigger="cli",
            wait=not no_wait,
        )
        session_id = result["session_id"]

        # Interactive checkpoint loop
        while not no_wait and _session_requires_hitl_review(session_id):
            pending = last_submitted or _latest_pending_checkpoint(session_id)
            last_submitted = None
            if pending is None:
                break

            reply_json = checkpoint_tui.prompt_json(
                kind=pending.kind or "checkpoint",
                title=pending.title,
                content=pending.content,
                options=pending.options or None,
            )
            reply = CheckpointReply.parse_reply(reply_json)

            resume_request = ExecutionRequest(
                source="cli",
                ingress_kind="channel",
                channel="task",
                session_id=session_id,
                content=reply_json,
                task_id=result.get("task_id", ""),
                executor=executor,
                checkpoint_resume=CheckpointResume(
                    entity_id=pending.entity_id,
                    decision=checkpoint_reply_decision(reply),
                ),
                metadata={
                    "resume_from_session": session_id,
                },
            )
            await ctx.gateway.deliver(
                resume_request, workspace=ctx.workspace_name, wait=True
            )

        if not no_wait:
            try:
                await ctx.event_bus.flush(timeout=10.0)
            except Exception as exc:
                log.warning("Failed to flush CLI task events before shutdown: %s", exc)

        if not quiet:
            console.print()
            console.print("[green]Task executed[/green]")
        console.print(f"  task_id:    {result['task_id']}")
        console.print(f"  task_name:  {result['task_name']}")
        console.print(f"  session_id: {session_id}")

        if output:
            _write_task_result(output, result)
            console.print(f"  output:     {output}")

    finally:
        ctx.event_bus.unsubscribe_all(_on_event)


@task_app.command("create")
def task_create(
    name: str = typer.Argument(..., help="Task name"),
    workspace: str = typer.Option(
        "", "--workspace", "-w", help="Workspace path or name"
    ),
    pattern: str = typer.Option("ralphloop", "--pattern", "-p", help="Pattern name"),
    description: str = typer.Option("", "--description", "-d", help="Task description"),
    executor: str = typer.Option(
        "", "--executor", "-e", help="Default executor for this task"
    ),
    model: Optional[str] = typer.Option(
        None, "--model", "-m", help="Executor model override"
    ),
    reasoning_effort: Optional[str] = typer.Option(
        None, "--reasoning-effort", help="Executor reasoning effort override"
    ),
    session_mode: str = typer.Option(
        "new", "--session-mode", help="new|persistent|rolling"
    ),
    max_steps: int = typer.Option(
        0, "--max-steps", help="Max execution steps (0=unlimited)"
    ),
    evaluate_mode: Optional[str] = typer.Option(
        None, "--evaluate-mode", help="Default evaluate mode: autoapprove|hitl"
    ),
    cron_expr: str = typer.Option("", "--cron", help="Cron expression (five-field)"),
) -> None:
    """Create a new task."""
    from aide.cli.cmd.utils import auto_detect_workspace
    from intent_claw.models.task import TaskCreate as TC

    workspace = auto_detect_workspace(workspace)
    _, ws_name, tm = _init_task_manager(workspace, need_executor=False)
    default_evaluate_mode = _parse_evaluate_mode(
        evaluate_mode=evaluate_mode,
        default="hitl",
    )

    data = TC(
        name=name,
        description=description,
        executor=_build_executor_spec(
            executor_name=executor,
            model=model,
            reasoning_effort=reasoning_effort,
        ),
        pattern=pattern,
        session_mode=session_mode,
        max_steps=max_steps,
        default_evaluate_mode=default_evaluate_mode,
        cron_expr=cron_expr,
    )
    try:
        record = tm.create(data)
        console.print(f"[green]Created task '{record.name}' ({record.id})[/green]")
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)


@task_app.command("update")
def task_update(
    name: str = typer.Argument(..., help="Task name"),
    workspace: str = typer.Option(
        "", "--workspace", "-w", help="Workspace path or name"
    ),
    pattern: Optional[str] = typer.Option(None, "--pattern", "-p"),
    description: Optional[str] = typer.Option(None, "--description", "-d"),
    executor: Optional[str] = typer.Option(None, "--executor", "-e"),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
    reasoning_effort: Optional[str] = typer.Option(None, "--reasoning-effort"),
    session_mode: Optional[str] = typer.Option(None, "--session-mode"),
    max_steps: Optional[int] = typer.Option(None, "--max-steps"),
    evaluate_mode: Optional[str] = typer.Option(None, "--evaluate-mode"),
    cron_expr: Optional[str] = typer.Option(None, "--cron"),
    enabled: Optional[bool] = typer.Option(None, "--enabled"),
) -> None:
    """Update task configuration."""
    from aide.cli.cmd.utils import auto_detect_workspace
    from intent_claw.models.task import TaskUpdate as TU

    workspace = auto_detect_workspace(workspace)
    _, ws_name, tm = _init_task_manager(workspace, need_executor=False)

    task = tm.get_by_name(name)
    if task is None:
        console.print(f"[red]Task '{name}' not found[/red]")
        raise typer.Exit(1)

    fields = {}
    if pattern is not None:
        fields["pattern"] = pattern
    if description is not None:
        fields["description"] = description
    if executor is not None or model is not None or reasoning_effort is not None:
        fields["executor"] = _build_executor_spec(
            executor_name=executor,
            model=model,
            reasoning_effort=reasoning_effort,
        )
    if session_mode is not None:
        fields["session_mode"] = session_mode
    if max_steps is not None:
        fields["max_steps"] = max_steps
    resolved_mode = _parse_evaluate_mode(
        evaluate_mode=evaluate_mode,
        default=None,
    )
    if resolved_mode is not None:
        fields["default_evaluate_mode"] = resolved_mode
    if cron_expr is not None:
        fields["cron_expr"] = cron_expr
    if enabled is not None:
        fields["enabled"] = enabled

    if not fields:
        console.print("[dim]No changes specified.[/dim]")
        return

    updated = tm.update(task.id, TU(**fields))
    if updated:
        console.print(f"[green]Updated task '{name}'[/green]")
    else:
        console.print(f"[red]Failed to update task '{name}'[/red]")


@task_app.command("delete")
def task_delete(
    name: str = typer.Argument(..., help="Task name"),
    workspace: str = typer.Option(
        "", "--workspace", "-w", help="Workspace path or name"
    ),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
) -> None:
    """Delete a task."""
    from aide.cli.cmd.utils import auto_detect_workspace

    workspace = auto_detect_workspace(workspace)
    _, ws_name, tm = _init_task_manager(workspace, need_executor=False)

    task = tm.get_by_name(name)
    if task is None:
        console.print(f"[red]Task '{name}' not found[/red]")
        raise typer.Exit(1)

    if not force:
        confirm = typer.confirm(f"Delete task '{name}'?")
        if not confirm:
            return

    if tm.delete(task.id):
        console.print(f"[green]Deleted task '{name}'[/green]")
    else:
        console.print(f"[red]Failed to delete task '{name}'[/red]")


@task_app.command("enable")
def task_enable(
    name: str = typer.Argument(..., help="Task name"),
    workspace: str = typer.Option(
        "", "--workspace", "-w", help="Workspace path or name"
    ),
) -> None:
    """Enable a task."""
    from aide.cli.cmd.utils import auto_detect_workspace

    workspace = auto_detect_workspace(workspace)
    _, ws_name, tm = _init_task_manager(workspace, need_executor=False)

    task = tm.get_by_name(name)
    if task is None:
        console.print(f"[red]Task '{name}' not found[/red]")
        raise typer.Exit(1)

    tm.enable(task.id)
    console.print(f"[green]Enabled task '{name}'[/green]")


@task_app.command("disable")
def task_disable(
    name: str = typer.Argument(..., help="Task name"),
    workspace: str = typer.Option(
        "", "--workspace", "-w", help="Workspace path or name"
    ),
) -> None:
    """Disable a task."""
    from aide.cli.cmd.utils import auto_detect_workspace

    workspace = auto_detect_workspace(workspace)
    _, ws_name, tm = _init_task_manager(workspace, need_executor=False)

    task = tm.get_by_name(name)
    if task is None:
        console.print(f"[red]Task '{name}' not found[/red]")
        raise typer.Exit(1)

    tm.disable(task.id)
    console.print(f"[green]Disabled task '{name}'[/green]")


@task_app.command("sessions")
def task_sessions(
    name: str = typer.Argument(..., help="Task name"),
    workspace: str = typer.Option(
        "", "--workspace", "-w", help="Workspace path or name"
    ),
    limit: int = typer.Option(10, "--limit", "-n", help="Max entries"),
) -> None:
    """List sessions (execution instances) for a task."""
    from aide.cli.cmd.utils import auto_detect_workspace

    workspace = auto_detect_workspace(workspace)
    _, ws_name, tm = _init_task_manager(workspace, need_executor=False)

    task = tm.get_by_name(name)
    if task is None:
        console.print(f"[red]Task '{name}' not found[/red]")
        raise typer.Exit(1)

    try:
        from aide.cli.cmd.utils import resolve_workspace_data_root
        from intent_claw.session.index import SessionIndexStore

        ws_path = resolve_workspace_data_root(workspace)
        rows = SessionIndexStore(ws_path).list_task_sessions(task.id)[:limit]

        if not rows:
            console.print(f"[dim]No execution history for '{name}'[/dim]")
            return

        table = Table(title=f"History: {name}", show_header=True)
        table.add_column("Session", style="cyan", no_wrap=True)
        table.add_column("Trigger")
        table.add_column("Created", style="dim")
        table.add_column("Status")
        table.add_column("Result")

        for r in rows:
            table.add_row(
                r.session_id[:40],
                r.source,
                r.created_at[:19] if r.created_at else "",
                r.status,
                r.result[:80] if r.result else "",
            )
        console.print(table)

    except Exception as e:
        console.print(f"[red]Error loading history: {e}[/red]")
        raise typer.Exit(1)


@task_app.command("import")
def task_import(
    path: Optional[str] = typer.Argument(
        None, help="Path to TASK.md file (or directory with tasks/)"
    ),
    workspace: str = typer.Option(
        "", "--workspace", "-w", help="Workspace path or name"
    ),
) -> None:
    """Import a TASK.md file into the workspace canonical tasks directory."""
    if path is None:
        console.print(
            "[red]TASK.md path is required. Use `aide reindex` to rebuild derived indexes.[/red]"
        )
        raise typer.Exit(1)

    from aide.cli.cmd.utils import auto_detect_workspace
    from intent_claw.task.loader import parse_task_file

    workspace = auto_detect_workspace(workspace)
    _, ws_name, tm = _init_task_manager(workspace, need_executor=False)

    p = Path(path).resolve()
    if p.is_file() and p.name.upper() == "TASK.MD":
        data = parse_task_file(p)
        record = tm.create(data)
        console.print(f"[green]Imported task '{record.name}' ({record.id})[/green]")
    elif p.is_dir():
        task_file = p / "TASK.md"
        if task_file.exists():
            data = parse_task_file(task_file)
            record = tm.create(data)
            console.print(f"[green]Imported task '{record.name}' ({record.id})[/green]")
        else:
            console.print(f"[red]No TASK.md found in {p}[/red]")
            raise typer.Exit(1)
    else:
        console.print(f"[red]Invalid path: {p}[/red]")
        raise typer.Exit(1)
