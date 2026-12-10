"""aide session — Session management subcommands.

- list   — list sessions in workspace
- show   — show session message history
- delete — delete a session
- export — export session to markdown
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

session_app = typer.Typer(name="session", help="Session management")

console = Console()


def _resolve_ws(workspace: str | None) -> Path:
    from aide.cli.cmd.utils import auto_detect_workspace, resolve_workspace_data_root

    ws = resolve_workspace_data_root(auto_detect_workspace(workspace or ""))
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def rebuild_session_index(workspace: str | None):
    from intent_claw.session.index import SessionIndexStore
    from intent_claw.session.manager import SessionManager

    ws = _resolve_ws(workspace)
    return SessionIndexStore(ws).reindex_from_manager(SessionManager(ws))


@session_app.command("list")
def session_list(
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    channel: Optional[str] = typer.Option(
        None, "--channel", "-c", help="Filter by channel"
    ),
    source: Optional[str] = typer.Option(
        None, "--source", help="Filter by source (chat, connector)"
    ),
    limit: int = typer.Option(50, "--limit", "-n", help="Max rows"),
) -> None:
    """List sessions in the workspace."""
    from intent_claw.session.index import SessionIndexStore

    ws = _resolve_ws(workspace)
    rows = SessionIndexStore(ws).list_sessions(
        channel=channel or "",
        source=source or "",
        limit=limit,
    )

    if not rows:
        console.print(
            "[dim]No indexed sessions found. Run `aide reindex` if canonical session files exist.[/dim]"
        )
        return

    table = Table(title="Sessions", show_header=True)
    table.add_column("Session ID", style="cyan", no_wrap=True)
    table.add_column("Channel", style="yellow")
    table.add_column("Trigger")
    table.add_column("Created At", style="dim")
    table.add_column("Updated At", style="dim")
    table.add_column("Status")
    table.add_column("Result")

    for r in rows:
        table.add_row(
            r.session_id,
            r.channel,
            r.source,
            r.created_at,
            r.updated_at,
            r.status,
            r.result[:80] if r.result else "",
        )

    console.print(table)


@session_app.command("show")
def session_show(
    session_id: str = typer.Argument(..., help="Session ID"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    events: bool = typer.Option(
        False, "--events", "-e", help="Include agent events from DB"
    ),
) -> None:
    """Show session message history."""
    from intent_claw.session.manager import SessionManager

    ws = _resolve_ws(workspace)
    sm = SessionManager(ws)
    session = sm.load(session_id)

    if session is None:
        console.print(f"[red]Session '{session_id}' not found.[/red]")
        raise typer.Exit(1)

    console.print(f"[bold cyan]Session: {session.id}[/bold cyan]")
    console.print(f"  Created: {session.created_at}")
    console.print(f"  Messages: {len(session.messages)}")
    console.print()

    for msg in session.messages:
        role = msg.get("role", "?")
        content = msg.get("content", "")
        if role == "user":
            console.print(f"[bold green][user][/bold green] {content}")
        elif role == "assistant":
            console.print(f"[bold blue][assistant][/bold blue] {content}")
        elif role == "system":
            console.print(f"[bold yellow][system][/bold yellow] {content}")
        else:
            console.print(f"[dim][{role}][/dim] {content}")

    if events:
        console.print()
        console.print(
            "[dim]Event tracing now lives in the same canonical session JSONL file.[/dim]"
        )


@session_app.command("delete")
def session_delete(
    session_id: str = typer.Argument(..., help="Session ID"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
) -> None:
    """Delete a session (canonical JSONL + derived DB index row)."""
    from intent_claw.session.index import SessionIndexStore
    from intent_claw.session.manager import SessionManager

    ws = _resolve_ws(workspace)
    sm = SessionManager(ws)
    index = SessionIndexStore(ws)

    if not force:
        confirm = typer.confirm(f"Delete session '{session_id}'?")
        if not confirm:
            console.print("[dim]Cancelled.[/dim]")
            return

    deleted_jsonl = sm.delete(session_id)
    deleted_index = index.delete_session(session_id)

    if deleted_jsonl or deleted_index:
        console.print(f"[green]Deleted session: {session_id}[/green]")
    else:
        console.print(f"[red]Session '{session_id}' not found.[/red]")
        raise typer.Exit(1)


@session_app.command("resume")
def session_resume(
    session_id: str = typer.Argument(..., help="Session ID to resume"),
    content: Optional[str] = typer.Argument(None, help="Message to resume with"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="Model override"),
    verbose: int = typer.Option(0, "--verbose", "-v", count=True),
    quiet: bool = typer.Option(False, "--quiet", "-q"),
) -> None:
    """Resume a previously interrupted session."""
    import asyncio

    asyncio.run(
        _session_resume(
            session_id,
            content or "Continue.",
            workspace,
            model,
            verbose,
            quiet,
        )
    )


async def _session_resume(
    session_id: str,
    content: str,
    workspace: str | None,
    model: str | None,
    verbose: int,
    quiet: bool,
) -> None:
    import sys

    from aide.cli.cmd._bootstrap import bootstrap_workspace
    from aide.cli.display import AideDisplay, VerboseLevel
    from aide.cli.display.event_adapter import EventDisplayAdapter
    from intent_claw.models.execution import ExecutionRequest

    ws = _resolve_ws(workspace)
    ctx = bootstrap_workspace(str(ws), model)
    out = Console(file=sys.__stdout__)

    verbose_level = VerboseLevel.from_count(0 if quiet else verbose)
    display = AideDisplay(console=out, verbose_level=verbose_level)
    adapter = EventDisplayAdapter(display, ctx.event_bus)  # noqa: F841

    try:
        await ctx.workspace_manager.ensure_started(ctx.workspace_name)

        if not quiet:
            display.show_header("Session Resume", session_id)

        # Parse session_id to extract channel and thread
        if ":" in session_id:
            channel, _, thread = session_id.partition(":")
        else:
            channel, thread = "task", session_id

        request = ExecutionRequest(
            source="cli-resume",
            channel=channel,
            session_id=thread,
            content=content,
            metadata={
                "trigger": "cli-resume",
                "resume_from_session": session_id,
            },
        )
        await ctx.gateway.deliver(request, workspace=ctx.workspace_name, wait=True)

        out.print()
        out.print(f"[green]Session resumed[/green]")
        out.print(f"  session_id: {session_id}")

    except Exception as e:
        out.print(f"[red]{e}[/red]")
        import typer as _typer

        raise _typer.Exit(1)
    finally:
        await ctx.workspace_manager.stop()
        if ctx.executor:
            try:
                await ctx.executor.disconnect()
            except Exception:
                pass


@session_app.command("watch")
def session_watch(
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    filter: str = typer.Option(
        "node,tool,error",
        "--filter",
        "-f",
        help="Event groups: node,tool,error,llm,all (comma-separated)",
    ),
    verbose: int = typer.Option(
        0,
        "--verbose",
        "-v",
        count=True,
        help="Verbosity: -v=show args, -vv=show full output",
    ),
    tail: int = typer.Option(
        0, "--tail", "-n", help="Show last N events before following (0=live only)"
    ),
    no_follow: bool = typer.Option(
        False, "--no-follow", help="Print existing events and exit"
    ),
) -> None:
    """Watch live events from the latest running session.

    Tails the session JSONL file and displays filtered events in real-time.
    Run in a separate terminal while a task is executing.

    Verbosity levels:
      (default)  — one-line summary per event
      -v         — show tool args / code snippet (multi-line)
      -vv        — show full tool output and LLM content

    Filter groups:
      node  — NodeStartEvent, ExecutionStartEvent/CompleteEvent, NodeApprovalEvent
      tool  — ToolCallPartEvent, ToolReturnPartEvent
      error — ErrorEvent, PanicEvent, RaiseEvent
      llm   — ConversationTurnCompleteEvent (token usage)
      all   — every event
    """
    import sys
    import time
    from pathlib import Path

    from rich.console import Console as _Console

    out = _Console(file=sys.__stdout__, highlight=False)

    ws = _resolve_ws(workspace)
    sessions_dir = ws / "sessions"
    if not sessions_dir.exists():
        out.print("[red]No sessions directory found.[/red]")
        raise typer.Exit(1)

    # Find the most recently modified JSONL file
    jsonl_files = sorted(sessions_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    if not jsonl_files:
        out.print("[red]No session files found. Start a task first.[/red]")
        raise typer.Exit(1)

    path = jsonl_files[-1]
    out.print(f"[dim]Watching: {path.name}[/dim]")
    out.print(f"[dim]Filter:   {filter}[/dim]")
    out.print()

    # Build event type filter set
    groups = {g.strip().lower() for g in filter.split(",")}
    allowed: set[str] = set()
    if "all" in groups:
        allowed = {"*"}
    else:
        if "node" in groups:
            allowed |= {
                "NodeStartEvent",
                "ExecutionStartEvent",
                "ExecutionCompleteEvent",
                "NodeApprovalEvent",
                "IntentNodeStartEvent",
            }
        if "tool" in groups:
            allowed |= {"ToolCallPartEvent", "ToolReturnPartEvent"}
        if "error" in groups:
            allowed |= {"ErrorEvent", "PanicEvent", "RaiseEvent"}
        if "llm" in groups:
            allowed |= {"ConversationTurnCompleteEvent", "ModelRequestEvent"}

    def _should_show(event_type: str) -> bool:
        return "*" in allowed or event_type in allowed

    def _strip_ansi(s: str) -> str:
        """Remove ANSI escape codes."""
        import re

        return re.sub(r"\x1b\[[0-9;]*m", "", s)

    def _summarize_code(code: str) -> str:
        """Extract a short summary from Python code."""
        code = code.strip()
        lines = code.splitlines()
        # Find the first "interesting" line (skip imports, blank lines)
        for line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith(("import ", "from ", "#")):
                # Truncate long lines
                return stripped[:60] + ("…" if len(stripped) > 60 else "")
        # Fallback: first non-empty line
        for line in lines:
            if line.strip():
                return line.strip()[:60]
        return code[:60]

    def _summarize_tool_result(content: str) -> str:
        """Extract a short summary from tool output."""
        content = _strip_ansi(content).strip()
        # If it looks like JSON, try to extract key info
        if content.startswith("{") or content.startswith("["):
            try:
                obj = json.loads(content)
                if isinstance(obj, dict):
                    keys = list(obj.keys())[:4]
                    return "{" + ", ".join(keys) + ("…" if len(obj) > 4 else "") + "}"
                if isinstance(obj, list):
                    return f"[{len(obj)} items]"
            except Exception:
                pass
        # If it starts with "Out[N]:", strip that prefix
        if content.startswith("Out["):
            content = content.split(":", 1)[-1].strip()
        # Strip stdout wrapper
        if content.startswith("{'stdout':"):
            try:
                obj = eval(content)  # noqa: S307
                content = _strip_ansi(str(obj.get("stdout", content)))
            except Exception:
                pass
        # Take first meaningful line
        for line in content.splitlines():
            line = line.strip()
            if line and not line.startswith("-"):
                return line[:80] + ("…" if len(line) > 80 else "")
        return content[:80]

    def _format(evt: dict) -> str | None:
        etype = evt.get("event_type", "")
        if not _should_show(etype):
            return None
        ts = evt.get("timestamp", "")[:19].replace("T", " ")
        data = evt.get("data", {})

        if etype == "NodeStartEvent":
            node = data.get("node_id", "?")
            step = data.get("step", "?")
            total = data.get("total", "?")
            return f"[cyan]{ts}[/cyan] [bold]▶ Node {step}/{total}:[/bold] {node}"
        if etype == "ExecutionStartEvent":
            return f"[cyan]{ts}[/cyan] [green]▶ Execution started:[/green] {data.get('graph_name','?')} ({data.get('total_steps','?')} steps)"
        if etype == "ExecutionCompleteEvent":
            ok = data.get("success", False)
            color = "green" if ok else "red"
            return f"[cyan]{ts}[/cyan] [{color}]{'✓' if ok else '✗'} Execution complete[/{color}] steps={data.get('step_count','?')}"
        if etype == "NodeApprovalEvent":
            verdict = data.get("verdict", "?")
            color = "green" if verdict == "approve" else "yellow"
            return f"[cyan]{ts}[/cyan] [{color}]  eval: {verdict}[/{color}] — {data.get('node_id','?')}"

        if etype == "ToolCallPartEvent":
            tool = data.get("tool_name", data.get("name", "?"))
            args = data.get("args", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    pass
            if isinstance(args, dict) and "code" in args:
                code = str(args["code"])
                if verbose == 0:
                    summary = _summarize_code(code)
                    return f"[cyan]{ts}[/cyan] [yellow]  → {tool}:[/yellow] {summary}"
                elif verbose == 1:
                    # Show first 5 lines of code
                    lines = code.strip().splitlines()[:5]
                    header = f"[cyan]{ts}[/cyan] [yellow]  → {tool}:[/yellow]"
                    body = "\n".join(f"    [dim]{l.rstrip()}[/dim]" for l in lines)
                    if len(code.strip().splitlines()) > 5:
                        body += f"\n    [dim]… ({len(code.strip().splitlines())} lines total)[/dim]"
                    return f"{header}\n{body}"
                else:  # verbose >= 2
                    header = f"[cyan]{ts}[/cyan] [yellow]  → {tool}:[/yellow]"
                    body = "\n".join(
                        f"    [dim]{l.rstrip()}[/dim]"
                        for l in code.strip().splitlines()
                    )
                    return f"{header}\n{body}"
            summary = str(args)[:80]
            return f"[cyan]{ts}[/cyan] [yellow]  → {tool}:[/yellow] {summary}"

        if etype == "ToolReturnPartEvent":
            tool = data.get("tool_name", data.get("name", "?"))
            content = str(data.get("content", ""))
            if verbose == 0:
                summary = _summarize_tool_result(content)
                return f"[cyan]{ts}[/cyan] [dim]  ← {tool}: {summary}[/dim]"
            elif verbose == 1:
                # Show first 3 lines of cleaned output
                cleaned = _strip_ansi(content).strip()
                lines = cleaned.splitlines()[:3]
                header = f"[cyan]{ts}[/cyan] [dim]  ← {tool}:[/dim]"
                body = "\n".join(f"    [dim]{l.rstrip()[:120]}[/dim]" for l in lines)
                if len(cleaned.splitlines()) > 3:
                    body += f"\n    [dim]… ({len(cleaned.splitlines())} lines)[/dim]"
                return f"{header}\n{body}"
            else:  # verbose >= 2
                cleaned = _strip_ansi(content).strip()
                header = f"[cyan]{ts}[/cyan] [dim]  ← {tool}:[/dim]"
                body = "\n".join(
                    f"    [dim]{l.rstrip()}[/dim]" for l in cleaned.splitlines()
                )
                return f"{header}\n{body}"

        if etype in ("ErrorEvent", "PanicEvent", "RaiseEvent"):
            msg = data.get("message", data.get("execution_summary", ""))
            if verbose == 0:
                msg = msg[:120]
            elif verbose == 1:
                msg = msg[:500]
            # else: full message
            trace = data.get("stack_trace", "")
            header = f"[cyan]{ts}[/cyan] [red bold]  ✗ {etype}:[/red bold] {msg}"
            if verbose >= 2 and trace:
                header += f"\n[red]{trace}[/red]"
            return header

        if etype == "ConversationTurnCompleteEvent":
            usage = data.get("total_usage", {})
            tokens = usage.get("total_tokens", "?")
            return f"[cyan]{ts}[/cyan] [dim]  LLM turn done — tokens={tokens}[/dim]"
        if etype == "ModelRequestEvent":
            return f"[cyan]{ts}[/cyan] [dim]  → LLM request[/dim]"
        # fallback for "all"
        return f"[cyan]{ts}[/cyan] [dim]{etype}[/dim]"

    # Read existing lines
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()

    start_idx = max(0, len(lines) - tail) if tail > 0 else len(lines)
    for line in lines[start_idx:]:
        try:
            evt = json.loads(line)
            msg = _format(evt)
            if msg:
                out.print(msg)
        except Exception:
            pass

    if no_follow:
        return

    # Follow mode — poll for new lines
    out.print("[dim]--- following (Ctrl+C to stop) ---[/dim]")
    try:
        with open(path, encoding="utf-8") as f:
            f.seek(0, 2)  # seek to end
            while True:
                line = f.readline()
                if not line:
                    # Check if a newer session file appeared
                    new_files = sorted(
                        sessions_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime
                    )
                    if new_files and new_files[-1] != path:
                        path = new_files[-1]
                        out.print(f"\n[dim]New session: {path.name}[/dim]")
                        f = open(path, encoding="utf-8")  # noqa: SIM115
                        f.seek(0, 2)
                    time.sleep(0.1)
                    continue
                try:
                    evt = json.loads(line)
                    msg = _format(evt)
                    if msg:
                        out.print(msg)
                except Exception:
                    pass
    except KeyboardInterrupt:
        out.print("\n[dim]Stopped.[/dim]")


@session_app.command("export")
def session_export(
    session_id: str = typer.Argument(..., help="Session ID"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    output: Optional[str] = typer.Option(
        None, "--output", "-o", help="Output file path (default: stdout)"
    ),
) -> None:
    """Export session as Markdown."""
    from intent_claw.session.manager import SessionManager

    ws = _resolve_ws(workspace)
    sm = SessionManager(ws)
    session = sm.load(session_id)

    if session is None:
        console.print(f"[red]Session '{session_id}' not found.[/red]")
        raise typer.Exit(1)

    lines = [
        f"# Session: {session.id}",
        f"",
        f"Created: {session.created_at}",
        f"",
        f"---",
        f"",
    ]

    for msg in session.messages:
        role = msg.get("role", "unknown")
        content = msg.get("content", "")
        lines.append(f"**[{role}]**")
        lines.append(f"")
        lines.append(content)
        lines.append(f"")

    md = "\n".join(lines)

    if output:
        out_path = Path(output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md, encoding="utf-8")
        console.print(f"[green]Exported to: {out_path}[/green]")
    else:
        console.print(md)
