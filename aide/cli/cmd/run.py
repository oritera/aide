"""
Run 命令 - 执行 Pattern 图

提供 Pattern 图的执行功能，支持：
- 自然语言输入
- Resume 模式
- 交互式模式
- 多种输出格式
"""

import asyncio
import runpy
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel

from intent_core import PatternParser, GraphValidator, GraphRunner, config_manager, EventBus
from intent_core.models import ExecutionResultEvent
from aide.cli.display import AideDisplay, VerboseLevel
from aide.cli.display.event_adapter import EventDisplayAdapter

from .utils import (
    handle_task_description,
    save_event_output,
)


console = Console(file=sys.__stdout__)


def run_command(
    graph_file: Path,
    task_description: Optional[str] = None,
    model: Optional[str] = None,
    agent_type: Optional[str] = None,
    verbose_count: int = 0,
    quiet: bool = False,
    output: Optional[Path] = None,
    context_file: Optional[Path] = None,
    log_file: Optional[Path] = None,
    resume: bool = False,
    interactive: bool = False,
    debug: bool = False,
):
    """
    执行 Pattern 图

    Args:
        graph_file: Pattern 定义文件路径
        task_description: 自然语言任务描述
        model: AI 模型名称
        agent_type: Agent 类型
        verbose_count: 详细输出级别
        quiet: 安静模式
        output: 输出文件路径
        context_file: Context 持久化文件路径
        log_file: 日志文件路径
        resume: 从 checkpoint 恢复执行
        interactive: 交互式执行模式
    """
    display: AideDisplay | None = None
    try:
        graph_file = graph_file.resolve()
        # 处理 verbose 级别
        verbose_level = VerboseLevel.from_count(0 if quiet else verbose_count)

        # 创建显示层
        display = AideDisplay(console=console, verbose_level=verbose_level)

        # 显示标题
        display.show_header(
            "Aide Interpreter",
            "AI-native Agent Execution Engine",
        )

        suffix = graph_file.suffix.lower()
        if suffix in {".py"}:
            _run_intent_lang_script(
                graph_file=graph_file,
                task_description=task_description,
                display=display,
                verbose_count=verbose_count,
                debug=debug,
            )
            return
        if suffix not in {".yaml", ".yml"}:
            raise ValueError(f"Unsupported file type: {graph_file.suffix}")

        # 处理自然语言描述
        intent_input = handle_task_description(
            task_description,
            console,
            print_fn=display.logger.important,
        )

        # 解析 Pattern 图
        graph = PatternParser.parse_file(graph_file)

        # 重新加载配置
        config = config_manager.reload()

        # 使用配置文件中的默认值
        agent_type = agent_type or "pydantic"
        provider = config.providers["default"]
        model = model or provider.model
        full_model_name = f"{provider.provider}:{model}"

        # 显示图信息
        edge_count = sum(len(n.edges) for n in graph.nodes)
        display.show_graph_info(
            graph_name=graph.name,
            node_count=len(graph.nodes),
            edge_count=edge_count,
            agent_type=agent_type,
            full_model_name=full_model_name,
            resume=resume,
        )

        # 验证图结构
        _validate_graph(graph)

        # 创建事件总线（先创建，传递给所有组件）
        event_bus = EventBus(debug=debug)

        # 创建 Agent
        agent = _create_agent(agent_type, config, event_bus)

        # 创建适配器
        adapter = EventDisplayAdapter(display, event_bus)

        result_holder: dict[str, ExecutionResultEvent | None] = {"event": None}

        def _capture_result(event: ExecutionResultEvent) -> None:
            result_holder["event"] = event

        event_bus.subscribe(ExecutionResultEvent, _capture_result)

        # 创建执行器
        executor = GraphRunner(
            graph=graph,
            agent=agent,
            event_bus=event_bus,
            context_file=context_file,
            resume=resume,
            interactive=interactive,
        )

        # 执行图
        result = asyncio.run(executor.execute(intent_input))

        # 显示结果
        result_event = result_holder["event"]
        if result_event:
            display.show_execution_result(result_event, graph)
        else:
            step_count = len(result.execution_path)
            if not result.error:
                display.show_success(step_count)
            else:
                display.show_error(result.error or "Unknown error", step_count)

        # 保存结果
        if output and result_event:
            save_event_output(result_event, output, console, "执行结果")

    except FileNotFoundError as e:
        if display:
            display.logger.important(f"[red]X 文件不存在: {e}[/red]")
        else:
            console.print(f"[red]X 文件不存在: {e}[/red]")
        raise typer.Exit(1)
    except Exception as e:
        if display:
            display.logger.important(f"[red]X 执行失败: {e}[/red]")
        else:
            console.print(f"[red]X 执行失败: {e}[/red]")
        if verbose_count > 0:
            import traceback
            if display:
                display.logger.important("\n[dim]详细错误信息:[/dim]")
                display.logger.important(traceback.format_exc())
            else:
                console.print("\n[dim]详细错误信息:[/dim]")
                console.print(traceback.format_exc())
        raise typer.Exit(1)


def _validate_graph(graph: any) -> None:
    """验证图结构"""
    errors = GraphValidator.validate(graph)
    if errors:
        console.print(
            Panel.fit(
                "[bold red]图结构验证失败[/bold red]\n"
                + "\n".join(f"- {e}" for e in errors),
                border_style="red",
            )
        )
        raise typer.Exit(1)


def _create_agent(
    agent_type: str,
    config: any,
    event_bus: EventBus,
    ) -> any:
    """创建 Executor 实例"""
    from intent_core.executor.factory import create_executor_from_config

    executor_name = None if agent_type in {"", "pydantic"} else agent_type
    return create_executor_from_config(
        config,
        executor_name=executor_name,
        event_bus=event_bus,
    )


def _run_intent_lang_script(
    *,
    graph_file: Path,
    task_description: Optional[str],
    display: AideDisplay,
    verbose_count: int,
    debug: bool,
) -> None:
    event_bus = EventBus(debug=debug)
    EventDisplayAdapter(display, event_bus)
    runtime = None
    result_holder: dict[str, ExecutionResultEvent | None] = {"event": None}

    def _capture_result(event: ExecutionResultEvent) -> None:
        result_holder["event"] = event

    event_bus.subscribe(ExecutionResultEvent, _capture_result)

    try:
        import intent_lang
    except ImportError:
        raise SystemExit(
            "intent-lang DSL is not installed. "
            "Install it with: python -m pip install -e '.[experimental]'"
        )
    try:
        runtime = intent_lang.runtime
        from intent_core import IntentContext
        import sys

        intent_lang.configure(
            event_bus=event_bus,
            record=False,
            name=graph_file.stem,
            context=IntentContext(user_intent=task_description),
        )
        display.logger.important(f"[cyan]运行 Intent-Lang 脚本[/cyan]: {graph_file}")
        original_argv = list(sys.argv)
        sys.argv = [str(graph_file)]
        if task_description:
            sys.argv.append(task_description)
        try:
            runpy.run_path(str(graph_file), run_name="__main__")
        finally:
            sys.argv = original_argv
        runtime.get_runtime().complete_execution(success=True)
    except Exception as exc:
        try:
            if runtime is not None:
                runtime.get_runtime().complete_execution(
                    success=False,
                    error_message=str(exc),
                )
        except Exception:
            pass
        if verbose_count > 0:
            import traceback
            display.logger.important("\n[dim]详细错误信息:[/dim]")
            display.logger.important(traceback.format_exc())
        raise
    finally:
        result_event = result_holder["event"]
        if result_event:
            display.show_execution_result(result_event)


