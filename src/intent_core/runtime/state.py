"""
Supervisor FSM State 和依赖管理

为 pydantic-graph Supervisor 执行器提供状态和依赖注入支持
"""

from __future__ import annotations

import inspect
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

# 运行时导入（避免 Pydantic 的前向引用错误）
from intent_core.models.agent import AgentResponse
from intent_core.models.checkpoint import CHECKPOINTS_KEY, Checkpoint
from intent_core.models.hooks import HookEvent, HookResult
from intent_core.runtime.context import IntentContext

from intent_core.models.constants import (
    CURRENT_NODE_TYPE_KEY,
    CURRENT_STEP_KEY,
    EVALUATE_MODE_KEY,
)
from intent_core.runtime.control import (
    apply_runtime_control_metadata,
    bind_runtime_control_to_mcp_url,
)
from intent_core.models.runtime_control import RuntimeControlScope
from intent_core.runtime.instance_port import RuntimeInstance
from intent_core.runtime.exceptions import (
    ErrorException,
    RaiseException,
    PanicException,
    ErrorCategory,
    RaiseReason,
)
from intent_core.models.node import NodeType, Node
from intent_core.models.graph import SubGraph
from intent_core.models.types import RuntimeMap, ToolFilter, ToolPolicy
from intent_core.runtime.oracle_function import (
    OracleFunction,
    OracleRuntimeDeps,
    make_recall_builtin,
)
from intent_core.runtime.event import EventBusLike
from intent_core.runtime.skills import SkillResolver
from intent_core.prompt_loader import PromptLoader
from intent_core.prompting import (
    PromptCompiler,
    PromptCompileContext,
    RuntimeToolContract,
)
from intent_core.runtime.exception_handler import ExceptionHandler
from intent_core.runtime.node_emitter import NodeEventEmitter
from intent_core.runtime.telemetry import activate_node, get_execution_id
from intent_core.runtime.instance_context import bind_instance_context
from intent_core.runtime import tool_registrar
from mtp.infra.registry import Registry
from mtp.runtime import ExecHook, Instance

if TYPE_CHECKING:
    from pydantic_graph import GraphRunContext

    from intent_core.models import ExecutionCompleteEvent, ExecutionResultEvent


_log = logging.getLogger(__name__)


def _effective_evaluate_mode(graph: SubGraph | None, action_node: Node) -> str:
    """Return the effective evaluate mode for *action_node* in *graph*.

    Resolution order:
    1. ``graph.metadata["evaluate_modes"][node_id]`` — per-node explicit.
    2. All configured modes being ``autoapprove`` — inherit.
    3. ``graph.metadata["default_evaluate_mode"]`` — graph default.
    4. ``"hitl"`` — conservative fallback.
    """
    if graph is None:
        return "hitl"
    evaluate_modes = graph.metadata.get("evaluate_modes")
    if isinstance(evaluate_modes, dict):
        explicit = evaluate_modes.get(action_node.id)
        if isinstance(explicit, str) and explicit:
            return explicit
        if evaluate_modes:
            modes = {v for v in evaluate_modes.values() if isinstance(v, str)}
            if modes == {"autoapprove"}:
                return "autoapprove"
    default = graph.metadata.get("default_evaluate_mode")
    return default if isinstance(default, str) and default else "hitl"


@runtime_checkable
class HookRuntimePort(Protocol):
    async def dispatch(self, event: HookEvent, payload: RuntimeMap) -> HookResult: ...
    def make_exec_hook(self) -> ExecHook: ...


async def flush_event_bus_safely(
    event_bus: EventBusLike | None,
    *,
    timeout: float = 5.0,
    poll_interval: float = 0.01,
    context: str = "",
) -> bool:
    """Best-effort EventBus drain that never aborts graph execution on timeout."""
    if event_bus is None:
        return True
    try:
        await event_bus.flush(timeout=timeout, poll_interval=poll_interval)
        return True
    except TimeoutError:
        suffix = f" ({context})" if context else ""
        _log.warning(
            "EventBus.flush timed out%s; continuing without blocking graph execution",
            suffix,
        )
        return False


class SupervisorState(BaseModel):
    """
    Supervisor FSM 的可变状态

    Supervisor FSM 是元级别的控制流，负责编排 APG 节点的执行
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    # 核心上下文
    apg_context: IntentContext  # 运行时键值存储
    apg_graph: SubGraph  # APG 图定义（从 YAML 加载）

    # APG 节点执行状态
    current_apg_node: Node  # 当前要执行的 APG 节点配置
    result_stack: list[AgentResponse] = Field(default_factory=list)  # 节点结果栈

    # 执行追踪
    current_step: int = 0  # 当前步骤数
    total_steps: int = 0  # 总步骤数
    has_error: bool = False  # 是否发生错误
    negation_attempts: int = 0  # dialectics 反思重试计数

    # 节点执行详情（按插入顺序保存）
    node_responses: dict[str, AgentResponse] = Field(default_factory=dict)
    node_prompts: dict[str, str] = Field(default_factory=dict)

    def record_step(self, node_id: str) -> None:
        """记录步骤执行"""
        self.apg_context.push_node(node_id)
        self.current_step += 1

    def check_step_limit(self) -> None:
        """Raise if execution has exceeded max_steps."""
        max_steps = self.apg_graph.max_steps or 0
        if max_steps > 0 and self.current_step > max_steps:
            raise RaiseException.create(
                reason=RaiseReason.PATH_EXHAUSTED,
                execution_summary=f"Execution exceeded max_steps limit ({self.current_step}/{max_steps})",
                node_id=(
                    self.current_apg_node.id if self.current_apg_node else "unknown"
                ),
                node_name=(
                    self.current_apg_node.name if self.current_apg_node else "Unknown"
                ),
            )

    def previous_node(self) -> str | None:
        """获取上一个执行节点ID"""
        path = self.apg_context.node_stack
        if len(path) < 2:
            return None
        return path[-2]

    def next_node(self, node_id: str) -> str | None:
        """获取当前节点的默认下一个节点ID"""
        edges = self.apg_graph.get_outgoing_edges(node_id)
        if not edges:
            return None
        return edges[0].to_node

    def record_error(self) -> None:
        """记录错误状态。"""
        self.has_error = True

    def push_result(self, result: AgentResponse) -> None:
        self.result_stack.append(result)

    def last_result(self) -> AgentResponse | None:
        if not self.result_stack:
            return None
        return self.result_stack[-1]

    def execution_failed(self, result: AgentResponse | None = None) -> bool:
        """Return True when execution observed any runtime/node error."""
        if self.has_error:
            return True
        return bool(result and result.error)

    def execution_error_message(
        self,
        result: AgentResponse | None = None,
        fallback: str | None = None,
    ) -> str | None:
        """Return a non-empty error message when execution failed."""
        if result and result.error:
            message = result.error.strip()
            if message:
                return message
        if fallback:
            message = fallback.strip()
            if message:
                return message
        if self.has_error:
            return (
                type(result).__name__
                if result is not None and type(result).__name__ != "AgentResponse"
                else "Execution failed"
            )
        return None

    @staticmethod
    def _is_empty_payload(value: object) -> bool:
        if value is None:
            return True
        if isinstance(value, (dict, list, tuple, set, frozenset, str, bytes)):
            return len(value) == 0
        return False

    def last_meaningful_result(self) -> AgentResponse | None:
        for result in reversed(self.result_stack):
            if result.message:
                return result
            if not self._is_empty_payload(result.data):
                return result
        return None

    def last_action_result(self) -> AgentResponse | None:
        """Return the response from the last ACTION node in execution_path.

        Walks the execution path backwards and returns the first response
        from an ACTION-type node, skipping INTENTION/EVALUATION/RESULT nodes.
        Falls back to ``last_meaningful_result()`` if no ACTION node found.
        """
        node_map = {n.id: n for n in self.apg_graph.nodes}
        for node_id in reversed(self.apg_context.execution_path()):
            node = node_map.get(node_id)
            if node is not None and node.type == NodeType.ACTION:
                resp = self.node_responses.get(node_id)
                if resp is not None:
                    return resp
        return self.last_meaningful_result()

    def record_response(self, node_id: str, agent_response: AgentResponse) -> None:
        """记录节点响应（按插入顺序）。"""
        self.node_responses[node_id] = agent_response

    def record_prompt(self, node_id: str, prompt: str) -> None:
        """Record the compiled prompt used for the latest node execution."""
        self.node_prompts[node_id] = prompt

    # ------------------------------------------------------------------
    # Delegated: event publishing → NodeEventEmitter
    # ------------------------------------------------------------------

    def _emitter(self, bus: EventBusLike) -> NodeEventEmitter:
        """Lazily wrap the event bus in a NodeEventEmitter."""
        return NodeEventEmitter(bus)

    def publish_node_start(
        self,
        event_bus: EventBusLike,
        node_id: str,
        node_name: str,
        node_type: str,
        prev_node: str | None = None,
        next_node: str | None = None,
    ) -> None:
        self._emitter(event_bus).node_start(
            node_id,
            node_name,
            node_type,
            self.current_step,
            self.total_steps,
            prev_node,
            next_node,
        )

    def publish_node_input(
        self, event_bus: EventBusLike, node_id: str, prompt: str
    ) -> None:
        self._emitter(event_bus).node_input(node_id, prompt)

    def publish_node_output(
        self, event_bus: EventBusLike, node_id: str, output: AgentResponse
    ) -> None:
        self._emitter(event_bus).node_output(node_id, output)

    def publish_node_graph_completion(
        self,
        event_bus: EventBusLike,
        apg_node: Node,
        agent_response: AgentResponse,
    ) -> None:
        self._emitter(event_bus).node_graph_completed(apg_node, agent_response)

    def publish_intent_node_start(
        self, event_bus: EventBusLike, user_intent: str
    ) -> None:
        self._emitter(event_bus).intent_node_start(user_intent)

    def publish_intent_node_result(
        self,
        event_bus: EventBusLike,
        success: bool,
        params: RuntimeMap,
        reasoning: str,
        error_message: str | None = None,
    ) -> None:
        self._emitter(event_bus).intent_node_result(
            success, params, reasoning, error_message
        )

    def handle_intent_node_start(
        self, event_bus: EventBusLike, user_intent: str
    ) -> None:
        self.apg_context.set_user_intent(user_intent)
        self.publish_intent_node_start(event_bus, user_intent)

    def handle_intent_node_result(
        self,
        event_bus: EventBusLike,
        agent_response: AgentResponse,
        params: RuntimeMap,
    ) -> None:
        error_message = None
        if agent_response.error:
            error_message = (
                agent_response.error or "Intent node intention execution failed"
            )
        self.publish_intent_node_result(
            event_bus,
            success=not agent_response.error,
            params=params,
            reasoning=agent_response.message or "",
            error_message=error_message,
        )

    # ------------------------------------------------------------------
    # Delegated: exception handling → ExceptionHandler
    # ------------------------------------------------------------------

    def _exception_handler(self) -> ExceptionHandler:
        return ExceptionHandler(self)

    def execution_path(self) -> list[str]:
        """Satisfy StateCallback protocol for ExceptionHandler."""
        return self.apg_context.execution_path()

    def error(self, error_exc: "ErrorException") -> tuple[BaseModel, AgentResponse]:
        return self._exception_handler().error(error_exc)

    def raise_(self, raise_exc: "RaiseException") -> tuple[BaseModel, AgentResponse]:
        return self._exception_handler().raise_(raise_exc)

    def panic(self, panic_exc: "PanicException") -> tuple[BaseModel, AgentResponse]:
        return self._exception_handler().panic(panic_exc)

    def handle_exception(
        self,
        exc: Exception,
        *,
        category: "ErrorCategory",
        node_id: str,
        node_name: str,
    ) -> tuple[BaseModel, AgentResponse]:
        return self._exception_handler().handle_exception(
            exc, category=category, node_id=node_id, node_name=node_name
        )

    def complete(
        self, result: "AgentResponse", error_message: str | None
    ) -> "ExecutionCompleteEvent":
        from intent_core.models import ExecutionCompleteEvent

        status = (
            "suspended"
            if getattr(result, "status", "") == "suspended"
            else ("failed" if self.execution_failed(result) else "completed")
        )
        success = status != "failed"
        return ExecutionCompleteEvent(
            step_count=self.current_step,
            success=success,
            error_message=error_message,
            status=status,
        )

    def result(
        self, result: "AgentResponse", session_id: str, context_file: str
    ) -> "ExecutionResultEvent":
        from intent_core.models import ExecutionResultEvent

        result.execution_path = self.apg_context.execution_path()
        status = (
            "suspended"
            if getattr(result, "status", "") == "suspended"
            else ("failed" if self.execution_failed(result) else "completed")
        )
        return ExecutionResultEvent(
            success=status != "failed",
            status=status,
            message=result.message,
            final_block=None,
            context=self.apg_context.snapshot(),
            execution_path=self.apg_context.execution_path(),
            node_responses=dict(self.node_responses),
            session_id=session_id,
            context_file=context_file,
        )

    @staticmethod
    def error_exc(
        *,
        category: "ErrorCategory",
        message: str,
        node_id: str,
        node_name: str,
        exception_type: str | None = None,
        stack_trace: str | None = None,
    ) -> "ErrorException":
        return ExceptionHandler.error_exc(
            category=category,
            message=message,
            node_id=node_id,
            node_name=node_name,
            exception_type=exception_type,
            stack_trace=stack_trace,
        )

    async def run_action_node(
        self,
        ctx: "GraphRunContext",
        apg_node: "Node",
        *,
        role_prompt: str | None = None,
    ) -> "AgentResponse":
        return await self._run_node(
            ctx,
            apg_node,
            role_prompt=role_prompt,
        )

    # run_evaluation_node removed — EvalNode in nodes.py handles evaluation
    # as a dialectics approval loop, not as a separate node execution.

    async def _drain_input_channel(self, ctx: "GraphRunContext") -> None:
        """从输入通道消费所有待处理事件，分发到对应处理逻辑"""
        bus = ctx.deps.event_bus
        if bus.input_channel is None:
            return

        from intent_core.models.event import (
            UserInputEvent,
            ParamInputEvent,
            AbortInputEvent,
            SkipInputEvent,
        )

        events = bus.input_channel.drain()
        for event in events:
            if isinstance(event, UserInputEvent):
                self.apg_context.add_user_input(event.content)
            elif isinstance(event, ParamInputEvent):
                self.apg_context.heap.update(event.params)
            elif isinstance(event, AbortInputEvent):
                from intent_core.models.event import UserAbortEvent

                bus.publish(UserAbortEvent(reason=event.reason))
                raise KeyboardInterrupt(event.reason or "User abort via InputChannel")
            elif isinstance(event, SkipInputEvent):
                from intent_core.models.event import SkipNodeEvent

                node_name = (
                    self.current_apg_node.name if self.current_apg_node else "unknown"
                )
                bus.publish(SkipNodeEvent(node_name=node_name))
                raise StopIteration("Skip via InputChannel")

    def _store_node_output(
        self,
        ctx: "GraphRunContext",
        apg_node: "Node",
        agent_response: "AgentResponse",
        oracle_deps: OracleRuntimeDeps,
    ) -> None:
        """Store structured data in heap; reasoning stays in node_responses.

        Only ``dict``-shaped data goes into ``heap[node_id]``.
        Natural-language message is already in ``node_responses`` via
        ``push_result()`` — no need to duplicate in heap.
        """
        if agent_response.data is not None:
            self.apg_context.heap[apg_node.id] = agent_response.data
        ctx.deps.build_context(self.apg_context)

    @staticmethod
    async def _dispatch_hook(
        hooks: HookRuntimePort | None,
        event: HookEvent,
        payload: RuntimeMap,
    ) -> tuple[str, str, RuntimeMap]:
        """Dispatch a hook event, returning (action, reason, data). No-op when hooks is None."""
        if hooks is None:
            return "continue", "", {}
        hr = await hooks.dispatch(event, payload)
        return hr.action.value, hr.reason, hr.data

    def _take_checkpoints(self) -> list[Checkpoint]:
        """Pop typed checkpoints from the IntentContext mailbox."""
        return self.apg_context.take_list(CHECKPOINTS_KEY)

    @staticmethod
    def _tool_symbols_from_instance(instance: RuntimeInstance | None) -> set[str]:
        builtins = getattr(instance, "builtins", {}) if instance is not None else {}
        if not isinstance(builtins, dict):
            return set()
        return {str(name).strip() for name in builtins.keys() if str(name).strip()}

    @staticmethod
    def _tool_contracts_from_instance(
        instance: RuntimeInstance | None,
        symbols: set[str],
    ) -> list[RuntimeToolContract]:
        builtins = getattr(instance, "builtins", {}) if instance is not None else {}
        if not isinstance(builtins, dict):
            return []
        contracts: list[RuntimeToolContract] = []
        for name in sorted(symbols):
            value = builtins.get(name)
            if not callable(value):
                continue
            signature = inspect.signature(value, eval_str=True)
            description = inspect.getdoc(value) or ""
            contracts.append(
                RuntimeToolContract(
                name=name,
                signature=f"{name}{signature}",
                description=description,
                )
            )
        return contracts

    async def _run_node(
        self,
        ctx: "GraphRunContext",
        apg_node: "Node",
        *,
        role_prompt: str | None,
    ) -> "AgentResponse":
        bus = ctx.deps.event_bus
        hooks = ctx.deps._hooks_port()
        self.apg_context.current_node_id = apg_node.id
        self.record_step(apg_node.id)
        self.check_step_limit()
        ctx.deps.request_metadata[CURRENT_STEP_KEY] = self.current_step
        ctx.deps.request_metadata[CURRENT_NODE_TYPE_KEY] = apg_node.type.value
        ctx.deps.request_metadata[EVALUATE_MODE_KEY] = _effective_evaluate_mode(
            self.apg_graph,
            apg_node,
        )
        prev_node = self.previous_node()
        next_node = self.next_node(apg_node.id)

        edges = self.apg_graph.get_outgoing_edges(apg_node.id)
        emitter = self._emitter(bus)
        with activate_node(apg_node.id, apg_node.name, apg_context=self.apg_context):
            emitter.node_graph_started(
                apg_node, self.current_step, self.total_steps, prev_node, next_node
            )
            emitter.node_start(
                apg_node.id,
                apg_node.name,
                apg_node.type.value,
                self.current_step,
                self.total_steps,
                prev_node,
                next_node,
            )

            oracle_deps = ctx.deps.build_model(
                self.apg_context, apg_node, self.apg_graph
            )
            tool_symbols = self._tool_symbols_from_instance(oracle_deps.instance)
            prompt_tool_symbols = {
                name
                for name in tool_symbols
                if name not in {"heap", "reasoning", "recall"}
            }
            task_tool_contracts = self._tool_contracts_from_instance(
                oracle_deps.instance,
                prompt_tool_symbols,
            )

            graph_skills_value = self.apg_graph.metadata.get("skills")
            graph_skills = (
                [str(name) for name in graph_skills_value]
                if isinstance(graph_skills_value, list)
                else []
            )
            node_skills_value = apg_node.metadata.get("skills")
            node_skills = (
                [str(name) for name in node_skills_value]
                if isinstance(node_skills_value, list)
                else []
            )
            skill_names = list(
                dict.fromkeys(name for name in [*graph_skills, *node_skills] if name)
            )
            emitter.skill_events(apg_node, skill_names, ctx.deps.skill_resolver)

            # Drain pending input events before prompt compilation
            await self._drain_input_channel(ctx)

            # Intercept user inputs: bypass compiler, inject as independent user messages
            injected_messages = self.apg_context.take_pending_inputs()
            if injected_messages:
                oracle_deps.user_messages = injected_messages

            try:
                task_tools_value = self.apg_graph.metadata.get("task_tools")
                task_tools = (
                    [str(name) for name in task_tools_value]
                    if isinstance(task_tools_value, list)
                    else []
                )
                prompt = await ctx.deps.compiler.compile(
                    PromptCompileContext(
                        mode="user",
                        node=apg_node,
                        edges=edges,
                        graph=self.apg_graph,
                        intent_context=self.apg_context,
                        config_root=ctx.deps.workspace_path,
                        workspace=ctx.deps.workspace_path,
                        resource_root=ctx.deps.resource_root,
                        skill_resolver=ctx.deps.skill_resolver,
                        prompt_loader=ctx.deps.prompt_loader,
                        task_tools=task_tools,
                        task_tool_contracts=task_tool_contracts,
                        previous_action_result=self.last_action_result(),
                        extra={
                            "request_metadata": ctx.deps.request_metadata,
                            "tool_symbols": sorted(prompt_tool_symbols),
                        },
                    ),
                )

                # Hook: before_node (can block/modify prompt)
                action, reason, data = await self._dispatch_hook(
                    hooks,
                    HookEvent.BEFORE_NODE,
                    {
                        "node_id": apg_node.id,
                        "node_name": apg_node.name,
                        "node_type": apg_node.type.value,
                        "prompt": prompt,
                    },
                )
                if action == "block":
                    agent_response = AgentResponse(data={}, error=f"Blocked: {reason}")
                    self.publish_node_output(
                        bus, node_id=apg_node.id, output=agent_response
                    )
                    self.publish_node_graph_completion(bus, apg_node, agent_response)
                    self.record_response(apg_node.id, agent_response)
                    self.record_error()
                    return agent_response
                if action == "modify" and "prompt" in data:
                    modified_prompt = data["prompt"]
                    if isinstance(modified_prompt, str):
                        prompt = modified_prompt

                # Prepend hidden context to node prompt if available
                context_prompt = ctx.deps.context_prompt
                full_user_prompt = (
                    f"{context_prompt}\n\n{prompt}" if context_prompt else prompt
                )

                if apg_node.type == NodeType.ACTION:
                    llm_mode = "action"
                elif apg_node.type == NodeType.RESULT:
                    llm_mode = "result"
                else:
                    llm_mode = "intention"
                system_prompt = ctx.deps.oracle.resolve_system_prompt(
                    role_prompt=role_prompt,
                    system_prompt_override=ctx.deps.system_prompt,
                    mode=llm_mode,
                )
                emitter.dump_llm_prompt(
                    metadata=ctx.deps.request_metadata,
                    node=apg_node,
                    prompt=full_user_prompt,
                    system_prompt=system_prompt,
                    role_prompt=role_prompt,
                    user_messages=list(oracle_deps.user_messages),
                    mode=llm_mode,
                    graph_name=self.apg_graph.name,
                    step=self.current_step,
                )

                self.record_prompt(apg_node.id, prompt)
                emitter.node_input(node_id=apg_node.id, prompt=prompt)

                checkpoints: list[Checkpoint] = []
                try:
                    # Pure prompt-driven checkpointing: execute the node once,
                    # then consume whatever checkpoint artifacts were actually
                    # produced. Runtime does not enforce checkpoint emission.
                    agent_response = await ctx.deps.oracle.action(
                        user_prompt=full_user_prompt,
                        role_prompt=role_prompt,
                        system_prompt_override=ctx.deps.system_prompt,
                        deps=oracle_deps,
                        mode=llm_mode,
                        allow_tools=apg_node.type == NodeType.ACTION,
                    )
                    await flush_event_bus_safely(
                        bus,
                        timeout=5.0,
                        poll_interval=0.01,
                        context=f"node={apg_node.id}:attempt=1",
                    )
                    checkpoints = self._take_checkpoints()
                except RaiseException:
                    # Checkpoint no longer triggers early exit. Re-raise all
                    # RaiseExceptions — they come from other control flows.
                    raise
                except (ErrorException, PanicException):
                    raise
                except Exception as e:
                    error_exc = ErrorException.from_exception(
                        exc=e,
                        category=ErrorCategory.AI_INVOCATION,
                        node_id=apg_node.id,
                        node_name=apg_node.name,
                    )
                    emitter.node_graph_completed(
                        apg_node,
                        AgentResponse(data={}, error=error_exc.message),
                    )
                    raise error_exc
            except (ErrorException, RaiseException, PanicException):
                raise
            except Exception as e:
                error_exc = ErrorException.from_exception(
                    exc=e,
                    category=ErrorCategory.CONTEXT_MANAGEMENT,
                    node_id=apg_node.id,
                    node_name=apg_node.name,
                )
                emitter.node_graph_completed(
                    apg_node,
                    AgentResponse(data={}, error=error_exc.message),
                )
                raise error_exc

        # Collect any checkpoints submitted during this action.
        # Re-insert them into mailbox for EvalNode consumption.
        # The AgentResponse is preserved — it represents the LLM's true output.
        if checkpoints:
            for cp in checkpoints:
                self.apg_context.append(CHECKPOINTS_KEY, cp)

        self._store_node_output(ctx, apg_node, agent_response, oracle_deps)

        emitter.node_output(node_id=apg_node.id, output=agent_response)
        emitter.node_graph_completed(apg_node, agent_response)

        # Hook: after_node (read-only)
        await self._dispatch_hook(
            hooks,
            HookEvent.AFTER_NODE,
            {
                "node_id": apg_node.id,
                "node_name": apg_node.name,
            "output": str(agent_response.data)[:500],
            "error": agent_response.error or "",
            },
        )

        # Approval is handled by EvalNode (unified gate).
        # No per-node approval in _run_node — EvalNode reads
        # Evaluate metadata is injected into request_metadata by PatternExecutor.

        self.record_response(apg_node.id, agent_response)

        if agent_response and agent_response.error:
            self.record_error()

        return agent_response


class SupervisorDeps(BaseModel):
    """
    Supervisor 依赖注入容器

    提供 Supervisor 节点执行所需的所有依赖
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    oracle: OracleFunction  # Agent adapter
    compiler: PromptCompiler  # Prompt 编译器
    event_bus: EventBusLike  # 事件总线 / request-aware bus
    python_instance: RuntimeInstance | None = Field(default=None, exclude=True)
    oracle_deps: OracleRuntimeDeps | None = Field(default=None, exclude=True)
    registry: Registry | None = Field(default=None, exclude=True)
    hooks: HookRuntimePort | None = Field(default=None, exclude=True)
    skill_resolver: "SkillResolver | None" = Field(default=None, exclude=True)
    system_prompt: str | None = Field(default=None, exclude=True)
    context_prompt: str | None = Field(default=None, exclude=True)
    workspace_path: Path | None = Field(default=None, exclude=True)
    resource_root: Path | None = Field(default=None, exclude=True)
    prompt_loader: PromptLoader | None = Field(default=None, exclude=True)
    request_metadata: RuntimeMap = Field(default_factory=dict, exclude=True)
    tool_policy: ToolPolicy | None = Field(default=None, exclude=True)

    @staticmethod
    def _context_mode(graph: SubGraph) -> str:
        return str(graph.metadata.get("context_mode") or "continuous")

    def _registry_port(self) -> Registry | None:
        return self.registry

    def _hooks_port(self) -> HookRuntimePort | None:
        return self.hooks

    def _effective_registry(self) -> Registry:
        registry = self._registry_port()
        if registry is not None:
            ns_list = registry.list_namespaces()
            _log.debug(
                "effective_registry: using explicit registry (%d ns: %s)",
                len(ns_list),
                ", ".join(sorted(ns_list)),
            )
            return registry
        from mtp.infra import get_registry

        registry = get_registry()
        ns_list = registry.list_namespaces()
        _log.debug(
            "effective_registry: fallback to get_registry() (%d ns: %s)",
            len(ns_list),
            ", ".join(sorted(ns_list)),
        )
        return registry

    @staticmethod
    def _tool_symbol_names(registry: Registry) -> set[str]:
        return tool_registrar.tool_symbol_names(registry)

    def _scoped_instance(
        self,
        source: RuntimeInstance | None,
        *,
        registry: Registry,
    ) -> RuntimeInstance:
        """Clone runtime state while dropping previously registered MTP tools.

        Shares the same shell so that user-defined variables persist across
        node executions within one session.  Only tool symbols from the
        *previous* node are removed in-place before the caller re-registers
        the tools needed by the next node.
        """
        if source is None:
            return Instance()
        if not isinstance(source, Instance):
            return source

        instance = Instance(
            heap=source.heap,
            notebook_path=source.notebook_path,
            exec_hook=source.exec_hook,
            description=source.description,
            tool_result_limit=source.tool_result_limit,
        )
        instance._shell = source._shell
        instance._notebook = source._notebook
        instance._locks = source._locks
        instance._exec_lock = source._exec_lock
        instance._held_locks = set(source._held_locks)
        instance.set_exec_cwd_override(source._exec_cwd_override)
        instance._context_registry = getattr(source, "_context_registry", None)
        instance._blocked_tool_names = set(
            getattr(source, "_blocked_tool_names", set())
        )

        # Remove stale tool symbols from the shared shell namespace;
        # the caller will re-register the correct tool set for the next node.
        tool_symbols = self._tool_symbol_names(registry)
        for name in tool_symbols:
            instance._shell.user_ns.pop(name, None)
        instance.builtins = {}
        return instance

    def build_instance(self, context: IntentContext | None = None) -> OracleRuntimeDeps:
        from mtp.infra import reset_context_registry, set_context_registry

        registry = self._effective_registry()
        source_instance = (
            context.instance if context is not None else self.python_instance
        )
        if context is not None and registry is not None:
            instance = self._scoped_instance(source_instance, registry=registry)
            context.build_python_instance(instance)
        else:
            instance = source_instance or Instance()
            if context is not None:
                instance = context.build_python_instance(instance)
        token = set_context_registry(registry)
        try:
            if registry.get_namespace("mtp") is not None:
                instance.use("mtp", toolsets=["fs", "job", "web", "tool"])
        finally:
            reset_context_registry(token)

        # Inject exec_hook from HookRegistry if available
        hooks = self._hooks_port()
        if hooks is not None and instance.exec_hook is None:
            instance.exec_hook = hooks.make_exec_hook()
        self.python_instance = instance
        if self.oracle_deps and self.oracle_deps.instance is instance:
            deps = self.oracle_deps
        else:
            deps = OracleRuntimeDeps(instance=instance, oracle=self.oracle)

            instance.register_builtin("heap", instance.heap)
            # Register recall builtin when tracer is available
            if context is not None and context.tracer is not None:
                instance.register_builtin("recall", make_recall_builtin(context.tracer))
            self.oracle_deps = deps
        return deps

    def _register_mtp_tools(
        self,
        instance: RuntimeInstance,
        tool_filter: ToolFilter | None = None,
        *,
        registry: Registry | None = None,
    ) -> None:
        active_registry = registry or self._effective_registry()
        tool_registrar.register_mtp_tools(instance, active_registry, tool_filter)

    @staticmethod
    def _filtered_registry(
        registry: Registry | None,
        tool_filter: ToolFilter | None,
    ) -> Registry | None:
        return tool_registrar.filtered_registry(registry, tool_filter)

    @staticmethod
    def _default_tool_filter_for_node(node: Node) -> ToolFilter | None:
        return tool_registrar.default_tool_filter_for_node(node)

    @staticmethod
    def _hidden_builtin_tools_for_node(
        node: Node, *, evaluate_mode: str = ""
    ) -> set[str]:
        return tool_registrar.hidden_builtin_tools_for_node(
            node, evaluate_mode=evaluate_mode
        )

    def _effective_tool_policy_for_node(
        self,
        node: Node,
        *,
        evaluate_mode: str = "",
    ) -> ToolPolicy:
        base = self.tool_policy or ToolPolicy()
        node_policy = ToolPolicy(
            hidden_builtins=self._hidden_builtin_tools_for_node(
                node,
                evaluate_mode=evaluate_mode,
            ),
        )
        return base.merge(node_policy)

    @staticmethod
    def _prune_instance_tools(instance: RuntimeInstance, names: set[str]) -> None:
        if not names:
            return
        for name in names:
            instance.builtins.pop(name, None)
            shell = getattr(instance, "_shell", None)
            user_ns = getattr(shell, "user_ns", None)
            if isinstance(user_ns, dict):
                user_ns.pop(name, None)

    def build_context(self, context: IntentContext) -> None:
        instance = self.python_instance
        if not instance:
            return
        context.instance = instance

    def build_model(
        self,
        context: IntentContext,
        node: Node,
        graph: SubGraph,
    ) -> OracleRuntimeDeps:
        deps = self.build_instance(context)
        active_registry = self._effective_registry()
        base_policy = self.tool_policy or ToolPolicy()
        if base_policy.hidden_tools:
            active_registry = (
                tool_registrar.registry_without_tools(
                active_registry,
                base_policy.hidden_tools,
                )
                or active_registry
            )
        tool_filter = self._default_tool_filter_for_node(node)
        filtered_registry = self._filtered_registry(active_registry, tool_filter)

        self._register_mtp_tools(
            deps.instance,
            tool_filter=tool_filter,
            registry=filtered_registry,
        )
        tool_policy = self._effective_tool_policy_for_node(
            node,
            evaluate_mode=str(self.request_metadata.get(EVALUATE_MODE_KEY) or ""),
        )
        self._prune_instance_tools(deps.instance, set(tool_policy.hidden_builtins))
        if isinstance(deps.instance, Instance):
            deps.instance._blocked_tool_names = set(tool_policy.hidden_builtins)

        builtins: RuntimeMap = {}
        if self._context_mode(graph) == "isolated":
            deps.instance.heap = dict(builtins)
        else:
            deps.instance.heap.update(builtins)
        for name, model in context.models.items():
            builtins.setdefault(name, model)
        deps.registry = filtered_registry
        if isinstance(deps.instance, Instance):
            deps.instance._context_registry = filtered_registry
        metadata = self.request_metadata
        deps.session_id = str(metadata.get("session_id") or "")
        execution_id = get_execution_id() or ""
        task_tools_value = graph.metadata.get("task_tools")
        task_tools = (
            [str(name) for name in task_tools_value if str(name).strip()]
            if isinstance(task_tools_value, list)
            else []
        )
        control_scope = RuntimeControlScope(
            channel=str(metadata.get("channel") or ""),
            session_id=str(metadata.get("session_id") or ""),
            execution_id=execution_id,
            node_id=node.id,
            node_name=node.name,
            node_type=node.type,
            step=int(metadata.get(CURRENT_STEP_KEY) or 0),
            evaluate_mode=str(metadata.get(EVALUATE_MODE_KEY) or ""),
            workspace_name=str(metadata.get("workspace_name") or ""),
            task_id=str(metadata.get("task_id") or ""),
            task_name=str(metadata.get("task_name") or ""),
            task_tools=task_tools,
        )
        apply_runtime_control_metadata(metadata, control_scope)
        base_mcp_url = getattr(self.oracle.agent, "mcp_url", None)
        if isinstance(base_mcp_url, str) and base_mcp_url:
            deps.mcp_url = bind_runtime_control_to_mcp_url(base_mcp_url, control_scope)
        else:
            deps.mcp_url = None
        bind_instance_context(
            deps.instance,
            request_metadata=metadata,
            apg_context=context,
            execution_id=execution_id,
            node_id=node.id,
            node_name=node.name,
        )
        return deps

    def build_evaluation_model(
        self,
        context: IntentContext,
        action_node: Node,
        graph: SubGraph,
    ) -> OracleRuntimeDeps:
        """Build a review-only runtime surface for EvalNode dialectics."""
        deps = self.build_model(
            context,
            Node(
                id=action_node.id,
                type=NodeType.EVALUATION,
                name=action_node.name,
                prompt=action_node.prompt,
            ),
            graph,
        )
        deps.prefer_bound_runtime_tools = True
        return deps
