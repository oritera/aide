"""Interactive checkpoint review TUI for aide task run.

Renders checkpoint content and natural-language option labels in the
terminal, prompts the user to pick an option and optionally add feedback.
"""

from __future__ import annotations

import sys
from typing import Sequence

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

from intent_claw.models.checkpoint import (
    CheckpointReply,
    effective_checkpoint_options,
)

console = Console(file=sys.__stdout__)


class CheckpointReviewTUI:
    """Rich-based terminal checkpoint review."""

    def prompt(
        self,
        kind: str,
        title: str,
        content: str,
        options: Sequence[str] | None = None,
    ) -> CheckpointReply:
        """Display checkpoint and options, return structured reply."""
        resolved = effective_checkpoint_options(options)

        # Header
        console.print()
        console.print(Panel(
            Markdown(content) if content else "[dim]No content[/dim]",
            title=f"[bold]{title}[/bold]  [dim]({kind})[/dim]",
            border_style="cyan",
            padding=(1, 2),
        ))

        # Options table — each option is a natural-language label.
        table = Table(show_header=True, header_style="bold", box=None)
        table.add_column("#", style="cyan", width=4)
        table.add_column("Option", style="bold")

        for i, label in enumerate(resolved, 1):
            table.add_row(str(i), label)
        console.print(table)
        console.print()

        # Prompt for selection
        while True:
            choice = Prompt.ask("[bold]Select option[/bold]", default="1")
            try:
                idx = int(choice) - 1
                if 0 <= idx < len(resolved):
                    selected = resolved[idx]
                    break
            except ValueError:
                pass
            console.print(f"[red]Invalid choice. Enter 1-{len(resolved)}[/red]")

        # Always offer an optional free-text comment
        text = Prompt.ask("[dim]Comment (Enter to skip)[/dim]", default="")

        reply = CheckpointReply(option=selected, text=text)

        console.print(f"[green]→ {selected}[/green]", end="")
        if text:
            console.print(f"  [dim]{text}[/dim]")
        else:
            console.print()

        return reply

    def prompt_json(
        self,
        kind: str,
        title: str,
        content: str,
        options: Sequence[str] | None = None,
    ) -> str:
        """Prompt and return JSON-encoded reply string."""
        return self.prompt(kind, title, content, options).model_dump_json()
