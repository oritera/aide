"""
Event Display Adapter - 将事件转换为 Display 调用

订阅 EventBus，将事件转发给 AideDisplay

优化特性：
- 使用全局订阅 + 模式匹配，避免逐个注册
- 更简洁的事件处理逻辑
"""

from typing import Optional
from pydantic import BaseModel
from intent_core import EventBus, ToolCall, ToolResult
from intent_core.models import (
    ExecutionStartEvent,
    ExecutionCompleteEvent,
    NodeStartEvent,
    NodeInputEvent,
    NodeOutputEvent,
    ConversationTurnStartEvent,
    ToolCallPartEvent,
    ToolReturnPartEvent,
    ModelResponseCompleteEvent,
    ConversationTurnCompleteEvent,
    IntentNodeStartEvent,
    IntentNodeResultEvent,
    ErrorEvent,
    RaiseEvent,
    PanicEvent,
    UserAbortEvent,
    SkipNodeEvent,
    PauseProgressEvent,
    ResumeProgressEvent,
)
from aide.cli.display import AideDisplay


class EventDisplayAdapter:
    """
    事件显示适配器

    将 EventBus 的事件转换为 AideDisplay 的方法调用

    优化设计：
    - 使用全局订阅而不是为每种事件类型单独注册
    - 使用模式匹配统一处理事件
    """

    def __init__(self, display: AideDisplay, event_bus: EventBus):
        """
        初始化适配器

        Args:
            display: AideDisplay 实例
            event_bus: EventBus 实例
        """
        self.display = display
        self.event_bus = event_bus

        # 追踪节点信息以检测跳转
        self._last_node_name: Optional[str] = None

        # 使用全局订阅，接收所有事件
        self.event_bus.subscribe_all(self._handle_event)

    async def _handle_event(self, event: BaseModel) -> None:
        """
        统一事件处理入口（使用模式匹配）

        Args:
            event: 任意事件对象
        """
        match event:
            # Execution events
            case ExecutionStartEvent():
                self._on_execution_start(event)
            case ExecutionCompleteEvent():
                self._on_execution_complete(event)

            # Node events
            case NodeStartEvent():
                self._on_node_start(event)
            case NodeInputEvent():
                self._on_node_input(event)
            case NodeOutputEvent():
                self._on_node_output(event)

            # Agent events
            case ConversationTurnStartEvent():
                self._on_conversation_turn_start(event)
            case ToolCallPartEvent():
                self._on_tool_call(event)
            case ToolReturnPartEvent():
                self._on_tool_return(event)
            case ModelResponseCompleteEvent():
                self._on_response_complete(event)
            case ConversationTurnCompleteEvent():
                self._on_conversation_turn_complete(event)

            # IntentNode (起始节点) events
            case IntentNodeStartEvent():
                self._on_intent_node_start(event)
            case IntentNodeResultEvent():
                self._on_intent_node_result(event)

            # Error events
            case ErrorEvent():
                self._on_error_event(event)
            case RaiseEvent():
                self._on_raise_event(event)
            case PanicEvent():
                self._on_panic_event(event)

            # Control events
            case UserAbortEvent():
                self._on_user_abort(event)
            case SkipNodeEvent():
                self._on_skip_node(event)
            case PauseProgressEvent():
                self._on_pause_progress(event)
            case ResumeProgressEvent():
                self._on_resume_progress(event)

            case _:
                pass

    # ==================== Event Handlers ====================

    def _on_execution_start(self, event: ExecutionStartEvent) -> None:
        """处理执行开始事件"""
        self.display.start_execution(event.graph_name, event.total_steps)

    def _on_execution_complete(self, event: ExecutionCompleteEvent) -> None:
        """处理执行完成事件"""
        self.display._close_node_context()
        self.display.stop_execution()
        if event.success:
            self.display.show_success(event.step_count)
        else:
            self.display.show_error(event.error_message or "Unknown error", event.step_count)

    def _on_node_start(self, event: NodeStartEvent) -> None:
        """处理节点开始事件（含步骤进度：step/total、prev_node/next_node）"""
        self.display.update_step(
            event.step,
            event.total,
            event.node_name,
            event.prev_node,
            event.next_node,
        )
        if self._last_node_name is not None and self._last_node_name != event.node_name:
            self.display.show_node_transition(self._last_node_name, event.node_name)

        self._last_node_name = event.node_name
        self.display.show_node_start(
            event.node_id,
            event.node_name,
            event.node_type,
            event.step,
            event.total,
        )

    def _on_node_input(self, event: NodeInputEvent) -> None:
        """处理节点输入事件"""
        self.display.show_node_input(event.prompt)

    def _on_node_output(self, event: NodeOutputEvent) -> None:
        """处理节点输出事件"""
        self.display.show_node_output(event.output)

    def _on_conversation_turn_start(self, event: ConversationTurnStartEvent) -> None:
        """处理对话轮次开始事件"""
        pass

    def _on_tool_call(self, event: ToolCallPartEvent) -> None:
        """处理工具调用事件"""
        tool_call = ToolCall(
            tool_name=event.tool_name,
            args=event.args
        )
        self.display.show_tool_call(tool_call)

    def _on_tool_return(self, event: ToolReturnPartEvent) -> None:
        """处理工具返回事件"""
        tool_result = ToolResult(
            tool_name=event.tool_name,
            result=event.content
        )
        self.display.show_tool_result(tool_result)

    def _on_response_complete(self, event: ModelResponseCompleteEvent) -> None:
        """处理模型响应完成事件"""
        pass

    def _on_conversation_turn_complete(self, event: ConversationTurnCompleteEvent) -> None:
        """处理对话轮次完成事件"""
        pass

    def _on_intent_node_start(self, event: IntentNodeStartEvent) -> None:
        """处理起始节点（IntentNode）开始事件"""
        self.display.show_world_start(event.user_intent)

    def _on_intent_node_result(self, event: IntentNodeResultEvent) -> None:
        """处理起始节点（IntentNode）结果事件"""
        self.display.show_world_result(
            event.success,
            event.params,
            event.reasoning,
            event.error_message
        )

    def _render_error_panel(
        self,
        node_id: str,
        node_name: str,
        error_type: str,
        message: str,
        category: Optional[str],
        exception_type: Optional[str],
        stack_trace: Optional[str],
    ) -> None:
        from rich.panel import Panel
        from rich.text import Text

        error_text = Text.assemble(
            ("? ", "red bold"),
            ("错误: ", "red"),
            message,
            (" [", "dim"),
            (node_name, "yellow"),
            ("]", "dim")
        )
        self.display.logger.important(error_text)

        content_lines = [
            Text("节点错误", style="red bold"),
            Text(""),
            Text.assemble(("节点: ", "bold"), f"{node_name} ({node_id})"),
            Text.assemble(("类型: ", "bold"), error_type),
            Text.assemble(("消息: ", "bold"), message),
        ]

        if exception_type:
            content_lines.append(Text(""))
            content_lines.append(Text.assemble(("异常类型: ", "bold"), exception_type))

        if category:
            content_lines.append(Text.assemble(("错误类别: ", "bold"), category))

        if stack_trace:
            content_lines.append(Text(""))
            content_lines.append(Text("Python 堆栈跟踪:", style="bold"))
            content_lines.append(Text(""))
            content_lines.append(Text(stack_trace, style="dim"))

        content = Text("\n").join(content_lines)
        panel = Panel(content, border_style="red", title="错误详情")
        if stack_trace:
            self.display.logger.debug(panel)
        else:
            self.display.logger.info(panel)

    def _on_error_event(self, event: ErrorEvent) -> None:
        """处理系统错误事件"""
        self._render_error_panel(
            node_id=event.node_id,
            node_name=event.node_name,
            error_type="error",
            message=event.message,
            category=event.category,
            exception_type=event.exception_type,
            stack_trace=event.stack_trace,
        )

    def _on_raise_event(self, event: RaiseEvent) -> None:
        """处理可控异常事件"""
        self._render_error_panel(
            node_id=event.node_id,
            node_name=event.node_name,
            error_type="raise",
            message=event.execution_summary,
            category=event.reason,
            exception_type=None,
            stack_trace=None,
        )

    def _on_panic_event(self, event: PanicEvent) -> None:
        """处理不可恢复异常事件"""
        self._render_error_panel(
            node_id=event.node_id,
            node_name=event.node_name,
            error_type="panic",
            message=event.message,
            category=event.reason,
            exception_type=None,
            stack_trace=event.stack_trace,
        )

    def _on_user_abort(self, event: UserAbortEvent) -> None:
        """处理用户中止事件"""
        self.display.show_user_abort()

    def _on_skip_node(self, event: SkipNodeEvent) -> None:
        """处理跳过节点事件"""
        self.display.show_skip_node(event.node_name)

    def _on_pause_progress(self, event: PauseProgressEvent) -> None:
        """处理暂停进度事件"""
        self.display.pause_progress()

    def _on_resume_progress(self, event: ResumeProgressEvent) -> None:
        """处理恢复进度事件"""
        self.display.resume_progress()


