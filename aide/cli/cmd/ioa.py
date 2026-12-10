"""IOA service commands."""

from __future__ import annotations

import sys

import typer
from rich.console import Console

ioa_app = typer.Typer(name="ioa", help="IOA protocol service")
console = Console(file=sys.__stdout__)


@ioa_app.callback()
def ioa_callback() -> None:
    """IOA protocol service helpers."""


@ioa_app.command("serve")
def ioa_serve(
    workspace: str = typer.Option("", "--workspace", "-w", help="Workspace path or name"),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host"),
    port: int = typer.Option(8231, "--port", "-p", help="Bind port"),
) -> None:
    """Show how to start the external IOA protocol service."""
    console.print(
        "Use the Go IOA server (internet-of-agent):\n"
        f"  ioa serve --host {host} --port {port}\n\n"
        "Then set aide.yaml:\n"
        "  claw:\n"
        "    ioa:\n"
        f"      base_url: http://{host}:{port}"
    )
    raise typer.Exit(1)
