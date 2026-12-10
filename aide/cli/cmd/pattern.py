"""aide pattern — Pattern workflow subcommands.

Aggregates run/lint/test/review under a single `aide pattern` group.
"""

from pathlib import Path
from typing import Optional
import logging

import typer
from intent_config.paths import AIDE_WORKSPACE_DIRNAME

from aide.cli.cmd import (
    run_command,
    lint_command,
    review_command,
    replay_snapshot,
    test_command,
)

pattern_app = typer.Typer(name="pattern", help="Pattern workflow management")


def _configure_debug_logging(enabled: bool) -> None:
    if not enabled:
        return
    root_logger = logging.getLogger()
    if root_logger.handlers:
        root_logger.setLevel(logging.DEBUG)
        return
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


@pattern_app.command("list")
def pattern_list(
    workspace: str = typer.Option("", "--workspace", "-w", help="Workspace name or path"),
) -> None:
    """List available patterns in the workspace."""
    from rich.console import Console
    from rich.table import Table

    # Resolve workspace config root
    from aide.cli.cmd.utils import auto_detect_workspace
    ws = auto_detect_workspace(workspace)
    ws_path = Path(ws).expanduser().resolve()
    config_root = ws_path / AIDE_WORKSPACE_DIRNAME if (ws_path / AIDE_WORKSPACE_DIRNAME).exists() else ws_path

    from intent_claw.patterns.loader import PatternLoader
    loader = PatternLoader(config_root)
    loader.discover()
    patterns = loader.list_patterns()

    console = Console()
    if not patterns:
        console.print("[dim]No patterns found.[/dim]")
        return

    table = Table(title="Patterns", show_header=True)
    table.add_column("Name", style="cyan", no_wrap=True)
    table.add_column("Description")
    table.add_column("Path", style="dim")

    for p in patterns:
        table.add_row(p.name, p.description, str(p.path))

    console.print(table)


@pattern_app.command("run")
def pattern_run(
    ctx: typer.Context,
    graph_file: Path = typer.Argument(..., help="Pattern 定义文件路径(YAML格式)"),
    task_description: Optional[str] = typer.Argument(None, help="自然语言任务描述"),
    model: Optional[str] = typer.Option(
        None, "--model", "-m", help="AI模型名称（不指定则使用配置文件中的值）"
    ),
    agent_type: Optional[str] = typer.Option(
        None, "--agent-type", "-a", help="Agent类型（不指定则使用配置文件中的值）"
    ),
    verbose_count: int = typer.Option(
        0, "--verbose", "-v", count=True, help="详细输出级别 (-v=详细, -vv=极详细包括对话)"
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="安静模式"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="输出文件路径"),
    context_file: Optional[Path] = typer.Option(
        None, "--context-file", help="Context持久化文件路径(.jsonl)"
    ),
    log_file: Optional[Path] = typer.Option(None, "--log-file", help="详细日志文件路径"),
    resume: bool = typer.Option(False, "--resume", help="从checkpoint恢复执行"),
    interactive: bool = typer.Option(False, "--interactive", "-i", help="交互式执行模式"),
    debug: bool = typer.Option(False, "--debug", help="启用事件总线调试日志"),
):
    """执行 Pattern 图"""
    debug = debug or (bool(ctx.obj.get("debug")) if ctx.obj else False)
    _configure_debug_logging(debug)
    run_command(
        graph_file=graph_file,
        task_description=task_description,
        model=model,
        agent_type=agent_type,
        verbose_count=verbose_count,
        quiet=quiet,
        output=output,
        context_file=context_file,
        log_file=log_file,
        resume=resume,
        interactive=interactive,
        debug=debug,
    )


@pattern_app.command("lint")
def pattern_lint(
    ctx: typer.Context,
    graph_file: Path = typer.Argument(..., help="Pattern 定义文件路径(YAML格式)"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="显示详细信息"),
    graph: bool = typer.Option(False, "--graph", "-g", help="生成 Mermaid 可视化图"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="输出文件路径（配合 --graph 使用）"),
    debug: bool = typer.Option(False, "--debug", help="启用事件总线调试日志"),
):
    """校验 Pattern 定义的合法性"""
    _configure_debug_logging(debug)
    lint_command(graph_file=graph_file, verbose=verbose, mermaid=graph, output=output)


@pattern_app.command("test")
def pattern_test(
    ctx: typer.Context,
    history_file: Path = typer.Argument(..., help="执行历史文件路径(.jsonl格式)"),
    step: str = typer.Argument(..., help="要重新执行的节点ID或名称"),
    pattern: Optional[Path] = typer.Option(
        None, "--pattern", help="Pattern YAML 覆盖（默认从 history 中提取）"
    ),
    model: Optional[str] = typer.Option(
        None, "--model", "-m", help="AI模型名称（不指定则使用配置文件中的值）"
    ),
    agent_type: Optional[str] = typer.Option(
        None, "--agent-type", "-a", help="Agent类型（不指定则使用配置文件中的值）"
    ),
    verbose_count: int = typer.Option(
        0, "--verbose", "-v", count=True, help="详细输出级别 (-v=详细, -vv=极详细包括对话)"
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="安静模式"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="输出文件路径"),
    context_file: Optional[Path] = typer.Option(
        None, "--context-file", help="Context持久化文件路径(.jsonl)"
    ),
    debug: bool = typer.Option(False, "--debug", help="启用事件总线调试日志"),
):
    """基于执行历史的单步重放"""
    debug = debug or (bool(ctx.obj.get("debug")) if ctx.obj else False)
    _configure_debug_logging(debug)
    test_command(
        history_file=history_file,
        step=step,
        apg_file=pattern,
        model=model,
        agent_type=agent_type,
        verbose_count=verbose_count,
        quiet=quiet,
        output=output,
        context_file=context_file,
        debug=debug,
    )


@pattern_app.command("review")
def pattern_review(
    ctx: typer.Context,
    context_file: Path = typer.Argument(..., help="Context/Snapshot 文件路径(.jsonl格式)"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="输出文件路径"),
    format: str = typer.Option("text", "--format", "-f", help="输出格式: text, json"),
    replay: bool = typer.Option(False, "--replay", help="流式回放模式（重建执行过程）"),
    verbose_count: int = typer.Option(
        0, "--verbose", "-v", count=True, help="详细输出级别（配合 --replay）"
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="安静模式（配合 --replay）"),
    debug: bool = typer.Option(False, "--debug", help="启用事件总线调试日志"),
):
    """查看执行历史"""
    _configure_debug_logging(debug)
    if replay:
        replay_snapshot(
            snapshot=context_file,
            output=output,
            format=format,
            verbose_count=verbose_count,
            quiet=quiet,
        )
    else:
        review_command(
            context_file=context_file,
            output=output,
            format=format,
        )
