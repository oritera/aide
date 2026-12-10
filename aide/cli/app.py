"""
Aide CLI tool

Default commands:
  aide "prompt"  - Execute natural language prompt (intent-lang)

Sub-commands:
1. pattern run - Execute Pattern (based on pydantic-graph FSM)
2. pattern lint - Validate Pattern definition + visualize (--graph)
3. pattern test - Single-step replay based on execution history
4. pattern review - View execution history / replay
5. config - Configuration management
6. mtp - MTP infrastructure management
7. skill - Skill management
8. status - System status overview
9. session - Session management (list, show, delete, export)
10. connector - Connector management (list, run, jobs, results)
11. cron - Scheduled task management (list, add, remove, show)
12. workspace - Workspace management and single-workspace runtime
13. reindex - Rebuild derived session/task indexes from canonical workspace files
14. ioa - IOA protocol service
"""

from pathlib import Path
from typing import Optional
import logging

import typer
from rich.console import Console

from aide.cli.cmd.chat import chat_command
from aide.cli.cmd.gateway import gateway_command

from aide.cli.cmd.worker import worker_command
from aide.cli.cmd.config import config_command
from aide.cli.cmd.status import status_command
from aide.cli.cmd.reindex import reindex_command
from aide.cli.cmd.pattern import pattern_app
from aide.cli.cmd.skill import skill_app
from aide.cli.cmd.session import session_app
from aide.cli.cmd.connector import connector_app
from aide.cli.cmd.channel import channel_app
from aide.cli.cmd.cron import cron_app
from aide.cli.cmd.ioa import ioa_app
from aide.cli.cmd.task import task_app
from aide.cli.cmd.memory import memory_app
from aide.cli.cmd.workspace import workspace_app
from mtp.cli.app import app as mtp_app


def _get_default_gateway_host() -> str:
    from intent_config import ConfigManager
    return ConfigManager().config.claw.gateway.host


def _get_default_gateway_port() -> int:
    from intent_config import ConfigManager
    return ConfigManager().config.claw.gateway.port


app = typer.Typer(
    name="aide",
    help=(
        "Aide CLI - AI-native intent execution.\n\n"
        "Use subcommands (pattern, skill, config, chat, gateway, worker, "
        "status, session, connector, channel, cron, ioa, workspace, reindex) for workflows."
    ),
    add_completion=False,
)
app.add_typer(mtp_app, name="mtp")
app.add_typer(pattern_app, name="pattern")
app.add_typer(skill_app, name="skill")
app.add_typer(session_app, name="session")
app.add_typer(connector_app, name="connector")
app.add_typer(channel_app, name="channel")
app.add_typer(cron_app, name="cron")
app.add_typer(ioa_app, name="ioa")
app.add_typer(workspace_app, name="workspace")
app.add_typer(task_app, name="task")
app.add_typer(memory_app, name="memory")


def _configure_debug_logging(enabled: bool) -> None:
    if not enabled:
        return
    root_logger = logging.getLogger()
    if root_logger.handlers:
        root_logger.setLevel(logging.DEBUG)
        return
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )


@app.callback()
def main_callback(
    ctx: typer.Context,
    debug: bool = typer.Option(False, "--debug", help="Enable event bus debug logging"),
):
    """Aide CLI — AI-native intent execution."""
    ctx.obj = ctx.obj or {}
    ctx.obj["debug"] = debug
    _configure_debug_logging(debug)


@app.command()
def config(
    ctx: typer.Context,
    show: bool = typer.Option(False, "--show", "-s", help="Show current config"),
    init: bool = typer.Option(False, "--init", help="Initialize config file"),
    path: Optional[Path] = typer.Option(None, "--path", "-p", help="Config file path"),
    set_: Optional[str] = typer.Option(None, "--set", help="Set config value (key=value)"),
    debug: bool = typer.Option(False, "--debug", help="Enable event bus debug logging"),
):
    """Configuration management."""
    _configure_debug_logging(debug)
    config_command(show=show, init=init, path=path, set_=set_)


@app.command()
def chat(
    workspace: str = typer.Option(
        "", "--workspace", "-w",
        help="Workspace directory (auto-detected from CWD)",
    ),
    executor: str = typer.Option(
        None, "--executor", "-e",
        help="Executor name from aide.yaml (defaults to providers.default)",
    ),
    intent: bool = typer.Option(
        False, "--intent", help="Use intent-lang goal-driven loop instead of chat",
    ),
    session: Optional[str] = typer.Option(
        None, "--session", "-s",
        help="Resume from session ID (e.g. avd:CVE-2024-3094)",
    ),
    jsonl: Optional[str] = typer.Option(
        None, "--jsonl", "-j",
        help="Resume from JSONL file (debug)",
    ),
    message: Optional[str] = typer.Option(
        None, "--message", "-M",
        help="One-shot mode: process this message and exit",
    ),
    message_file: Optional[str] = typer.Option(
        None, "--message-file",
        help="One-shot mode: read message from file",
    ),
    output: Optional[str] = typer.Option(
        None, "--output", "-o",
        help="Write result to file instead of stdout (one-shot mode)",
    ),
) -> None:
    """Start interactive chat. Use --message or --message-file for one-shot mode."""
    chat_command(
        workspace, executor, intent=intent, session=session, jsonl=jsonl,
        message=message, message_file=message_file, output=output,
    )


@app.command()
def gateway(
    workspace: str = typer.Option(
        "", "--workspace", "-w",
        help="Workspace directory (auto-detected from CWD)",
    ),
    host: str = typer.Option(
        _get_default_gateway_host(), "--host", help="Bind host",
    ),
    port: int = typer.Option(
        _get_default_gateway_port(), "--port", "-p", help="Bind port",
    ),
) -> None:
    """Start the global multi-workspace gateway with FastAPI + cron."""
    gateway_command(workspace, host, port)


@app.command()
def reindex(
    workspace: str = typer.Option(
        "", "--workspace", "-w",
        help="Workspace directory (auto-detected from CWD)",
    ),
) -> None:
    """Rebuild derived session and task indexes from canonical workspace files."""
    reindex_command(workspace)


@app.command()
def worker(
    workspace_arg: Optional[str] = typer.Argument(
        None,
        help="Workspace directory (optional positional form)",
    ),
    workspace: str = typer.Option(
        "", "--workspace", "-w",
        help="Workspace directory (auto-detected from CWD)",
    ),
    thread: int = typer.Option(
        5, "--thread", "-t", help="Max concurrent task executions",
    ),
    message: str = typer.Option(
        "", "--message", "-m", help="Prompt for the coordinator AI to dispatch",
    ),
    host: str = typer.Option(
        "", "--host", help="Bind host for the worker API (omit to skip HTTP server)",
    ),
    port: int = typer.Option(
        0, "--port", "-p", help="Bind port for the worker API (omit to skip HTTP server)",
    ),
    sandbox: bool = typer.Option(
        False,
        "--sandbox",
        help="Run the full worker inside Docker sandbox",
    ),
    sandbox_image: Optional[str] = typer.Option(
        None,
        "--sandbox-image",
        help="Sandbox preset (e.g. 'kali') or Docker base image. Implies --sandbox.",
    ),
    gateway_url: str = typer.Option(
        "",
        "--gateway", "-g",
        help="Gateway URL to connect to (e.g. http://gateway:8000). Worker registers with gateway and receives tasks via WebSocket.",
    ),
    workspace_name: str = typer.Option(
        "",
        "--workspace-name",
        help="Internal: registered workspace name when running inside a sandbox worker.",
        hidden=True,
    ),
) -> None:
    """Start a task worker that executes queued tasks concurrently."""
    from aide.cli.cmd._workspace import auto_detect_workspace
    workspace = auto_detect_workspace(workspace or workspace_arg or "")
    sandbox_value: str | None = None
    if sandbox_image is not None:
        sandbox_value = sandbox_image
    elif sandbox:
        sandbox_value = ""
    worker_command(
        workspace,
        max_threads=thread,
        message=message,
        host=host,
        port=port,
        sandbox=sandbox_value,
        workspace_name=workspace_name,
        gateway=gateway_url,
    )


@app.command()
def status(
    workspace: str = typer.Option(
        "", "--workspace", "-w",
        help="Workspace directory (auto-detected from CWD)",
    ),
) -> None:
    """Show Aide system status: config, provider, channels, workspace."""
    status_command(workspace)


def main():
    """Main entry point."""
    import sys, os
    # Force UTF-8 on Windows to avoid GBK encoding errors with CJK content
    if sys.platform == "win32" and os.environ.get("PYTHONIOENCODING") is None:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    from dotenv import load_dotenv
    load_dotenv()
    app()


if __name__ == "__main__":
    main()
