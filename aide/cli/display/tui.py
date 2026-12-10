"""
Aide TUI Framework - 通用 TUI 组件库

提供优雅、可复用的 TUI 组件，用于构建统一的终端界面
"""

from typing import Any, Optional, TYPE_CHECKING
import logging
import threading
from enum import Enum
import json
from contextlib import contextmanager

log = logging.getLogger(__name__)

from rich.console import Console, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.padding import Padding

from aide.cli.display.types import VerboseLevel
from aide.cli.display.logger import DisplayLogger
from aide.cli.display.render import Renderer
from aide.cli.display import components

if TYPE_CHECKING:
    from intent_core import ToolCall, ToolResult, AgentResponse
    from intent_core.models import ExecutionResultEvent


class TUIStyle(str, Enum):
    """TUI 样式枚举"""
    PRIMARY = "blue"        # 主要内容（输入）
    SUCCESS = "green"       # 成功（输出）
    WARNING = "yellow"      # 警告（工具调用）
    ERROR = "red"          # 错误
    INFO = "cyan"          # 信息
    WORLD = "magenta" # World 特殊样式
    DIM = "dim"            # 次要内容




class AideDisplay:
    """
    Aide 业务层显示组件

    基于原子化组件构建的高级业务逻辑
    """

    def __init__(
        self,
        console: Console | None = None,
        verbose_level: VerboseLevel | int = VerboseLevel.QUIET
    ):
        """
        初始化 Aide 显示层

        Args:
            console: Rich Console 实例
            verbose_level: 详细输出级别
        """
        self.console = console or Console()
        self._print_lock = threading.RLock()
        self.renderer = Renderer(self.console)

        # 转换为 VerboseLevel 枚举
        if isinstance(verbose_level, int):
            self.verbose_level = VerboseLevel(verbose_level)
        else:
            self.verbose_level = verbose_level

        # 初始化 Logger
        self.logger = DisplayLogger(self.console, self.verbose_level, print_lock=self._print_lock)

        # 进度条管理
        self.progress: Optional[Progress] = None
        self.main_task: Optional[Any] = None

        # 节点上下文管理（实时渲染模式）
        self._current_node_id: Optional[str] = None
        self._current_node_name: Optional[str] = None
        self._current_node_type: Optional[str] = None
        self._current_step: int = 0
        self._current_total: int = 0
        self._node_started: bool = False

    # ========== 渲染安全辅助 ==========

    @contextmanager
    def _pause_progress(self) -> Any:
        """暂停 Progress.Live，避免 Syntax 渲染被 Live 干扰"""
        progress_was_running = False

        if self.progress:
            try:
                # Progress._started 在显式 start() 时为 True；live._started 覆盖 with progress 场景
                live = getattr(self.progress, "live", None)
                if getattr(self.progress, "_started", False) or (live and getattr(live, "_started", False)):
                    self.progress.stop()
                    progress_was_running = True
            except Exception as e:
                log.debug("Progress stop failed: %s", e)

        try:
            yield
        finally:
            if progress_was_running:
                try:
                    self.progress.start()
                except Exception as e:
                    log.debug("Progress restart failed: %s", e)

    def _safe_console_print(self, renderable: RenderableType | str) -> None:
        """
        在渲染前暂停 Progress，避免 Syntax/Panel 被 Live 破坏布局
        """
        with self._pause_progress():
            with self._print_lock:
                self.console.print(renderable)
                try:
                    self.console.file.flush()
                except Exception as e:
                    log.debug("Console flush failed: %s", e)
                import sys
                try:
                    sys.stdout.flush()
                except Exception as e:
                    log.debug("stdout flush failed: %s", e)

    # ========== 进度管理 ==========

    def start_execution(self, graph_name: str, total_steps: int) -> None:
        """开始执行，显示进度条"""
        # 进度条暂时禁用用于定位 Syntax 渲染问题
        self.progress = None
        self.main_task = None

    def update_step(
        self,
        step_count: int,
        total_steps: int,
        node_name: str,
        prev_node: str | None = None,
        next_node: str | None = None
    ) -> None:
        """更新执行步骤"""
        return

    def stop_execution(self) -> None:
        """停止执行，关闭进度条"""
        return

    def pause_progress(self) -> None:
        """暂停进度条（用于交互式模式）"""
        return

    def resume_progress(self) -> None:
        """恢复进度条"""
        return

    # ========== 执行状态面板 ==========

    def show_success(self, step_count: int) -> None:
        """显示执行成功面板"""
        self.console.print()
        self.console.print(Panel.fit(
            f"[bold green]OK 执行成功完成[/bold green]\n总步骤数: {step_count}",
            border_style="green"
        ))

    def show_error(self, error_msg: str, step_count: int) -> None:
        """显示执行失败面板"""
        self.console.print()
        self.console.print(Panel.fit(
            f"[bold red]X 执行失败[/bold red]\n错误: {error_msg}",
            border_style="red"
        ))

    def show_user_abort(self) -> None:
        """显示用户中止信息"""
        self.logger.info("[yellow]用户中止执行[/yellow]")

    def show_skip_node(self, node_name: str) -> None:
        """显示跳过节点信息"""
        self.logger.info(f"[yellow]跳过节点: {node_name}[/yellow]")

    # ========== CLI 辅助显示（run 命令） ==========

    def show_header(self, title: str, subtitle: str) -> None:
        """显示命令头部"""
        self.logger.important("")
        self.logger.important(
            Panel.fit(
                f"[bold cyan]{title}[/bold cyan]\n{subtitle}",
                border_style="cyan",
            )
        )
        self.logger.important("")

    def show_graph_info(
        self,
        graph_name: str,
        node_count: int,
        edge_count: int,
        agent_type: str,
        full_model_name: str,
        resume: bool,
    ) -> None:
        """显示图信息"""
        info_table = Table(show_header=False, box=None, padding=(0, 2))
        info_table.add_row("[cyan]图名称[/cyan]", f"[bold]{graph_name}[/bold]")
        info_table.add_row("[cyan]节点数[/cyan]", str(node_count))
        info_table.add_row("[cyan]边数[/cyan]", str(edge_count))
        info_table.add_row("[cyan]AI模型[/cyan]", f"{agent_type}/{full_model_name}")
        if resume:
            info_table.add_row("[cyan]模式[/cyan]", "[yellow]Resume[/yellow]")
        self.logger.important(info_table)
        self.logger.important("")

    def show_execution_result(
        self,
        result: "ExecutionResultEvent",
        graph: Any | None = None,
    ) -> None:
        """显示执行结果"""
        self.logger.important("")
        renderer = self.renderer

        error_type = getattr(result, "error_type", None)
        if error_type:
            error = getattr(result, "error", {}) or {}
            if error_type == "raise":
                self._show_raise_error(error)
            elif error_type == "error":
                self._show_system_error(error)
            elif error_type == "panic":
                self._show_panic_error(error)

        node_responses = result.node_responses or {}
        if node_responses:
            self.logger.important(
                renderer.execution_chain(
                    result.execution_path,
                    node_responses,
                    graph,
                )
            )

        if result.message:
            self.logger.important(
                components.make_labeled_text("Final message: ", result.message, label_style="bold blue")
            )

        final_block = result.final_block
        if final_block is None and result.context_file:
            try:
                from pathlib import Path
                from intent_core import Snapshot, Tracer

                snapshot = Snapshot(path=Path(result.context_file))
                snapshot.load()
                tracer = Tracer(graph_name="__inline__")
                blocks = tracer.find_block(success=True, snapshot=snapshot, limit=1)
                final_block = blocks[-1] if blocks else None
            except Exception:
                final_block = None

        if final_block:
            code_block = components.make_code_block(self.console, final_block.code)
            self.logger.important(
                Panel.fit(code_block, border_style="cyan", title="Final code")
            )
            if final_block.output.stdout.strip():
                self.logger.important(
                    Panel.fit(
                        Text(final_block.output.stdout.strip(), style="white"),
                        border_style="green",
                        title="stdout",
                    )
                )
            if final_block.output.stderr.strip():
                self.logger.important(
                    Panel.fit(
                        Text(final_block.output.stderr.strip(), style="yellow"),
                        border_style="yellow",
                        title="stderr",
                    )
                )
            if final_block.output.result is not None:
                self.logger.important(
                    Panel.fit(
                        components.make_json_block(final_block.output.result),
                        border_style="magenta",
                        title="result",
                    )
                )

        self.logger.important(
            renderer.summary(
                success=result.success,
                execution_path=result.execution_path,
                step_count=len(result.execution_path),
            )
        )

    def _show_raise_error(self, error: dict) -> None:
        """显示 Raise 异常"""
        self.logger.important(
            Panel.fit(
                f"[bold yellow]? Raise: {error.get('execution_summary', 'Unknown')}[/bold yellow]\n\n"
                f"[bold]原因:[/bold] {error.get('reason', 'unknown')}\n"
                f"[bold]节点:[/bold] {error.get('node_name', 'N/A')}\n"
                f"[bold]详情:[/bold] {error.get('mismatch_details', 'N/A')}\n\n"
                f"[bold]建议策略:[/bold]\n"
                + "\n".join(f"  - {s}" for s in error.get("alternative_strategies", [])),
                border_style="yellow",
                title="可预期异常",
            )
        )

        if self.verbose_level >= VerboseLevel.NORMAL and error.get("context_snapshot"):
            self.logger.important("\n[dim]上下文快照:[/dim]")
            self.logger.important(
                json.dumps(error["context_snapshot"], indent=2, ensure_ascii=False)
            )

    def _show_system_error(self, error: dict) -> None:
        """显示系统异常"""
        self.logger.important(
            Panel.fit(
                f"[bold red]? Error: {error.get('message', 'Unknown error')}[/bold red]\n\n"
                f"[bold]类别:[/bold] {error.get('category', 'unknown')}\n"
                f"[bold]重试:[/bold] {error.get('retry_count', 0)}/{error.get('max_retries', 0)}\n"
                f"[bold]可恢复:[/bold] {error.get('recoverable', False)}",
                border_style="red",
                title="系统异常",
            )
        )

    def _show_panic_error(self, error: dict) -> None:
        """显示 Panic 异常"""
        self.logger.important(
            Panel.fit(
                f"[bold red reverse] PANIC [/bold red reverse]\n\n"
                f"[bold]原因:[/bold] {error.get('reason', 'unknown')}\n"
                f"[bold]消息:[/bold] {error.get('message', 'Unknown panic')}\n"
                f"[bold]节点:[/bold] {error.get('node_id', 'N/A')}",
                border_style="red",
                title="严重错误",
            )
        )

    # ========== World 显示 ==========

    def show_world_start(self, user_intent: str) -> None:
        """显示 World 开始处理（info级别）"""
        # 使用 info() - 需要 -v 才显示
        self.logger.info("")  # 空行
        self.logger.info(f"[bold magenta]--- World: 参数提取 ---[/bold magenta]")

        panel = Panel(
            f"[white]{user_intent}[/white]",
            title="[bold magenta]>> 自然语言输入[/bold magenta]",
            border_style="magenta",
            padding=(0, 1)
        )
        self.logger.info(panel)

    def show_world_result(
        self,
        success: bool,
        params: dict[str, Any],
        reasoning: str,
        error_message: str | None = None
    ) -> None:
        """显示 World 处理结果（info级别）"""
        if success:
            # 成功：显示推理和参数
            content_parts = []

            if reasoning:
                content_parts.append(f"[bold]推理:[/bold]\n{reasoning}")

            params_str = json.dumps(params, ensure_ascii=False, indent=2) if params else "{}"
            content_parts.append(f"\n[bold]提取的参数:[/bold]\n{params_str}")

            content = "\n".join(content_parts)
            panel = Panel(
                content,
                title="[bold magenta]<< World 成功[/bold magenta]",
                border_style="magenta",
                padding=(0, 1)
            )
            self.logger.info(panel)
        else:
            # 失败：显示错误
            error_parts = [f"[bold red]错误:[/bold red] {error_message or '未知错误'}"]
            if reasoning:
                error_parts.append(f"\n[bold]推理:[/bold]\n{reasoning}")

            content = "\n".join(error_parts)
            panel = Panel(
                content,
                title="[bold red]<< World 失败[/bold red]",
                border_style="red",
                padding=(0, 1)
            )
            self.logger.info(panel)

    # ========== 节点上下文框管理（实时渲染） ==========

    def _close_node_context(self) -> None:
        """关闭当前节点上下文框（info级别）"""
        if not self._node_started:
            return

        # 节点上下文结束，保持与其他组件一致的留白
        self.logger.info("")

        # 重置状态
        self._node_started = False

    def _open_node_context(
        self,
        node_id: str,
        node_name: str,
        node_type: str,
        step: int,
        total: int
    ) -> None:
        """打开新的节点上下文框（info级别）"""
        # 先关闭之前的节点（如果有）
        if self._node_started:
            self._close_node_context()

        # 更新当前节点信息
        self._current_node_id = node_id
        self._current_node_name = node_name
        self._current_node_type = node_type
        self._current_step = step
        self._current_total = total

        # 打印节点头部（使用 info 级别）
        self.logger.info("")
        node_title = f"{node_name} ({node_type})"
        step_title = f"步骤 {step}/{total}"
        header = Panel.fit(
            Text(node_title, style="bold cyan"),
            title=f"[bold cyan]{step_title}[/bold cyan]",
            border_style="cyan",
            padding=(0, 1),
        )
        self.logger.info(header)

        # 标记节点已开始
        self._node_started = True

    def _add_to_node_context(
        self,
        content: str | RenderableType,
        title: str = "",
        style: str = "white",
        border_style: str = "white",
        max_length: int = 500
    ) -> None:
        """添加内容到节点上下文 - 实时渲染（info级别）

        关键修复：渲染前暂停进度条，避免 Progress.Live 干扰渲染
        """
        if not self._node_started:
            return

        # 根据类型处理 content
        if isinstance(content, str):
            # 字符串：限制长度并转换为 Text
            if self.verbose_level >= VerboseLevel.VERBOSE:
                truncated = content
            else:
                truncated = f"{content[:max_length]}\n... (truncated)" if len(content) > max_length else content
            content_renderable = Text(truncated, style=style)
        else:
            # RenderableType：直接使用
            content_renderable = content

        if self.verbose_level >= VerboseLevel.NORMAL:
            # 创建 Panel
            panel = Panel(
                content_renderable,
                title=f"[{border_style}]{title}[/{border_style}]" if title else None,
                border_style=border_style,
                padding=(0, 1),
                expand=False
            )

            # 添加左侧缩进
            indented_panel = Padding(panel, (0, 0, 0, 3))

            # 渲染（使用安全打印，内部会暂停 Progress）
            self._safe_console_print(indented_panel)

    def show_node_transition(self, from_node: str, to_node: str) -> None:
        """显示节点跳转（info级别）"""
        # 关闭当前节点框
        self._close_node_context()

        # 创建跳转 Panel（使用 info 级别）
        transition_text = Text()
        transition_text.append("Node transition: ", style="bold yellow")
        transition_text.append(from_node, style="dim")
        transition_text.append(" -> ", style="bold yellow")
        transition_text.append(to_node, style="bold yellow")

        transition_panel = Panel(
            transition_text,
            border_style="yellow",
            style="on #2a2a2a"
        )

        self.logger.info(transition_panel)

    # ========== APG 节点显示 ==========

    def show_node_start(
        self,
        node_id: str,
        node_name: str,
        node_type: str,
        step: int,
        total: int
    ) -> None:
        """显示节点开始执行"""
        # 打开节点上下文框
        self._open_node_context(node_id, node_name, node_type, step, total)

    def show_node_input(self, prompt_text: str) -> None:
        """显示节点输入（prompt 文本）（info级别）"""
        if not prompt_text:
            return

        self._add_to_node_context(
            content=prompt_text,
            title=">> 节点输入 (Prompt)",
            style="bold bright_cyan",
            border_style="bright_cyan"
        )

    def show_node_output(self, output_data: "AgentResponse") -> None:
        """
        显示节点输出（AI 响应）（-v）

        支持两种输出类型：
        1. 路由节点（Intention/Operation/Validation）：有 branch 字段
        2. 结果节点（Result）：有 success 字段

        Args:
            output_data: AgentResponse 对象
        """
        # 提取核心字段（从 AgentResponse 对象）
        reasoning = output_data.message or ""
        success = not output_data.error
        data = output_data.data or {}

        # 构建输出 Text
        output_text: Text = Text()

        if reasoning:
            output_text.append("推理: ", style="bold")
            output_text.append(reasoning + "\n", style="white")

        # 结果节点：显示执行状态
        if success is not None:
            status_text = "[OK] 成功" if success else "[FAIL] 失败"
            status_style = "bold green" if success else "bold red"
            output_text.append("\n执行状态: ", style="bold")
            output_text.append(status_text, style=status_style)

        # 显示数据（如果有意义的数据）
        if data:
            data_str = json.dumps(data, ensure_ascii=False, indent=2)
            if len(data_str) < 300:
                output_text.append("\n\n数据:\n", style="bold")
                output_text.append(data_str, style="dim")

        self._add_to_node_context(
            content=output_text if output_text else "(无输出)",
            title="<< 节点输出 (Response)",
            style="green",
            border_style="green"
        )

    # ========== 工具调用显示 ==========

    def show_tool_call(self, tool_call: 'ToolCall') -> None:
        """显示工具调用（info级别）"""
        content = self.renderer.tool_call(tool_call.tool_name, tool_call.args)

        self._add_to_node_context(
            content,
            title=f">> Tool Call: {tool_call.tool_name}",
            style="dim yellow",
            border_style="yellow"
        )

    def show_tool_result(self, tool_result: 'ToolResult') -> None:
        """显示工具结果（info级别）"""
        # 确保在显示工具结果前刷新输出
        import sys
        if hasattr(self.console, 'file'):
            self.console.file.flush()
        if hasattr(sys.stdout, 'flush'):
            sys.stdout.flush()

        content = self.renderer.tool_result(tool_result.tool_name, tool_result.result)

        self._add_to_node_context(
            content,
            title=f"<< Tool Result: {tool_result.tool_name}",
            style="dim green",
            border_style="green"
        )

        # 确保在显示工具结果后刷新输出
        if hasattr(self.console, 'file'):
            self.console.file.flush()
        if hasattr(sys.stdout, 'flush'):
            sys.stdout.flush()

    # ========== Agent 对话显示（-vv 模式） ==========

    def show_conversation_message(self, message: Any) -> None:
        """
        显示 Agent 对话消息（debug级别，需要 -vv）

        Args:
            message: ConversationMessage 对象
        """
        # 判断消息类型
        is_request = message.message_type == "ModelRequest"

        # 构建内容
        content_parts = []

        for part in message.parts:
            part_type = part.get("type", "Unknown")

            if part_type == "UserPromptPart":
                # 用户输入 - 限制长度
                content = part.get("content", "")
                if self.verbose_level < VerboseLevel.VERBOSE:
                    content = f"{content[:500]}\n... (truncated)" if len(content) > 500 else content
                content_parts.append(f"[dim]{content}[/dim]")

            elif part_type == "ToolReturnPart":
                # 工具返回
                tool_name = part.get("tool_name", "unknown")
                result = str(part.get("content", ""))[:200]
                content_parts.append(f"[bold]Tool Return:[/bold] {tool_name}\n[dim]{result}[/dim]")

            elif part_type == "ToolCallPart":
                # 工具调用
                tool_name = part.get("tool_name", "unknown")
                args = part.get("args", "")
                content_parts.append(f"[bold]Tool Call:[/bold] {tool_name}\n[dim]Args:[/dim] {args}")

            elif part_type == "TextPart":
                # 文本
                content_parts.append(f"[white]{part.get('content', '')}[/white]")

        # 添加 usage 信息（仅 Response）
        if not is_request and message.usage:
            usage_text = f"[dim]Tokens - In: {message.usage['input_tokens']}, Out: {message.usage['output_tokens']}[/dim]"
            content_parts.append(f"\n{usage_text}")

        content = "\n".join(content_parts) if content_parts else "[dim](empty)[/dim]"

        # 构建 Panel
        title = "Agent Request" if is_request else "Agent Response"
        style = TUIStyle.INFO if is_request else TUIStyle.SUCCESS
        direction = ">>" if is_request else "<<"

        panel = Panel(
            content,
            title=f"[bold {style}]{direction} {title}[/bold {style}]",
            border_style=style,
            padding=(0, 1)
        )

        # 使用 debug 级别显示（需要 -vv）
        self.logger.debug(panel)

    # ========== 适配方法 ==========

    def print(self, message: str) -> None:
        """打印普通消息。"""
        self.tui.text(message)


