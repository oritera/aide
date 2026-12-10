"""Output display and file-saving helpers for CLI commands."""

import json
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from intent_core import IntentInput

from rich.console import Console, RenderableType
from rich.panel import Panel
from rich.syntax import Syntax


def handle_task_description(
    task_description: str | None,
    console: Console,
    print_fn: Callable[[RenderableType | str], None] | None = None,
) -> IntentInput:
    """处理自然语言任务描述，返回规范化的 IntentInput。"""
    if not task_description:
        return IntentInput(user_intent=None, params={})

    (print_fn or console.print)(f"[yellow]自然语言模式:[/yellow] {task_description}\n")
    return IntentInput(user_intent=task_description, params={})


def show_header(title: str, subtitle: str, console: Console) -> None:
    """显示命令头部面板。"""
    console.print()
    console.print(
        Panel.fit(
            f"[bold cyan]{title}[/bold cyan]\n{subtitle}",
            border_style="cyan",
        )
    )
    console.print()


def show_json_output(
    data: dict[str, Any],
    console: Console,
    title: str = "输出"
) -> None:
    """显示 JSON 格式输出。"""
    console.print()
    result_json = json.dumps(data, indent=2, ensure_ascii=False)
    syntax = Syntax(result_json, "json", theme="monokai", line_numbers=True)
    console.print(f"[bold]{title}:[/bold]")
    console.print(syntax)


def save_output(
    data: dict[str, Any] | str,
    output_path: Path,
    console: Console,
    file_type: str = "结果"
) -> None:
    """保存输出到文件。"""
    with open(output_path, "w", encoding="utf-8") as f:
        if isinstance(data, dict):
            json.dump(data, f, indent=2, ensure_ascii=False)
        else:
            f.write(data)
    console.print(f"\n[green]OK {file_type}已保存到: {output_path}[/green]")


def save_event_output(
    event: BaseModel,
    output_path: Path,
    console: Console,
    file_type: str = "结果"
) -> None:
    """保存事件输出到文件。"""
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(event.model_dump(), f, indent=2, ensure_ascii=False)
    console.print(f"\n[green]? {file_type}已保存到: {output_path}[/green]")
