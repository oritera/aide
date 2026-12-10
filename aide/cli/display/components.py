"""
Atomic TUI components.

Keep these functions stateless and renderable-only.
"""

from __future__ import annotations

from typing import Any
import json

from rich.console import Console, RenderableType, Group
from rich.syntax import Syntax
from rich.text import Text


def make_code_block(
    console: Console,
    code: str,
    language: str = "python",
    theme: str = "monokai",
    line_numbers: bool = True,
) -> RenderableType:
    """Create a syntax-highlighted code block sized to the console width."""
    console_width = getattr(console, "width", 100)
    code_width = max(40, min(120, console_width - 12))
    return Syntax(
        code,
        language,
        theme=theme,
        line_numbers=line_numbers,
        word_wrap=True,
        code_width=code_width,
    )


def make_json_block(data: dict | list, indent: int = 2) -> RenderableType:
    """Create a simple JSON block without Syntax to avoid layout issues."""
    try:
        json_str = json.dumps(data, ensure_ascii=False, indent=indent)
        return Text(json_str, style="cyan")
    except Exception:
        return Text(repr(data), style="cyan")


def make_labeled_text(
    label: str,
    content: str,
    label_style: str = "bold",
    content_style: str = "white",
) -> RenderableType:
    """Create a labeled Rich Text block."""
    text = Text()
    text.append(label, style=label_style)
    text.append(content, style=content_style)
    return text


def make_error_text(message: str, show_icon: bool = True) -> RenderableType:
    """Create an error text block."""
    text = Text()
    if show_icon:
        text.append("X ", style="bold red")
    text.append(message, style="red")
    return text


def make_group(*renderables: RenderableType) -> RenderableType:
    """Group multiple renderables."""
    return Group(*renderables)
