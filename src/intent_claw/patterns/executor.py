"""Pattern execution helpers."""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING

from intent_claw.models.execution import (
    PatternDefaultEvaluateConfig,
    PatternExecutionSpec,
)
from intent_claw.task.resource_refs import (
    DEFAULT_EVALUATE_MODE,
    TaskEvaluateConfig,
)
from intent_core.models.graph import SubGraph
from intent_core.models.node import NodeType
from intent_core.models.types import RuntimeMap

from intent_claw.tools.checkpoint import CheckpointIOARepository

if TYPE_CHECKING:
    from intent_core.executor.base import Executor
    from intent_core.models.checkpoint import Checkpoint
    from intent_core.models.agent import AgentResponse
    from intent_core.models.types import ToolPolicy
    from intent_claw.ioa.client import IOAClient
    from intent_claw.models.session import Session
    from intent_core.runtime.event import EventBus
    from intent_core.runtime.instance_port import RuntimeInstance
    from intent_claw.hooks.dispatcher import HookDispatcher
    from intent_claw.session.manager import SessionManager


class PatternExecutor:
    def __init__(
        self,
        name: str,
        graph_path: Path,
        description: str = "",
        default_evaluate: PatternDefaultEvaluateConfig | None = None,
    ) -> None:
        self.name = name
        self.graph_path = graph_path
        self.description = description
        self.default_evaluate = (
            default_evaluate
            if default_evaluate is not None
            else PatternDefaultEvaluateConfig()
        )

    async def execute(
        self,
        user_intent: str,
        executor: Executor,
        event_bus: EventBus | None = None,
        instance: RuntimeInstance | None = None,
        hooks: HookDispatcher | None = None,
        workspace_path: Path | None = None,
        resource_root: Path | None = None,
        system_prompt: str | None = None,
        context_prompt: str | None = None,
        execution: PatternExecutionSpec | None = None,
        request_metadata: RuntimeMap | None = None,
        tool_policy: "ToolPolicy | None" = None,
        session_manager: SessionManager | None = None,
        session: Session | None = None,
        checkpoint_resume: Checkpoint | None = None,
    ) -> AgentResponse:
        from intent_core import GraphRunner, IntentInput, PatternParser

        graph = PatternParser.parse_file(self.graph_path)
        graph = self._apply_execution_overlay(graph, execution)
        active_executor = self._executor_for_graph(executor, graph)
        action_node_ids = [node.id for node in graph.nodes if node.type == NodeType.ACTION]

        # Inject evaluate config into graph.metadata (not request.metadata)
        effective_metadata = request_metadata if request_metadata is not None else {}
        if execution:
            default_mode = self.default_evaluate.mode
            default_resources = self.default_evaluate.resource_refs()
            if execution.default_evaluate_mode is not None:
                default_mode = execution.default_evaluate_mode
                default_resources = execution.default_evaluate_resources or []
            elif execution.default_evaluate_resources:
                default_mode = "autoapprove"
                default_resources = execution.default_evaluate_resources

            eval_cfg = TaskEvaluateConfig.build(
                default_evaluate_mode=default_mode,
                default_evaluate_resources=default_resources,
                node_evaluate_modes=execution.node_evaluate_modes,
                node_evaluate_resources=execution.node_evaluate_resources,
            )
            graph.metadata["evaluate_modes"] = eval_cfg.effective_modes(action_node_ids)
            graph.metadata["evaluate_criteria"] = eval_cfg.effective_criteria(
                action_node_ids, config_root=workspace_path, resource_root=resource_root,
            )
        elif self.default_evaluate.mode != DEFAULT_EVALUATE_MODE or self.default_evaluate.resource_refs():
            eval_cfg = TaskEvaluateConfig.build(
                default_evaluate_mode=self.default_evaluate.mode,
                default_evaluate_resources=self.default_evaluate.resource_refs(),
            )
            graph.metadata["evaluate_modes"] = eval_cfg.effective_modes(action_node_ids)
            graph.metadata["evaluate_criteria"] = eval_cfg.effective_criteria(
                action_node_ids, config_root=workspace_path, resource_root=resource_root,
            )

        # Resume is auto-detected by GraphRunner from JSONL events.
        # No explicit should_resume logic needed here.

        from intent_core.runtime.compiler import create_node_compiler
        from intent_claw.agent.resources import create_prompt_loader
        from intent_claw.agent.sections import (
            IntentStateSection,
            NodeSkillsSection,
            ResourceSection,
        )

        prompt_loader = create_prompt_loader(
            config_root=workspace_path / ".aide" if workspace_path else None,
            resource_root=resource_root,
        )

        ws_name = effective_metadata.get("workspace_name", "") or ""
        ioa_client, ioa_repo = self._setup_ioa(ws_name or "default")

        from intent_claw.tools.context import (
            RuntimeToolServices,
            _current_checkpoint_repo,
            _current_ioa_client,
            bind_instance_tool_services,
            restore_instance_tool_services,
        )
        tokens: list[tuple] = []
        if ioa_client is not None:
            tokens.append(("ioa", _current_ioa_client.set(ioa_client)))
        if ioa_repo is not None:
            tokens.append(("repo", _current_checkpoint_repo.set(ioa_repo)))
        previous_services = None
        if instance is not None and (ioa_client is not None or ioa_repo is not None):
            previous_services = bind_instance_tool_services(
                instance,
                RuntimeToolServices(
                    ioa_client=ioa_client,
                    checkpoint_repo=ioa_repo,
                ),
            )

        intent_executor = GraphRunner(
            graph=graph,
            agent=active_executor,
            event_bus=event_bus,
            hooks=hooks,
            workspace_path=workspace_path,
            resource_root=resource_root,
            graph_base_path=self.graph_path.parent,
            prompt_loader=prompt_loader,
            prompt_compiler=create_node_compiler(extra_sections=[
                ResourceSection(),
                IntentStateSection(priority=25),
                NodeSkillsSection(),
            ]),
            skill_resolver=self._skill_resolver(workspace_path),
            system_prompt=system_prompt,
            context_prompt=context_prompt,
            request_metadata=effective_metadata,
            tool_policy=tool_policy,
            session_manager=session_manager,
            checkpoint_resume=checkpoint_resume,
        )
        if instance is not None:
            intent_executor.runtime_context.instance = instance
        try:
            return await intent_executor.execute(IntentInput(user_intent=user_intent))
        finally:
            if instance is not None and (ioa_client is not None or ioa_repo is not None):
                restore_instance_tool_services(instance, previous_services)
            for name, token in reversed(tokens):
                if name == "ioa":
                    _current_ioa_client.reset(token)
                elif name == "repo":
                    _current_checkpoint_repo.reset(token)
            if ioa_repo is not None:
                await ioa_repo.close()

    @staticmethod
    def _skill_resolver(workspace_path: Path | None):
        if workspace_path is None:
            return None
        from intent_core.runtime.skills import SkillResolver
        from intent_claw.skills.loader import SkillsLoader

        loader = SkillsLoader(workspace_path)
        loader.discover()
        return SkillResolver(workspace_path, loader=loader)

    @staticmethod
    def _setup_ioa(workspace_name: str) -> tuple[IOAClient | None, CheckpointIOARepository | None]:
        """Create shared IOA client + checkpoint repo."""
        from intent_claw.ioa.client import IOAClient
        from intent_claw.ioa.runtime import resolve_ioa_access_key, resolve_ioa_base_url, resolve_ioa_token

        url = resolve_ioa_base_url()
        if not url:
            return None, None

        client = IOAClient(
            url,
            token=resolve_ioa_token() or None,
            access_key=resolve_ioa_access_key() or None,
        )
        repo = CheckpointIOARepository(url, workspace_name, client=client)
        return client, repo

    @staticmethod
    def _graph_template(graph: SubGraph) -> str | None:
        template = graph.template
        if template is not None:
            return template
        value = graph.metadata.get("template")
        # metadata is dict[str, object] — isinstance needed at this boundary
        return value if isinstance(value, str) and value else None

    @classmethod
    def _craft_infra_path(cls) -> Path | None:
        try:
            from intent_claw.paths import builtin_resource_dir
        except ImportError:
            return None
        craft_path = builtin_resource_dir("tools") / "craft.yaml"
        return craft_path if craft_path.exists() else None

    @classmethod
    def _pattern_infra_paths(
        cls,
        infra_paths: list[Path],
        *,
        template: str | None,
    ) -> list[Path]:
        filtered = [path for path in infra_paths if path.stem != "craft"]
        if template != "craft":
            return filtered

        if not infra_paths:
            from intent_claw.paths import default_codex_infra_paths

            base = default_codex_infra_paths()
            craft_path = cls._craft_infra_path()
            if craft_path is not None:
                base.append(craft_path)
            return base

        craft_path = cls._craft_infra_path()
        if craft_path is not None:
            filtered.append(craft_path)
        return filtered

    @classmethod
    def _executor_for_graph(
        cls,
        executor: Executor,
        graph: SubGraph,
    ) -> Executor:
        template = cls._graph_template(graph)
        target_infra_paths = cls._pattern_infra_paths(
            list(executor.infra_paths),
            template=template,
        )
        return executor.clone_for_template(
            template=template,
            infra_paths=target_infra_paths,
        )

    def _apply_execution_overlay(
        self,
        graph: SubGraph,
        execution: PatternExecutionSpec | None,
    ) -> SubGraph:
        if execution is None:
            return graph

        graph_copy = graph.model_copy(deep=True)
        metadata = deepcopy(graph_copy.metadata)
        metadata["context_mode"] = execution.context_mode
        if execution.task_md.strip():
            metadata["task_md"] = execution.task_md.strip()
        if execution.node_context:
            metadata["node_context"] = execution.node_context
        if execution.tools:
            metadata["task_tools"] = execution.tools
        if execution.skills:
            metadata["skills"] = list(dict.fromkeys(execution.skills))
        graph_copy.metadata = metadata
        if execution.max_steps > 0:
            baseline_max_steps = graph.max_steps or self._minimum_completion_steps(graph_copy)
            graph_copy.max_steps = max(
                execution.max_steps,
                baseline_max_steps,
            )
        return graph_copy

    @staticmethod
    def _minimum_completion_steps(graph: SubGraph) -> int:
        """Return the shortest node-count path from entry to any result node."""
        result_ids = {node.id for node in graph.nodes if node.type == NodeType.RESULT}
        if not result_ids:
            return 0

        queue: deque[tuple[str, int]] = deque([(graph.entry_node.id, 1)])
        best_steps: dict[str, int] = {graph.entry_node.id: 1}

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

        return 0
