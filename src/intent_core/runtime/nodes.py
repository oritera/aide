"""
Supervisor FSM 节点实现

AI-first FSM cycle: IntentNode → EvalNode → RunNode → EvalNode → ...

- IntentNode: 入口，解析用户意图
- RunNode: 执行 APG action 节点
- EvalNode: Route-only evaluation gate — the AI evaluator reads typed
  checkpoints from the mailbox and selects a route via free-text reasoning
  (``EvalReasoned`` schema). Checkpoint feedback and resume control are
  runtime mechanisms, not evaluator tool side effects.
- EndNode: 结束执行，收集结果

Route-only design: the AI selects which Pattern-defined edge to follow.
Termination is modeled as routing to a RESULT node (explicit Pattern edge).
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

from pydantic import BaseModel, ConfigDict
from pydantic_graph import BaseNode, GraphRunContext, End

from intent_core.runtime.state import (
    SupervisorState,
    SupervisorDeps,
    flush_event_bus_safely,
)
from intent_core.models.agent import AgentResponse
from intent_core.models.checkpoint import CHECKPOINTS_KEY, Checkpoint
from intent_core.models.eval_state import EvalReasoned
from intent_core.models.types import RuntimeMap
from intent_core.runtime.event import EventBusLike
from intent_core.runtime.exceptions import ErrorCategory, RaiseException, RaiseReason
from intent_core.runtime.telemetry import (
    activate_node,
    get_execution_id,
    publish_execution_graph_event,
)


class IntentNode(BaseModel, BaseNode[SupervisorState, SupervisorDeps, AgentResponse]):
    """Entry node — parse user intent, then advance directly to the first action.

    IntentNode does NOT trigger EvalNode — only action nodes get evaluated.
    """
    model_config = ConfigDict(arbitrary_types_allowed=True)

    @classmethod
    def role_prompt(cls) -> str:
        """起始节点 role: 解析用户意图，必要时调用 python_exec 读取参数文件并构建模型。"""
        return (cls.role_prompt.__doc__ or "").strip()

    async def run(
        self,
        ctx: GraphRunContext[SupervisorState, SupervisorDeps]
    ) -> 'RunNode | EndNode':
        state = ctx.state
        bus = ctx.deps.event_bus

        user_intent = state.apg_context.user_intent

        # If no user_intent and InputChannel is enabled, wait for input
        if not user_intent and bus.input_channel is not None:
            from intent_core.models.event import (
                PauseProgressEvent, ResumeProgressEvent, UserInputEvent,
            )
            bus.publish(PauseProgressEvent())
            event = await bus.input_channel.wait_for_input()
            bus.publish(ResumeProgressEvent())
            if isinstance(event, UserInputEvent):
                user_intent = event.content
                state.apg_context.set_user_intent(user_intent)

        if user_intent is not None:
            state.handle_intent_node_start(bus, user_intent)

        apg_node = state.current_apg_node

        agent_response = await state.run_action_node(
            ctx,
            apg_node,
            role_prompt=self.role_prompt(),
        )

        state.handle_intent_node_result(bus, agent_response, {})

        state.push_result(agent_response)

        # Advance to the first action node (follow intention's single edge)
        edges = state.apg_graph.get_outgoing_edges(apg_node.id)
        if edges:
            next_node = state.apg_graph.get_node_by_id(edges[0].to_node)
            if next_node:
                state.current_apg_node = next_node
                return RunNode()
        return EndNode()


class RunNode(BaseModel, BaseNode[SupervisorState, SupervisorDeps, AgentResponse]):
    """Execute a single APG action node, then hand off to EvalNode."""
    model_config = ConfigDict(arbitrary_types_allowed=True)

    @classmethod
    def role_prompt(cls) -> str:
        """Run role: 执行 action 节点，为推进目标完成必要工作。

        Checkpoint: submit_checkpoint(...) marks a reviewable artifact; evaluation happens after the node finishes.
        """
        return (cls.role_prompt.__doc__ or "").strip()

    async def run(
        self,
        ctx: GraphRunContext[SupervisorState, SupervisorDeps]
    ) -> 'EvalNode | EndNode':
        state = ctx.state
        apg_node = state.current_apg_node
        agent_response = await state.run_action_node(
            ctx,
            apg_node,
            role_prompt=self.role_prompt(),
        )

        state.push_result(agent_response)

        if apg_node.type.value == "result":
            return EndNode()

        return EvalNode()


class EvalNode(BaseModel, BaseNode[SupervisorState, SupervisorDeps, AgentResponse]):
    """Route-only evaluation gate inserted after every action.

    EvalNode only routes — it selects which outgoing edge to follow.
    Route_target is extracted from the evaluator's free-text response via
    reasoning (``EvalReasoned`` schema), not via a tool call.

    Typed checkpoints from the mailbox are passed to the eval template for
    context. Feedback matching and resume control are handled by runtime
    checkpoint mechanisms, not by evaluator tool calls.

    Pause/suspend is handled by the generic pause guard at entry — if any
    tool called ``request_pause()`` during the action, EvalNode raises
    SUSPENDED before evaluation begins.
    """
    model_config = ConfigDict(arbitrary_types_allowed=True)

    async def run(
        self,
        ctx: GraphRunContext[SupervisorState, SupervisorDeps]
    ) -> 'RunNode | EvalNode | EndNode':
        state = ctx.state

        # Generic pause guard: any tool can request a pause during action.
        pause_reason = state.apg_context.consume_pause()
        if pause_reason:
            action = state.current_apg_node
            raise RaiseException.create(
                reason=RaiseReason.SUSPENDED,
                execution_summary=pause_reason,
                node_id=action.id if action else "unknown",
                node_name=action.name if action else "Unknown",
            )

        action_node = state.current_apg_node
        action_result = state.last_result()

        if not action_result:
            raise state.error_exc(
                category=ErrorCategory.CONTEXT_MANAGEMENT,
                message="No execution result available for evaluation",
                node_id=action_node.id if action_node else "unknown",
                node_name=action_node.name if action_node else "Unknown",
            )

        edges = state.apg_graph.get_outgoing_edges(action_node.id)
        if not edges:
            return EndNode()

        eval_oracle_deps = ctx.deps.build_evaluation_model(
            state.apg_context, action_node, state.apg_graph
        )

        # ── Evaluate ──
        eval_response, checkpoints = await self._evaluate(
            ctx, state, action_node, action_result, edges, eval_oracle_deps,
        )

        # ── Apply ──
        return await self._apply_decision(
            ctx, state, action_node, action_result, edges, eval_response,
        )

    # ── Evaluate: produce AgentResponse with route_target ──────────

    async def _evaluate(
        self,
        ctx: GraphRunContext[SupervisorState, SupervisorDeps],
        state: SupervisorState,
        action_node,
        action_result: AgentResponse,
        edges,
        oracle_deps,
    ) -> tuple[AgentResponse, list[Checkpoint]]:
        """Evaluate the action output and produce a routing response.

        Checkpoints are taken from the mailbox as typed models. No mode
        checking or suspend logic; the pause guard at ``run()`` entry
        already handled HITL suspension if requested.
        """
        await self._flush_event_bus(ctx)
        checkpoints: list[Checkpoint] = state.apg_context.take_list(CHECKPOINTS_KEY)

        # Re-add so routing and later resume logic continue to see the same
        # typed checkpoint objects after this evaluation pass.
        for cp in checkpoints:
            state.apg_context.append(CHECKPOINTS_KEY, cp)

        self._publish_eval_start(ctx, action_node, edges, checkpoints)

        eval_response = await self._ai_evaluate(
            ctx, state, action_node, action_result, edges, oracle_deps,
            checkpoints=checkpoints,
            criteria=self._get_criteria(ctx, action_node),
        )

        return eval_response, checkpoints

    # ── AI evaluation ─────────────────────────────────────────────

    async def _ai_evaluate(
        self,
        ctx: GraphRunContext[SupervisorState, SupervisorDeps],
        state: SupervisorState,
        action_node,
        action_result: AgentResponse,
        edges,
        oracle_deps,
        *,
        checkpoints: list[Checkpoint],
        criteria: str | None = None,
    ) -> AgentResponse:
        """Single-turn evaluation: extract route from free-text via reasoning.

        Route_target is extracted by ``EvalReasoned`` schema from the
        evaluator's natural-language response — not via a tool call.
        The evaluator runs without runtime tools; it cannot create IOA,
        checkpoint, filesystem, or communication side effects.
        """
        loader = ctx.deps.prompt_loader
        if loader is None:
            raise state.error_exc(
                category=ErrorCategory.TOOL_EXECUTION,
                message="PromptLoader is not wired; EvalNode cannot render evaluator prompt.",
                node_id=action_node.id, node_name=action_node.name,
            )

        valid_targets = {e.to_node for e in edges}
        valid_target_ids = sorted(valid_targets)
        routes = self._format_route_list(edges, state)
        prompt = loader.render(
            "eval_review",
            action_name=action_node.name,
            action_id=action_node.id,
            user_intent=state.apg_context.user_intent or "",
            node_goal=(action_node.prompt or "(no node prompt)")[:1200],
            action_message=action_result.message or "",
            action_data=action_result.data,
            checkpoints=checkpoints,
            criteria=criteria,
            evaluate_mode=ctx.deps.request_metadata.get("_evaluate_mode") or "",
            remaining_budget=self._remaining_step_budget(state),
            max_steps=state.apg_graph.max_steps if state.apg_graph else None,
            delivery_conditions=self._get_delivery_conditions(state),
            routes=routes,
            valid_target_ids=valid_target_ids,
        )

        with activate_node(
            action_node.id, action_node.name, apg_context=state.apg_context,
        ):
            response = await ctx.deps.oracle.dialectics(
                user_prompt=prompt,
                deps=oracle_deps,
                eval_valid_targets=valid_target_ids,
            )
        await self._flush_event_bus(ctx)

        route_target = ""
        if isinstance(response.data, EvalReasoned):
            route_target = response.data.route_target

        if route_target and route_target not in valid_targets:
            lookup = {t.lower(): t for t in valid_targets}
            canonical = lookup.get(route_target.lower())
            if canonical is not None:
                route_target = canonical
                response.data.route_target = canonical

        if route_target not in valid_targets:
            reasoning = (response.message or response.raw_response or "").strip()
            raise state.error_exc(
                category=ErrorCategory.TOOL_EXECUTION,
                message=(
                    f"Invalid route_target '{route_target}' "
                    f"(valid: {sorted(valid_targets)}). "
                    f"Evaluator reasoning: {reasoning[:500]}"
                ),
                node_id=action_node.id, node_name=action_node.name,
            )

        return response

    # ── Helper methods ─────────────────────────────────────────────

    @staticmethod
    async def _flush_event_bus(
        ctx: GraphRunContext[SupervisorState, SupervisorDeps],
    ) -> None:
        await flush_event_bus_safely(
            ctx.deps.event_bus,
            timeout=5.0,
            poll_interval=0.01,
            context="eval-node",
        )

    @staticmethod
    def _format_route_list(edges, state: SupervisorState) -> list[str]:
        """Format available routes with feasibility info. Shared by prompts."""
        remaining = EvalNode._remaining_step_budget(state)
        lines: list[str] = []
        for edge in edges:
            target = state.apg_graph.get_node_by_id(edge.to_node)
            name = target.name if target else edge.to_node
            line = f"  - `{edge.to_node}` -> {name}"
            if edge.condition:
                line += f" | condition: {edge.condition}"
            mc = EvalNode._minimum_completion_steps_from(state, edge.to_node)
            if mc is not None:
                if remaining is None:
                    line += f" [min completion: {mc} node(s)]"
                else:
                    feasibility = "within budget" if mc <= remaining else "exceeds budget"
                    line += f" [min completion: {mc} node(s); {feasibility}]"
            lines.append(line)

        return lines

    def _get_criteria(self, ctx, action_node) -> str | None:
        """Get evaluation criteria from graph.metadata."""
        graph = ctx.state.apg_graph if ctx.state else None
        evaluate_criteria = graph.metadata.get("evaluate_criteria") if graph else None
        raw = evaluate_criteria.get(action_node.id) if isinstance(evaluate_criteria, dict) else None
        return raw.strip() if isinstance(raw, str) and raw.strip() else None

    def _publish_eval_start(self, ctx, action_node, edges, checkpoints: list[Checkpoint]):
        """Publish evaluation start event."""
        first_cp = checkpoints[0] if checkpoints else None
        checkpoint_kind = first_cp.kind if first_cp is not None else ""
        checkpoint_title = first_cp.title if first_cp is not None else ""
        publish_execution_graph_event(
            ctx.deps.event_bus,
            kind="eval",
            phase="started",
            entity_id=f"eval:{action_node.id}",
            parent_id=get_execution_id(),
            node_id=action_node.id,
            label=f"Evaluate: {action_node.name}",
            status="running",
            data={
                "action_node": action_node.id,
                "edge_count": len(edges),
                "checkpoint_count": len(checkpoints),
                "checkpoint_kind": checkpoint_kind,
                "checkpoint_title": checkpoint_title,
            },
        )

    # ── Apply: act on route_target ─────────────────────────────────

    async def _apply_decision(
        self,
        ctx: GraphRunContext[SupervisorState, SupervisorDeps],
        state: SupervisorState,
        action_node,
        action_result: AgentResponse,
        edges,
        eval_response: AgentResponse,
    ) -> 'RunNode | EvalNode | EndNode':
        """Execute the routing decision — route-only, no verdict."""
        from intent_core.models.event import NodeApprovalEvent
        from intent_core.models.node import NodeType

        bus = ctx.deps.event_bus
        eval_entity = f"eval:{action_node.id}"

        route_target = ""
        if isinstance(eval_response.data, EvalReasoned):
            route_target = eval_response.data.route_target

        bus.publish(NodeApprovalEvent(
            node_id=action_node.id,
            node_name=action_node.name,
            verdict="routed",
            reviewer="dialectics",
            attempt=1,
        ))

        # Publish eval completion
        publish_execution_graph_event(
            bus, kind="eval", phase="completed",
            entity_id=eval_entity,
            parent_id=get_execution_id(),
            node_id=action_node.id,
            label=f"Evaluate: {action_node.name}",
            status="completed",
            data={
                "verdict": "routed",
                "reviewer": "dialectics",
                "route_target": route_target,
            },
        )

        # Determine target from route_target or default to first edge
        target_id = edges[0].to_node
        if route_target and len(edges) > 1:
            target_id = route_target
        elif route_target:
            valid = {e.to_node for e in edges}
            if route_target in valid:
                target_id = route_target

        # Record eval response
        state.record_response(f"eval:{action_node.id}", eval_response)
        state.push_result(eval_response)

        next_node = state.apg_graph.get_node_by_id(target_id)
        if not next_node:
            return EndNode()

        # RESULT nodes execute once, then EndNode finalizes the session.
        if next_node.type == NodeType.RESULT:
            state.current_apg_node = next_node
            return RunNode()

        if len(edges) > 1:
            publish_execution_graph_event(
                bus, kind="eval", phase="routed",
                entity_id=f"route:{action_node.id}",
                parent_id=get_execution_id(),
                node_id=action_node.id,
                label=f"Route → {next_node.name}",
                status="completed",
                data={
                    "from": action_node.id,
                    "to": target_id,
                    "reviewer": "dialectics",
                },
            )

        state.current_apg_node = next_node
        return RunNode()

    # ── Prompt builder ─────────────────────────────────────────────

    @staticmethod
    def _remaining_step_budget(state: SupervisorState) -> int | None:
        """Return how many more APG nodes may execute after the current review."""
        max_steps = state.apg_graph.max_steps or 0
        if max_steps <= 0:
            return None
        return max(max_steps - state.current_step, 0)

    @staticmethod
    def _minimum_completion_steps_from(
        state: SupervisorState,
        start_node_id: str,
    ) -> int | None:
        """Return the shortest node-count path from start node to any result node."""
        from collections import deque

        from intent_core.models.node import NodeType

        graph = state.apg_graph
        if graph.get_node_by_id(start_node_id) is None:
            return None

        result_ids = {node.id for node in graph.nodes if node.type == NodeType.RESULT}
        if not result_ids:
            return None

        queue = deque([(start_node_id, 1)])
        best_steps: dict[str, int] = {start_node_id: 1}

        while queue:
            node_id, steps = queue.popleft()
            if node_id in result_ids:
                return steps

            for edge in graph.get_outgoing_edges(node_id):
                next_steps = steps + 1
                if next_steps >= best_steps.get(edge.to_node, float("inf")):
                    continue
                best_steps[edge.to_node] = next_steps
                queue.append((edge.to_node, next_steps))

        return None

    @staticmethod
    def _get_delivery_conditions(state: SupervisorState) -> str:
        """Extract delivery conditions from RESULT nodes + task knowledge."""
        from intent_core.models.node import NodeType

        parts = []

        result_nodes = [n for n in state.apg_graph.nodes if n.type == NodeType.RESULT]
        for node in result_nodes:
            if node.prompt and node.prompt.strip():
                parts.append(f"- {node.name}: {node.prompt.strip()}")

        task_md = state.apg_graph.metadata.get("task_md")
        if isinstance(task_md, str) and task_md.strip():
            parts.append(f"- Task acceptance: {task_md.strip()[:500]}")

        return "\n".join(parts)


class EndNode(BaseModel, BaseNode[SupervisorState, SupervisorDeps, AgentResponse]):
    """
    结束节点 - 结束执行并收集最终结果

    职责：
    1. 从 result_stack 的最新结果提取成功状态
    2. 检查执行历史中是否有失败的节点
    3. 返回 End(AgentResponse)

    注意：错误通过 Event 系统发布，EndNode 负责返回最终状态
    """
    model_config = ConfigDict(arbitrary_types_allowed=True)

    @classmethod
    def role_prompt(cls) -> str:
        """End role: 收敛执行结果，输出最终状态。"""
        return (cls.role_prompt.__doc__ or "").strip()

    async def run(
        self,
        ctx: GraphRunContext[SupervisorState, SupervisorDeps]
    ) -> End[AgentResponse]:
        state = ctx.state

        current_node = state.current_apg_node
        last_result = None
        if current_node is not None and current_node.type.value == "result":
            last_result = state.node_responses.get(current_node.id)
        if last_result is None:
            # Prefer the last ACTION node's result over whatever sits on top of
            # result_stack (which may be an EvalNode summary or checkpoint stub).
            last_result = state.last_action_result() or state.last_result()

        # 如果有错误发生，返回失败结果
        if state.has_error:
            error_message = last_result.error if last_result else "未知错误"
            return End(AgentResponse(
                data={},
                error=error_message or "未知错误",
                execution_path=state.apg_context.execution_path(),
            ))

        # 正常情况：从 last_action_result 提取结果
        response = last_result or AgentResponse(data={})
        response.execution_path = state.apg_context.execution_path()
        if response.error:
            response.error = response.error
        return End(response)
