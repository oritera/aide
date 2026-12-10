"""
Review 命令 - 查看执行历史

将 JSONLines 格式的 Context 文件转换为人类友好的报告
支持多种输出格式：text, json, html
"""

import asyncio
import json
from pathlib import Path
from typing import Optional, Any, Dict, List, Tuple

import typer
from pydantic import BaseModel
from rich.console import Console
from rich.syntax import Syntax

from intent_core import Recorder, EventRecord, Snapshot, EventBus
from aide.cli.display import AideDisplay, VerboseLevel
from aide.cli.display.event_adapter import EventDisplayAdapter

from .utils import show_header, save_output, show_json_output


console = Console()


def review_command(
    context_file: Path,
    output: Optional[Path] = None,
    format: str = "text",
):
    """
    查看执行历史

    Args:
        context_file: Context 文件路径 (.jsonl 格式)
        output: 输出报告文件路径
        format: 输出格式 (text, json, html)
    """
    try:
        show_header("Context Reviewer", "Review Execution History", console)

        if not context_file.exists():
            console.print(f"[red]X Context 文件不存在: {context_file}[/red]")
            raise typer.Exit(1)

        recorder = Recorder(graph_name="unknown", context_file=context_file)
        events = list(recorder.load_events())

        if not events:
            console.print("[yellow]⚠ Context 文件为空[/yellow]")
            raise typer.Exit(0)

        # 生成报告
        if format == "json":
            _generate_json_report(events, output)
        elif format == "html":
            _generate_html_report(events, output)
        else:
            _generate_text_report(events, output)

    except Exception as e:
        console.print(f"[red]X 查看失败: {e}[/red]")
        raise typer.Exit(1)


def _generate_json_report(events: list, output: Optional[Path]) -> None:
    """生成 JSON 格式报告"""
    report = {
        "total_events": len(events),
        "events": [event.model_dump() for event in events]
    }

    if output:
        save_output(report, output, console, "JSON 报告")
    else:
        show_json_output(report, console, "执行历史")


def _generate_html_report(events: list, output: Optional[Path]) -> None:
    """生成 HTML 格式报告"""
    console.print("[yellow]HTML 格式暂不支持，请使用 json 或 text 格式[/yellow]")
    raise typer.Exit(1)


def _generate_text_report(events: list[EventRecord], output: Optional[Path]) -> None:
    """生成文本格式报告"""
    report = _build_text_report(events)

    if output:
        save_output(report, output, console, "文本报告")
    else:
        console.print(report)


def _build_text_report(events: list[EventRecord]) -> str:
    """构建文本格式的执行报告"""
    lines = []
    lines.append("=" * 80)
    lines.append("事件历史报告")
    lines.append("=" * 80)
    lines.append("")

    # 摘要信息
    lines.append(f"总事件数: {len(events)}")

    # 统计事件类型
    event_types = {}
    for event in events:
        event_type = event.event_type or 'unknown'
        event_types[event_type] = event_types.get(event_type, 0) + 1

    lines.append("\n事件类型统计:")
    for event_type, count in event_types.items():
        lines.append(f"  {event_type}: {count}")
    lines.append("")

    # 详细事件历史
    lines.append("-" * 80)
    lines.append("事件详情")
    lines.append("-" * 80)
    lines.append("")

    for i, event in enumerate(events, 1):
        event_type = event.event_type
        timestamp = event.timestamp or "unknown"
        data = event.data

        lines.append(f"事件 {i}: {event_type}")
        lines.append(f"  时间: {timestamp}")

        # 显示部分数据
        data_str = json.dumps(data, ensure_ascii=False)[:200]
        lines.append(f"  数据: {data_str}...")
        lines.append("")

    lines.append("=" * 80)
    lines.append("报告结束")
    lines.append("=" * 80)

    return "\n".join(lines)


def replay_snapshot(
    snapshot: Path,
    output: Optional[Path] = None,
    format: str = "text",
    verbose_count: int = 0,
    quiet: bool = False,
):
    """
    解析 Snapshot(JSONL) 并重建 AI 交互流程

    Args:
        snapshot: Snapshot 文件路径 (.jsonl 格式)
        output: 输出文件路径
        format: 输出格式 (text, json)
    """
    try:
        snapshot_data = Snapshot(path=snapshot)
        events = snapshot_data.load()
        if not events:
            console.print("[yellow]? Snapshot 文件为空[/yellow]")
            raise typer.Exit(0)

        if format == "json":
            payload = {
                "snapshot": str(snapshot),
                "events": [event.model_dump() for event in events],
                "parse_errors": [error.model_dump() for error in snapshot_data.errors],
            }
            if output:
                save_output(payload, output, console, "JSON 输出")
            else:
                show_json_output(payload, console, "Snapshot 事件")
            return

        event_models, model_errors = _parse_event_models(events)
        all_errors = [error.model_dump() for error in snapshot_data.errors] + model_errors

        verbose_level = VerboseLevel.from_count(0 if quiet else verbose_count)
        display = AideDisplay(console=console, verbose_level=verbose_level)
        display.show_header(
            "Aide Interpreter",
            "AI-native Agent Execution Engine",
        )

        event_bus = EventBus()
        adapter = EventDisplayAdapter(display, event_bus)

        asyncio.run(_replay_events(adapter, event_models))

        if all_errors:
            display.logger.important(f"[yellow]? 解析失败事件数: {len(all_errors)}[/yellow]")

    except FileNotFoundError as e:
        console.print(f"[red]? Snapshot 文件不存在: {e}[/red]")
        raise typer.Exit(1)
    except Exception as e:
        console.print(f"[red]? 解析失败: {e}[/red]")
        raise typer.Exit(1)


def _parse_event_models(
    events: List[EventRecord]
) -> Tuple[List[BaseModel], List[Dict[str, Any]]]:
    event_map = _build_event_class_map()
    parsed: List[BaseModel] = []
    errors: List[Dict[str, Any]] = []

    for idx, event in enumerate(events, 1):
        event_type = event.event_type
        data = event.data
        if not event_type:
            errors.append({"line": idx, "error": "missing event_type"})
            continue
        event_cls = event_map.get(event_type)
        if not event_cls:
            continue
        try:
            parsed.append(event_cls(**data))
        except Exception as e:
            errors.append({
                "line": idx,
                "error": str(e),
                "event_type": event_type,
            })

    return parsed, errors


def _build_event_class_map() -> Dict[str, Any]:
    import intent_core.models as models

    event_map: Dict[str, Any] = {}
    for name in dir(models):
        if not name.endswith("Event"):
            continue
        cls = getattr(models, name)
        if isinstance(cls, type) and issubclass(cls, BaseModel):
            event_map[name] = cls
    return event_map


async def _replay_events(adapter: EventDisplayAdapter, events: List[BaseModel]) -> None:
    for event in events:
        await adapter._handle_event(event)
