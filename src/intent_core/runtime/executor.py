"""
Pattern 执行器 - 基于 Supervisor FSM

使用 pydantic-graph 实现 Supervisor FSM，负责编排 Pattern 节点的执行
AI-first FSM cycle: IntentNode → EvalNode → RunNode → EvalNode → ...
错误通过异常事件统一处理，携带完整的 Python 异常堆栈
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from intent_config.paths import AIDE_WORKSPACE_DIRNAME
from pydantic import BaseModel
from pydantic_graph import Graph

from intent_core.models.graph import SubGraph
from intent_core.models.node import Node
from intent_core.models.intent import IntentInput
from intent_core.models.checkpoint import Checkpoint
from intent_core.models.types import JsonObject, RuntimeMap
from intent_core.prompt_loader import PromptLoader
from intent_core.prompting import PromptCompiler
from intent_core.tracing.record import Recorder
from intent_core.tracing.models import EventRecord
from intent_core.runtime.compiler import create_node_compiler
from intent_core.executor import Executor as BaseAgent
from intent_core.runtime.context import IntentContext
from mtp.runtime import Instance
from intent_core.runtime.state import HookRuntimePort, SupervisorState, SupervisorDeps
from intent_core.models.agent import AgentResponse
from intent_core.runtime.nodes import IntentNode, RunNode, EvalNode, EndNode
from intent_core.runtime.exceptions import ErrorCategory
from intent_core.runtime.oracle_function import OracleFunction
from intent_core.runtime.event import EventBusLike
from intent_core.runtime.telemetry import activate_execution, publish_execution_graph_event
from intent_core.tracing.models import EventSink

if TYPE_CHECKING:
    from intent_core.models.types import ToolPolicy
    from intent_core.runtime.event import EventHandler
    from intent_core.runtime.skills import SkillResolver

logger = logging.getLogger(__name__)


def _new_runtime_instance(
    *,
    heap: dict[str, object] | None = None,
    session_id: str,
    exec_hook: object | None = None,
) -> Instance:
    """Create a local runtime instance with the same explicit fields used by
    session-scoped runtimes.
    """
    return Instance(
        heap={} if heap is None else heap,
        session_id=session_id,
        notebook_mode="session",
        notebook_path=None,
        serialize_exec=True,
        exec_hook=exec_hook,
    )


class GraphRunner:
    """
    基于 Supervisor FSM 的 APG 执行器

    Supervisor FSM 是元级别的控制流，负责编排 APG 节点的执行
    """

    def __init__(
        self,
        graph: SubGraph | None = None,
        agent: BaseAgent | None = None,
        event_bus: EventBusLike | None = None,
        *,
        graph_path: str | Path | None = None,
        context_file: Path | None = None,
        interactive: bool = False,
        input_channel: bool = False,
        hooks: HookRuntimePort | None = None,
        workspace_path: Path | None = None,
        resource_root: Path | None = None,
        graph_base_path: Path | None = None,
        prompt_compiler: PromptCompiler | None = None,
        prompt_loader: PromptLoader | None = None,
        system_prompt: str | None = None,
        context_prompt: str | None = None,
        request_metadata: RuntimeMap | None = None,
        tool_policy: "ToolPolicy | None" = None,
        session_manager: EventSink | None = None,
        resume: bool = False,
        checkpoint_resume: Checkpoint | None = None,
        skill_resolver: "SkillResolver | None" = None,
    ):
        """
        初始化执行器

        Args:
            graph: 已解析的 SubGraph 对象
            agent: AI Agent实例（None时自动通过config_manager创建PydanticExecutor）
            event_bus: 事件总线（None时自动创建）
            graph_path: APG YAML 文件路径（与 graph 二选一）
            context_file: Context持久化文件路径
            resume: 是否从checkpoint恢复执行
            interactive: 是否启用交互式模式
            input_channel: 是否创建反向输入通道
        """
        if graph is not None and graph_path is not None:
            raise ValueError("graph and graph_path are mutually exclusive")
        if graph is None and graph_path is None:
            raise ValueError("either graph or graph_path is required")

        if graph_path is not None:
            from intent_core.parser.apg_parser import PatternParser
            graph = PatternParser.parse_file(graph_path)
            if graph_base_path is None:
                graph_base_path = Path(graph_path).resolve().parent

        # Auto-create EventBus
        self._owns_event_bus = (event_bus is None)
        if event_bus is None:
            from intent_core.runtime.event import EventBus
            event_bus = EventBus()

        # agent is required — resource discovery belongs in the claw layer
        if agent is None:
            raise ValueError(
                "agent (Executor) is required. "
                "Create one via intent_claw or intent_core.executor.factory "
                "before constructing GraphRunner."
            )

        self.graph = graph
        self.graph.build_models()
        graph_registry = self.graph.build_registry(base_path=graph_base_path)
        self.agent = agent
        self.event_bus = event_bus

        # Ensure agent always has event_bus — prevents silent event loss
        self.agent.event_bus = event_bus
        self.interactive = interactive

        # Create InputChannel when interactive or explicitly requested
        self.input_channel = None
        if interactive or input_channel:
            self.input_channel = event_bus.create_input_channel()

        # 初始化事件记录器
        recorder_session_id = ""
        if request_metadata is not None:
            session_id = request_metadata.get("session_id")
            if isinstance(session_id, str) and session_id:
                recorder_session_id = session_id
        sessions_root = (workspace_path / "sessions") if workspace_path is not None else None
        if sessions_root is not None:
            sessions_root.mkdir(parents=True, exist_ok=True)
        rec_session_id = recorder_session_id or uuid4().hex
        # Build sinks: JournalSink for JSONL persistence
        rec_sinks: list = []
        if session_manager is not None or context_file is not None or sessions_root is not None:
            from intent_core.tracing.journal import JournalSink
            rec_sinks.append(JournalSink(
                session_id=rec_session_id,
                event_sink=session_manager,
                context_file=context_file,
                base_dir=sessions_root,
            ))
        self.recorder = Recorder(
            session_id=rec_session_id,
            graph_name=graph.name,
            context_file=context_file,
            base_dir=sessions_root,
            metadata=dict(request_metadata) if request_metadata is not None else {},
            sinks=rec_sinks,
        )
        self.recorder.attach(event_bus)

        # Resume state — set by _load_state() when checkpoint state is found.
        # ``_has_pending_checkpoint`` means at least one checkpoint still needs
        # human feedback; ``_has_checkpoint_resume`` means this execution should
        # restart at the evaluation gate even if the replied checkpoint is now
        # resolved.
        self._has_pending_checkpoint: bool = False
        self._has_checkpoint_resume: bool = False
        self._checkpoint_resume = checkpoint_resume
        self._resume_decision: str = (
            checkpoint_resume.resume_decision or "approve"
        ) if checkpoint_resume is not None and checkpoint_resume.entity_id.strip() else "approve"

        # 初始化运行时上下文与编译器
        self.runtime_context = IntentContext()
        self.runtime_context.instance = _new_runtime_instance(
            heap={},
            session_id=self.recorder.session_id,
        )
        self.runtime_context.models.update(self.graph.model_types)
        self.compiler = prompt_compiler or create_node_compiler()
        self.prompt_loader = prompt_loader

        # Always use unified session files
        tracer_base = sessions_root if sessions_root is not None else Path(AIDE_WORKSPACE_DIRNAME)
        self.runtime_context.init_tracer(
            graph.name,
            session_id=self.recorder.session_id,
            base_dir=str(tracer_base),
        )


        # 创建 SkillResolver（如果有 workspace_path）
        if skill_resolver is None and workspace_path is not None:
            from intent_core.runtime.skills import SkillResolver
            skill_resolver = SkillResolver(workspace_path)

        # 依赖注入（使用 EventBus）
        self.deps = SupervisorDeps(
            oracle=OracleFunction(agent),
            compiler=self.compiler,
            event_bus=event_bus,
            registry=graph_registry,
            hooks=hooks,
            skill_resolver=skill_resolver,
            system_prompt=system_prompt,
            context_prompt=context_prompt,
            workspace_path=workspace_path,
            resource_root=resource_root,
            prompt_loader=self.prompt_loader,
            request_metadata=request_metadata if request_metadata is not None else {},
            tool_policy=tool_policy,
        )

        # Pass registry to agent
        if graph_registry is not None:
            self.agent._registry = graph_registry

        # 持久化
        self.context_file = self.recorder.context_file

        # 交互式会话（如果需要）
        self.interactive_session = None
        if self.interactive:
            from aide.cli.interactive import InteractiveSession
            self.interactive_session = InteractiveSession(
                claude_agent=self.agent,
                input_channel=self.input_channel,
            )

        # 执行统计
        self.step_count = 0
        self.total_steps = len(graph.nodes)

        # 保存最后执行的 context snapshot（包含 heap）
        self.last_context_snapshot: RuntimeMap | None = None

        # ✅ 创建 Supervisor FSM
        # Supervisor 是固定的 4 个节点，负责编排 APG 节点的执行
        # IntentNode 是起始节点，负责处理自然语言输入
        # 错误通过 Event 系统处理，不再使用 ErrorNode
        self.supervisor_graph = Graph(nodes=[
            IntentNode,
            RunNode,
            EvalNode,
            EndNode
        ], auto_instrument=False)

    def _serialize_graph(self) -> JsonObject:
        """Serialize the SubGraph definition for embedding in ExecutionStartEvent."""
        nodes: list[JsonObject] = []
        for n in self.graph.nodes:
            edges = [{"to_node": e.to_node, "condition": e.condition} for e in n.edges]
            node_data: JsonObject = {
                "id": n.id,
                "name": n.name,
                "type": n.type.value,
                "prompt": n.prompt,
                "edges": edges,
            }
            if n.input:
                node_data["input"] = n.input
            if n.output:
                node_data["output"] = n.output
            nodes.append(node_data)

        result: JsonObject = {"name": self.graph.name, "nodes": nodes}
        if self.graph.models:
            models: dict[str, JsonObject] = {}
            for name, schema in self.graph.models.items():
                if isinstance(schema, dict):
                    models[name] = schema
            if models:
                result["models"] = models
        return result

    async def execute(self, initial_params: IntentInput | None = None) -> AgentResponse:
        """
        异步执行图

        Args:
            initial_params: 执行参数（None时自动创建空的IntentInput）
        """
        if initial_params is None:
            initial_params = IntentInput(user_intent="", params={})
        # 启动事件记录器
        self.recorder.start()
        execution_id = uuid4().hex

        state: SupervisorState | None = None
        control_handlers: list[tuple[type[BaseModel], EventHandler]] = []
        try:
            # 如果是交互式模式，显示欢迎信息
            if self.interactive and self.interactive_session:
                self.interactive_session.show_welcome()

            with activate_execution(execution_id):
                # Auto-detect resume from JSONL events.
                # If prior execution left a resumable snapshot, restore it.
                # Otherwise start fresh.
                state = await self._load_state(initial_params)
                if state is None:
                    state = self._initialize_state(initial_params)
                control_handlers = self._bind_runtime_control_handlers(state, execution_id)

                self.runtime_context.outputs = dict(state.apg_context.outputs)

                publish_execution_graph_event(
                    self.event_bus,
                    kind="execution",
                    phase="started",
                    entity_id=execution_id,
                    label=self.graph.name,
                    status="running",
                    data={
                        "graph_name": self.graph.name,
                        "total_steps": self.total_steps,
                        "graph_definition": self._serialize_graph(),
                    },
                )

                # 发布执行开始事件
                from intent_core.models import ExecutionStartEvent
                self.event_bus.publish(ExecutionStartEvent(
                    graph_name=self.graph.name,
                    total_steps=self.total_steps,
                    graph_definition=self._serialize_graph(),
                ))

                # 执行 Supervisor FSM
                error_event = None
                try:
                    result = await self._execute_graph(
                        state,
                        start_node=self._supervisor_start_node(state),
                    )
                except Exception as e:
                    error_event, result = state.handle_exception(
                        e,
                        category=ErrorCategory.CONTEXT_MANAGEMENT,
                        node_id="executor",
                        node_name="GraphRunner",
                    )

                if error_event:
                    self.event_bus.publish(error_event)

                # 提取错误信息（如果有）
                last_error = state.last_result().error if state and state.last_result() else None
                error_message = state.execution_error_message(result, fallback=last_error)

                complete_event = state.complete(result, error_message)
                result_event = state.result(
                    result,
                    session_id=self.recorder.session_id,
                    context_file=str(self.recorder.context_file)
                )
                self.event_bus.publish(complete_event)
                self.event_bus.publish(result_event)
                publish_execution_graph_event(
                    self.event_bus,
                    kind="execution",
                    phase="completed",
                    entity_id=execution_id,
                    label=self.graph.name,
                    status=complete_event.status if complete_event.status != "failed" else "error",
                    data={
                        "success": complete_event.success,
                        "status": complete_event.status,
                        "step_count": state.current_step if state is not None else 0,
                        "error_message": error_message or "",
                    },
                )
                # 保存 context snapshot（包含 heap）
                self.last_context_snapshot = state.apg_context.snapshot()

                return result

        except Exception as e:
            if state:
                error_event, result = state.handle_exception(
                    e,
                    category=ErrorCategory.CONTEXT_MANAGEMENT,
                    node_id="executor",
                    node_name="GraphRunner",
                )
            else:
                error_event, result = None, AgentResponse(
                    data={},
                    error=str(e),
                    execution_path=[],
                )
            if error_event:
                self.event_bus.publish(error_event)

            error_message = result.error or str(e)
            if state:
                error_message = state.execution_error_message(result, fallback=error_message)
                complete_event = state.complete(result, error_message)
                result_event = state.result(
                    result,
                    session_id=self.recorder.session_id,
                    context_file=str(self.recorder.context_file)
                )
                self.event_bus.publish(complete_event)
                self.event_bus.publish(result_event)
            publish_execution_graph_event(
                self.event_bus,
                kind="execution",
                phase="completed",
                entity_id=execution_id,
                label=self.graph.name,
                status="error",
                data={
                    "success": False,
                    "step_count": state.current_step if state is not None else 0,
                    "error_message": error_message,
                },
            )
            return result

        finally:
            self._unbind_runtime_control_handlers(control_handlers)
            if self._owns_event_bus:
                await self.event_bus.shutdown()
            else:
                try:
                    await self.event_bus.flush()
                except TimeoutError:
                    logger.debug(
                        "EventBus.flush timed out after graph execution; preserving result for graph=%s session=%s",
                        self.graph.name,
                        self.recorder.session_id,
                    )
            # 停止事件记录器
            self.recorder.stop()

    def _bind_runtime_control_handlers(
        self,
        state: SupervisorState,
        execution_id: str,
    ) -> list[tuple[type[BaseModel], EventHandler]]:
        return []

    def _unbind_runtime_control_handlers(
        self,
        handlers: list[tuple[type[BaseModel], EventHandler]],
    ) -> None:
        if not handlers:
            return
        for event_type, handler in handlers:
            self.event_bus.unsubscribe(event_type, handler)


    async def _execute_graph(
        self,
        state: SupervisorState,
        *,
        start_node: IntentNode | RunNode | EvalNode | EndNode,
    ) -> AgentResponse:
        """
        执行 Supervisor FSM

        使用 graph.iter() 而不是 graph.run()，以获得可观测性：
        - 可以在每个 Supervisor 节点执行时观察状态
        - 可以支持交互式模式（未来扩展）
        - 可以追踪执行历史
        """
        # 使用 graph.iter() 进行步进执行
        async with self.supervisor_graph.iter(
            start_node,
            state=state,
            deps=self.deps
        ) as run:
            async for node in run:
                pass

        # 返回最终结果
        return run.result.output

    def _initialize_state(self, initial_params: IntentInput) -> SupervisorState:
        """初始化 Supervisor 状态"""
        runtime_context = self.runtime_context
        preserved_instance = runtime_context.instance
        runtime_context.clear()
        runtime_context.instance = preserved_instance or Instance(heap={})
        runtime_context.models.update(self.graph.model_types)
        intent_input = initial_params
        runtime_context.user_intent = intent_input.user_intent

        # Add initial params to heap for access in APG nodes
        for key, value in initial_params.params.items():
            runtime_context.heap[key] = value

        return SupervisorState(
            apg_context=runtime_context,
            apg_graph=self.graph,
            current_apg_node=self.graph.entry_node,  # 从入口节点开始
            total_steps=len(self.graph.nodes)
        )

    def _load_session_records(self) -> list[EventRecord]:
        try:
            return list(self.recorder.load_events())
        except Exception:
            logger.warning(
                "Failed to read session records for resume; graph=%s session=%s",
                self.graph.name,
                self.recorder.session_id,
                exc_info=True,
            )
            return []

    @staticmethod
    def _restore_snapshot_map(value: object) -> RuntimeMap:
        if not isinstance(value, dict):
            return {}
        return {str(key): item for key, item in value.items()}

    def _latest_execution_result_data(
        self,
        records: list[EventRecord],
    ) -> RuntimeMap | None:
        for record in reversed(records):
            if record.event_type != "ExecutionResultEvent":
                continue
            data = self._restore_snapshot_map(record.data)
            if not data:
                continue
            session_id = data.get("session_id")
            if isinstance(session_id, str) and session_id and session_id != self.recorder.session_id:
                continue
            return data
        return None

    def _find_node_start_index(
        self,
        records: list[EventRecord],
        node_id: str,
    ) -> int:
        """Find the JSONL index of the last node.started event for a given node."""
        start_idx = 0
        for idx, record in enumerate(records):
            if record.event_type != "ExecutionGraphEvent":
                continue
            data = record.data
            if (
                data.get("kind") == "node"
                and data.get("phase") == "started"
                and data.get("node_id") == node_id
            ):
                start_idx = idx
        return start_idx

    def _all_checkpoint_submitted(
        self,
        records: list[EventRecord],
        *,
        current_node_id: str,
    ) -> list[Checkpoint]:
        """Collect submitted checkpoints for the current node's latest execution."""
        start_idx = self._find_node_start_index(records, current_node_id)
        result: list[Checkpoint] = []
        for record in records[start_idx:]:
            if record.event_type != "CheckpointSubmittedEvent":
                continue
            result.append(Checkpoint.model_validate(record.data["checkpoint"]))
        return result

    def _all_checkpoint_feedback(
        self,
        records: list[EventRecord],
    ) -> dict[str, str]:
        """Collect all CheckpointFeedbackEvent records, keyed by entity_id → feedback."""
        result: dict[str, str] = {}
        for record in records:
            if record.event_type != "CheckpointFeedbackEvent":
                continue
            d = record.data
            entity_id = d.get("entity_id", "")
            feedback = d.get("feedback", "")
            if entity_id and feedback:
                result[entity_id] = feedback
        return result

    @staticmethod
    def _is_pending_checkpoint(checkpoint: Checkpoint) -> bool:
        return not checkpoint.human_feedback.strip()

    def _has_checkpoint_reply_request(self) -> bool:
        return self._checkpoint_resume is not None and bool(self._checkpoint_resume.entity_id.strip())

    def _restore_runtime_context(
        self,
        snapshot: RuntimeMap,
        *,
        execution_path: list[str],
        fallback_intent: str,
    ) -> IntentContext:
        runtime_context = self.runtime_context
        preserved_instance = runtime_context.instance or _new_runtime_instance(
            heap={},
            session_id=self.recorder.session_id,
        )
        runtime_context.clear()
        runtime_context.instance = preserved_instance
        runtime_context.models.update(self.graph.model_types)

        outputs = self._restore_snapshot_map(snapshot.get("outputs"))
        runtime_context.outputs = outputs

        heap = self._restore_snapshot_map(snapshot.get("heap"))
        runtime_context.heap = dict(heap)
        if runtime_context.instance is None:
            runtime_context.instance = _new_runtime_instance(
                heap=dict(heap),
                session_id=self.recorder.session_id,
            )
        else:
            runtime_context.instance.heap = dict(heap)

        user_intent = snapshot.get("user_intent")
        runtime_context.user_intent = (
            user_intent
            if isinstance(user_intent, str) and user_intent
            else fallback_intent
        )

        world_rule = snapshot.get("world_rule")
        if isinstance(world_rule, str) and world_rule:
            runtime_context.world_rule = world_rule

        runtime_context.node_stack = [node_id for node_id in execution_path if node_id]
        if runtime_context.node_stack:
            runtime_context.current_node_id = runtime_context.node_stack[-1]

        return runtime_context

    @staticmethod
    def _restore_node_responses(value: object) -> dict[str, AgentResponse]:
        if not isinstance(value, dict):
            return {}
        restored: dict[str, AgentResponse] = {}
        for raw_node_id, raw_response in value.items():
            if not isinstance(raw_node_id, str) or not isinstance(raw_response, dict):
                continue
            try:
                restored[raw_node_id] = AgentResponse.model_validate(raw_response)
            except Exception:
                logger.debug("Skipping invalid node response for resume: node=%s", raw_node_id, exc_info=True)
        return restored

    def _checkpoints_for_node(
        self,
        records: list[EventRecord],
        *,
        current_node_id: str,
        current_step: int,
    ) -> list[Checkpoint]:
        """Reconstruct typed checkpoints from domain events in JSONL.

        Reads CheckpointSubmittedEvent and CheckpointFeedbackEvent directly —
        no ExecutionGraphEvent unwrapping or ``inner`` nesting.
        """
        submitted = self._all_checkpoint_submitted(
            records, current_node_id=current_node_id,
        )
        if not submitted:
            return []

        feedback_map = self._all_checkpoint_feedback(records)

        result: list[Checkpoint] = []
        for checkpoint in submitted:
            result.append(checkpoint.model_copy(update={
                "source_node_id": checkpoint.source_node_id or current_node_id,
                "created_at_step": current_step,
                "human_feedback": feedback_map.get(checkpoint.entity_id, checkpoint.human_feedback),
            }))
        return result

    def _resume_eval_source_node(
        self,
        *,
        checkpoints: list[Checkpoint],
        execution_path: list[str],
    ) -> Node | None:
        candidate_ids: list[str] = []
        if execution_path:
            candidate_ids.append(execution_path[-1])
        if checkpoints:
            for checkpoint in reversed(checkpoints):
                node_id = checkpoint.source_node_id
                if node_id:
                    candidate_ids.append(node_id)
        candidate_ids.append(self.graph.entry_node.id)

        for candidate_id in candidate_ids:
            node = self.graph.get_node_by_id(candidate_id)
            if node is not None:
                return node
        return None

    def _supervisor_start_node(
        self,
        state: SupervisorState,
    ) -> IntentNode | RunNode | EvalNode | EndNode:
        current_type = state.current_apg_node.type.value
        # Resume path: unresolved checkpoints restart at EvalNode only to
        # consume the seeded pause. Once every checkpoint has feedback, the
        # typed resume decision controls whether we continue evaluation or
        # return to the action context for revision.
        if self._has_checkpoint_resume:
            if self._has_pending_checkpoint:
                return EvalNode()
            if self._resume_decision == "revise":
                return RunNode()
            return EvalNode()
        if current_type == "result":
            return RunNode()
        if current_type == "evaluation":
            return EvalNode()
        return IntentNode()

    async def _load_state(self, initial_params: IntentInput) -> SupervisorState | None:
        """Try to restore Supervisor state from JSONL events.

        Returns None if no resumable snapshot exists (caller falls back to
        _initialize_state).  This method is always called — resume detection
        is implicit from the event stream, not from an explicit flag.
        """
        records = self._load_session_records()
        snapshot_data = self._latest_execution_result_data(records)
        if snapshot_data is None:
            return None

        raw_execution_path = snapshot_data.get("execution_path")
        execution_path = (
            [node_id for node_id in raw_execution_path if isinstance(node_id, str) and node_id]
            if isinstance(raw_execution_path, list)
            else []
        )

        current_step = len(execution_path)
        current_node_id = execution_path[-1] if execution_path else self.graph.entry_node.id
        checkpoints = self._checkpoints_for_node(
            records,
            current_node_id=current_node_id,
            current_step=current_step,
        )
        if not checkpoints:
            return None
        pending_checkpoints = [cp for cp in checkpoints if self._is_pending_checkpoint(cp)]
        has_pending_checkpoint = bool(pending_checkpoints)
        if not has_pending_checkpoint and not self._has_checkpoint_reply_request():
            return None
        snapshot = self._restore_snapshot_map(snapshot_data.get("context"))

        runtime_context = self._restore_runtime_context(
            snapshot,
            execution_path=execution_path,
            fallback_intent="" if checkpoints else initial_params.user_intent,
        )
        current_apg_node = self._resume_eval_source_node(
            checkpoints=checkpoints,
            execution_path=execution_path,
        )
        if current_apg_node is None:
            return None

        state = SupervisorState(
            apg_context=runtime_context,
            apg_graph=self.graph,
            current_apg_node=current_apg_node,
            total_steps=len(self.graph.nodes),
            current_step=current_step,
            node_responses=self._restore_node_responses(snapshot_data.get("node_responses")),
        )
        if checkpoints:
            self._has_checkpoint_resume = True
            self._has_pending_checkpoint = has_pending_checkpoint
            if self._checkpoint_resume is not None:
                for cp in checkpoints:
                    if cp.entity_id == self._checkpoint_resume.entity_id:
                        cp.resume_decision = self._resume_decision
            restored_response = state.node_responses.get(current_apg_node.id)
            state.push_result(restored_response or AgentResponse(
                title="Resumed",
                summary=f"Resuming with {len(checkpoints)} checkpoints",
            ))
            for cp in checkpoints:
                state.apg_context.append("checkpoints", cp)
            if pending_checkpoints:
                state.apg_context.request_pause(
                    f"Awaiting HITL feedback for {len(pending_checkpoints)} checkpoint(s)"
                )
        else:
            restored_response = state.node_responses.get(current_apg_node.id)
            if restored_response is not None:
                state.push_result(restored_response)
        return state
