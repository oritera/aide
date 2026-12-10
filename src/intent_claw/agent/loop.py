"""Core agent processing loop."""

from __future__ import annotations

import asyncio
import json
import logging
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Awaitable
from typing import TYPE_CHECKING

from intent_config.paths import AIDE_WORKSPACE_DIRNAME
from intent_core.models.event import (
    ClawOutboundEvent,
    OutboundKind,
)
from intent_claw.agent.context import ContextBuilder
from intent_claw.hooks import HookAction, HookEvent, HookResult, load_hooks
from intent_claw.hooks.decorators import hookable
from intent_claw.memory.loader import MemoryLoader
from intent_claw.memory.markdown import MarkdownMemory
from intent_claw.models.execution import (
    ExecutionRequest,
    ExecutorSpec,
    PatternExecutionSpec,
    ToolPolicy,
)
from intent_claw.models.session import MessageDict, Session
from intent_claw.models.types import JsonObject
from intent_claw.models.workspace import PatternEntry
from intent_claw.patterns.loader import PatternLoader
from intent_claw.session.manager import SessionManager
from intent_claw.session.runtime import SessionRuntimeManager
from intent_claw.skills.loader import SkillsLoader
from intent_claw.tool_manager import WorkspaceToolManager
from intent_core.runtime.instance_port import RuntimeInstance

if TYPE_CHECKING:
    from intent_config import AideConfig
    from intent_core.executor.base import Executor
    from intent_core.models.agent import AgentResponse
    from intent_core.runtime.event import EventBus
    from intent_claw.session.index_sink import SessionIndexSink
    from intent_claw.scheduler import SessionScheduler
    from intent_claw.workspace.manager import WorkspaceManager

log = logging.getLogger(__name__)


def _ioa_message_title(content: str) -> str:
    title = next(
        (
            line.strip().lstrip("#").strip()
            for line in content.splitlines()
            if line.strip()
        ),
        "",
    )
    return (title or "AI reply")[:160]


_current_executor: ContextVar["Executor | None"] = ContextVar(
    "claw_active_executor",
    default=None,
)


class AgentLoop:
    def __init__(
        self,
        config: "AideConfig",
        executor: "Executor",
        workspace: Path,
        config_root: Path | None = None,
        event_bus: "EventBus | None" = None,
        workspace_manager: "WorkspaceManager | None" = None,
        scheduler: "SessionScheduler | None" = None,
        workspace_name: str = "",
    ) -> None:
        self.config = config
        self.executor = executor
        self.workspace = workspace
        self.workspace_name = workspace_name
        self.event_bus = event_bus
        self._workspace_manager = workspace_manager

        cr = config_root or workspace
        self.config_root = cr
        self._prompt_assets: dict[str, str] = {}

        # AgentLoop is also used directly by tests, embedded runtimes, and
        # library callers outside WorkspaceManager. Ensure its session index
        # is usable before the first metadata/event write.
        from intent_claw.store import init_workspace_db

        init_workspace_db(workspace)
        self.memory = MarkdownMemory(workspace)
        self.memory_loader = MemoryLoader(
            min_relevance=config.claw.memory.min_relevance,
            max_entries=config.claw.memory.max_recall_entries,
        )
        self.sessions = SessionManager(workspace)

        self.skills = SkillsLoader(cr)
        self.skills.discover()
        self.patterns = PatternLoader(cr)
        self.patterns.discover()

        self.hooks = load_hooks(cr)

        self.context_builder = ContextBuilder(
            workspace=workspace,
            workspace_name=workspace_name,
            config_root=cr,
            memory=self.memory,
            memory_loader=self.memory_loader,
            config=config,
            skills=self.skills,
            project_root=cr.parent if cr.name == AIDE_WORKSPACE_DIRNAME else None,
            resource_root=(
                workspace_manager.resource_root
                if workspace_manager is not None
                else None
            ),
        )

        self.tools = WorkspaceToolManager(
            workspace,
            config,
            workspace_manager,
            config_root=cr,
            event_bus=event_bus,
            scheduler=scheduler,
            workspace_name=workspace_name,
        )
        session_exec_hook = self.hooks.make_exec_hook()
        if self.tools.instance.exec_hook is None:
            self.tools.instance.exec_hook = session_exec_hook
        self._runtime_instances = SessionRuntimeManager(
            self.sessions,
            registry=self.tools.registry,
            exec_hook=session_exec_hook,
        )

        self._context_bus: "ContextAwareEventBus | None" = None
        from intent_claw.agent.events import EventBridge

        self._event_bridge = EventBridge()
        self._event_bridge.bind_mtp_tools(
            self.hooks,
            lambda: self._context_bus,
            lambda: self.event_bus,
        )
        self._session_executors: dict[str, Executor] = {}
        self._session_executors_max: int = 64
        self.bind_event_bus(event_bus)

    # Parsing helpers extracted to agent/parsing.py
    from intent_claw.agent import parsing as _p

    _current_tool_call_target = staticmethod(_p.current_tool_call_target)
    _mtp_tool_start_event = staticmethod(_p.mtp_tool_start_event)
    _mtp_tool_complete_event = staticmethod(_p.mtp_tool_complete_event)

    def _publish_final(
        self, request: ExecutionRequest, result: "AgentResponse"
    ) -> None:
        bus = self._context_bus or self.event_bus
        if not request.publish_outbound or bus is None:
            return
        bus.publish(
            ClawOutboundEvent(
                channel=request.channel,
                session_id=request.session_id,
                content=result.to_markdown(),
                kind=OutboundKind.FINAL,
            )
        )

    async def _publish_ioa_final_reply(
        self,
        request: ExecutionRequest,
        result: "AgentResponse",
    ) -> None:
        parent_id = request.ioa.reply_to_message_id
        if result.status != "completed" or not parent_id or not request.task_id:
            return

        content = result.to_markdown().strip()
        if not content:
            return

        from intent_claw.ioa.client import IOAClient
        from intent_claw.ioa.models import Ref
        from intent_claw.ioa.runtime import (
            ensure_workspace_ioa_space,
            ioa_base_url_from_config,
            ioa_access_key_from_config,
        )
        from intent_claw.ioa.task_identity import ensure_task_ioa_node

        base_url = ioa_base_url_from_config(self.config)
        if not base_url:
            return

        workspace = (
            request.workspace_name or self._logical_workspace_name() or "default"
        )
        access_key = ioa_access_key_from_config(self.config)
        node_id, token = await ensure_task_ioa_node(
            base_url, access_key, workspace, request.task_id
        )
        client = IOAClient(
            base_url, node_id=node_id, token=token, access_key=access_key
        )
        try:
            space = await ensure_workspace_ioa_space(client, workspace)
            message = await client.send(
                space.id,
                content={
                    "title": _ioa_message_title(content),
                    "text": content,
                },
                refs=Ref(messages=[parent_id]),
            )
            request.ioa.reply_to_message_id = message.id
        except Exception:
            log.warning(
                "IOA final reply publish failed for session %s",
                request.session_id,
                exc_info=True,
            )
        finally:
            await client.close()

    @staticmethod
    def _interpret_approval_reply(reply: str) -> HookResult:
        lowered = reply.strip().lower()
        if lowered in ("y", "yes", "approve", "ok", "lgtm", "approved", ""):
            return HookResult(action=HookAction.CONTINUE)
        if lowered in ("n", "no", "reject", "abort", "cancel"):
            return HookResult(action=HookAction.BLOCK, reason=reply)
        return HookResult(action=HookAction.MODIFY, data={"feedback": reply})

    _to_pydantic_history = staticmethod(_p.to_pydantic_history)

    # MTP tool event bridge and streaming bridge extracted to agent/events.py

    def bind_event_bus(self, event_bus: "EventBus | None") -> None:
        """Rebind all event-aware collaborators to the same bus chain."""
        from intent_claw.context import ContextAwareEventBus

        previous_bus = self.event_bus
        if previous_bus is not None:
            self._event_bridge.unbind_streaming(previous_bus)

        self.event_bus = event_bus

        if event_bus is None:
            self.tools.set_event_bus(None)
            self._context_bus = None
            self.executor.event_bus = None
            for executor in self._session_executors.values():
                executor.event_bus = None
            return

        self._context_bus = ContextAwareEventBus(event_bus)
        self._event_bridge.bind_streaming(event_bus, self._context_bus)
        self.tools.set_event_bus(self._context_bus)
        self.executor.event_bus = self._context_bus
        for executor in self._session_executors.values():
            executor.event_bus = self._context_bus

    @property
    def context_bus(self) -> "ContextAwareEventBus | None":
        return self._context_bus

    async def handle(self, request: ExecutionRequest) -> "AgentResponse":
        """The single execution entrypoint.  Returns full AgentResponse."""
        execution = request.execution
        if execution is None:
            raise ValueError(
                "ExecutionRequest.execution is required; task resolution must happen before AgentLoop.handle()"
            )
        result = await self._run_with_request_context(
            request,
            self._execute_task_request(request, execution),
            publish_final=True,
        )
        return result

    async def handle_chat(self, request: ExecutionRequest) -> "AgentResponse":
        """Run a plain interactive chat turn for an existing session."""
        if request.resume_from_session:
            request.session_id = request.resume_from_session
        seed_messages = None
        jsonl_path = str(request.metadata.get("resume_from_jsonl") or "").strip()
        if jsonl_path:
            seed_messages = self._load_seed_messages_from_jsonl(Path(jsonl_path))
        return await self._run_with_request_context(
            request,
            self._execute_session_inner(
                request,
                request.session_id,
                seed_messages=seed_messages,
            ),
            publish_final=True,
        )

    async def _execute_task_request(
        self,
        request: ExecutionRequest,
        execution: PatternExecutionSpec,
    ) -> "AgentResponse":
        session = self.sessions.get_or_create(request.session_id)

        # Guard: skip execution if session already completed and this is an
        # internal notification (e.g. subagent completion). User-initiated
        # resumes (checkpoint replies) are allowed; they bring checkpoint_resume.
        trigger = request.trigger
        if session.completed and trigger == "subagent_notification":
            log.info(
                "Skipping execution for completed session %s (trigger=%s)",
                request.session_id,
                trigger,
            )
            from intent_core.models.agent import AgentResponse

            return AgentResponse(
                message="Session already completed; notification absorbed."
            )

        # Seed messages from another session (session-copy metadata, not checkpoint resume)
        if not session.messages and request.resume_from_session:
            seed_messages = self._load_seed_messages_from_db(
                session_id=request.resume_from_session
            )
            if seed_messages:
                session.messages = list(seed_messages)

        if execution.task_id and not session.task_id:
            session.task_id = execution.task_id
        parent_session_id = request.parent_session_id
        if not session.parent_session_id and parent_session_id:
            session.parent_session_id = parent_session_id
        if not session.trigger and trigger:
            session.trigger = trigger
        session.executor = request.executor
        self._publish_session_metadata(session)

        # Task executions need synchronous checkpoint capture so PRR
        # checkpoints are visible and resumable before the full pattern
        # finishes. The ``_on_report`` callback receives the typed checkpoint
        # built by the tool implementation.
        from intent_claw.tools.context import _on_report
        from intent_claw.models.checkpoint import Checkpoint

        def _collect_checkpoint(checkpoint: Checkpoint) -> None:
            session.checkpoints.append(checkpoint)

        report_token = _on_report.set(_collect_checkpoint)
        active_memory = self._active_memory_for_request(request)
        try:
            # Publish checkpoint feedback before execution so GraphRunner's
            # resume loader sees the resolved checkpoint in the JSONL.
            await self._publish_resume_resolved(request)
            session = self.sessions.load(request.session_id) or session

            result = await self.execute_pattern_by_name(
                execution.pattern,
                request.content,
                execution=execution,
                request=request,
                session=session,
                active_memory=active_memory,
            )
        finally:
            _on_report.reset(report_token)

        latest_session = self.sessions.load(request.session_id) or session
        return result

    def _default_executor(self) -> "Executor":
        return self.executor

    def _active_executor(self) -> "Executor":
        return _current_executor.get() or self._default_executor()

    def _active_memory_for_request(self, request: ExecutionRequest) -> MarkdownMemory:
        return self.memory

    def _logical_workspace_name(self) -> str:
        if self.workspace_name:
            return self.workspace_name
        if self.workspace is not None:
            return self.workspace.name
        return ""

    def _tool_policy_for_execution(
        self,
        execution: PatternExecutionSpec | None,
    ) -> ToolPolicy:
        if execution is None:
            return ToolPolicy()
        return self.tools.tool_policy_for_tools(execution.tools)

    def _sync_executor_runtime_bindings(self, executor: "Executor") -> "Executor":
        template = self._default_executor()
        template._copy_runtime_bindings_to(executor)
        if not executor.workspace_name:
            executor.workspace_name = self._logical_workspace_name()
        executor.event_bus = template.event_bus
        return executor

    def _session_default_executor(self, session_id: str) -> "Executor":
        cached = self._session_executors.get(session_id)
        if cached is not None:
            return self._sync_executor_runtime_bindings(cached)

        template = self._default_executor()
        clone = template.clone()
        self._session_executors[session_id] = self._sync_executor_runtime_bindings(
            clone
        )
        # Evict oldest entries when cache exceeds max size
        if len(self._session_executors) > self._session_executors_max:
            evict_keys = list(self._session_executors.keys())[
                : len(self._session_executors) - self._session_executors_max
            ]
            for key in evict_keys:
                self._session_executors.pop(key, None)
        return clone

    async def reset_session_executors(self) -> None:
        """Drop session-scoped executor caches after runtime reconfiguration."""
        for executor in self._session_executors.values():
            try:
                await executor.disconnect()
            except Exception as exc:
                log.debug("Session executor disconnect failed: %s", exc)
        self._session_executors.clear()

    def _resolve_effective_executor(
        self,
        request: ExecutionRequest,
    ) -> ExecutorSpec:
        if request.executor.is_explicit():
            return request.executor
        session = self.sessions.load(request.session_id)
        if session is not None and session.executor.is_explicit():
            return session.executor
        return ExecutorSpec.default()

    def _get_executor_for_spec(
        self,
        spec: ExecutorSpec,
        *,
        session_id: str | None = None,
    ) -> tuple["Executor", bool]:
        if spec.is_default() and spec.model is None and spec.reasoning_effort is None:
            if session_id:
                return self._session_default_executor(session_id), False
            return self._default_executor(), False

        from intent_core.executor.factory import create_executor_from_config

        executor = create_executor_from_config(
            self.config,
            spec.name if spec.is_named() else None,
            model=spec.model,
            reasoning_effort=spec.reasoning_effort,
            event_bus=self._context_bus or self.event_bus,
        )
        self._sync_executor_runtime_bindings(executor)
        return executor, True

    async def _run_with_request_context(
        self,
        request: ExecutionRequest,
        coro: Awaitable["AgentResponse"],
        *,
        publish_final: bool = False,
    ) -> "AgentResponse":
        from intent_claw.context import RequestContext, _current_request

        request.executor = self._resolve_effective_executor(request)
        active_executor, owns_executor = self._get_executor_for_spec(
            request.executor,
            session_id=request.session_id,
        )

        req_ctx = RequestContext(
            channel=request.channel,
            session_id=request.session_id,
            task_id=request.task_id,
            trigger=request.trigger,
            resume_from_session=request.resume_from_session,
            parent_session_id=request.parent_session_id,
            resolved_task_session_id=request.resolved_task_session_id,
            ingress_session_id=request.ingress_session_id,
            workspace_name=request.workspace_name,
            task_name=request.task_name,
            task_pattern=request.task_pattern,
            metadata=request.metadata,
            executor=request.executor,
            publish_outbound=request.publish_outbound,
            allow_delegation=request.allow_delegation,
            binding=request.binding,
            ioa=request.ioa,
        )
        # Keep tool-visible metadata pointing at the live request metadata object.
        # Pattern execution mutates this dict later with evaluate/hitl runtime keys,
        # and checkpoint tools must observe those additions in the same turn.
        req_ctx.metadata = request.metadata
        ctx_token = _current_request.set(req_ctx)
        executor_token = _current_executor.set(active_executor)
        from intent_claw.execution_graph import create_runtime_bridge
        from intent_core.runtime.bridge import reset_bridge, set_bridge

        bridge_token = set_bridge(create_runtime_bridge())
        if owns_executor:
            await active_executor.connect()
        try:
            try:
                result = await coro
            except Exception as exc:
                # Failures that occur before the pattern runtime starts (for
                # example an unknown pattern) do not emit its normal terminal
                # event. Persist one here so background tasks cannot leave the
                # session index permanently active.
                from intent_core.models.event import ExecutionCompleteEvent

                try:
                    self._append_session_event(
                        request.session_id,
                        ExecutionCompleteEvent(
                            step_count=0,
                            success=False,
                            error_message=str(exc) or type(exc).__name__,
                            status="failed",
                        ),
                    )
                except Exception:
                    log.warning(
                        "Failed to persist terminal session error for %s",
                        request.session_id,
                        exc_info=True,
                    )
                raise
            if result.error:
                from intent_core.models.event import ExecutionCompleteEvent

                self._append_session_event(
                    request.session_id,
                    ExecutionCompleteEvent(
                        step_count=len(result.execution_path),
                        success=False,
                        error_message=result.error,
                        status="failed",
                    ),
                )
            await self._publish_ioa_final_reply(request, result)
            # Publish inside context so ContextAwareEventBus can inject metadata
            if publish_final:
                self._publish_final(request, result)
            return result
        finally:
            reset_bridge(bridge_token)
            _current_executor.reset(executor_token)
            _current_request.reset(ctx_token)
            if owns_executor:
                try:
                    await active_executor.disconnect()
                except Exception as exc:
                    log.debug("Temporary executor disconnect failed: %s", exc)

    async def cleanup(self) -> None:
        """Cleanup event handlers and session runtime instances."""
        await self.reset_session_executors()
        await self._runtime_instances.close_all()
        if self.event_bus is not None:
            self._event_bridge.unbind_streaming(self.event_bus)

    def _runtime_instance_for_session(
        self,
        session_id: str,
        *,
        execution: PatternExecutionSpec | None = None,
    ) -> RuntimeInstance:
        return self._runtime_instances.resolve(session_id, execution=execution)

    async def execute_pattern_by_name(
        self,
        name: str,
        user_input: str,
        *,
        execution: PatternExecutionSpec | None = None,
        request: ExecutionRequest | None = None,
        session: Session | None = None,
        active_memory: MarkdownMemory | None = None,
    ) -> "AgentResponse":
        pattern = self.patterns.get(name)
        if pattern is None:
            # Workspace patterns may be created on disk after the long-lived
            # AgentLoop instance has started. Refresh once on miss so task
            # execution stays consistent with the pattern catalog endpoints.
            self.patterns.discover()
            pattern = self.patterns.get(name)
        if pattern is None:
            raise ValueError(f"Pattern '{name}' not found")
        return await self._execute_pattern(
            pattern,
            user_input,
            execution=execution,
            request=request,
            session=session,
            active_memory=active_memory,
        )

    @hookable(
        before=HookEvent.BEFORE_PATTERN,
        after=HookEvent.AFTER_PATTERN,
        payload=lambda self, pattern, user_input, **_: {
            "name": pattern.name,
            "path": str(pattern.path),
            "user_input": user_input,
        },
        modify={"user_input": "user_input"},
        after_payload=lambda result, self, pattern, user_input, **_: {
            "name": pattern.name,
            "result": result.to_markdown(),
        },
    )
    async def _execute_pattern(
        self,
        pattern: PatternEntry,
        user_input: str,
        *,
        execution: PatternExecutionSpec | None = None,
        request: ExecutionRequest | None = None,
        session: Session | None = None,
        active_memory: MarkdownMemory | None = None,
    ) -> "AgentResponse":
        from intent_claw.patterns.executor import PatternExecutor
        from intent_claw.context import current_request_context
        from intent_claw.models.runtime import RequestContext
        from intent_core.models.agent import AgentResponse

        pattern_executor = PatternExecutor(
            name=pattern.name,
            graph_path=pattern.path,
            description=pattern.description,
            default_evaluate=pattern.default_evaluate,
        )
        req_ctx = current_request_context()
        channel = (req_ctx.channel if req_ctx else None) or "pattern"
        session_id = (req_ctx.session_id if req_ctx else None) or "pattern"
        active_session = session or self.sessions.get_or_create(session_id)
        request_metadata = request.metadata if request is not None else {}
        request_metadata.setdefault("channel", channel)
        request_metadata.setdefault("session_id", session_id)
        request_metadata.setdefault("workspace_name", self._logical_workspace_name())
        activation_request = req_ctx or RequestContext(
            channel=channel,
            session_id=session_id,
            metadata=request_metadata,
        )
        runtime_instance = self._runtime_instance_for_session(
            active_session.id,
            execution=execution,
        )

        tool_policy = self._tool_policy_for_execution(execution)

        with self.tools.activate(
            instance=runtime_instance,
            request_context=activation_request,
            tool_policy=tool_policy,
        ):
            try:
                task_tools = list(execution.tools) if execution is not None else []
                task_skills = list(execution.skills) if execution is not None else []
                system_prompt = await self.context_builder.build_system_prompt(
                    active_session,
                    user_input,
                    active_memory=active_memory,
                    task_tools=task_tools,
                    task_skills=task_skills,
                )
                context_prompt = await self.context_builder.build_context_prompt(
                    active_session,
                    user_input,
                    active_memory=active_memory,
                    task_tools=task_tools,
                    task_skills=task_skills,
                )
                return await pattern_executor.execute(
                    user_input,
                    executor=self._active_executor(),
                    event_bus=self._context_bus or self.event_bus,
                    instance=runtime_instance,
                    hooks=self.hooks,
                    workspace_path=self.config_root,
                    resource_root=self.context_builder.resource_root,
                    system_prompt=system_prompt,
                    context_prompt=context_prompt,
                    execution=execution,
                    request_metadata=request_metadata,
                    tool_policy=tool_policy,
                    session_manager=self.sessions,
                    session=active_session,
                    checkpoint_resume=(
                        request.checkpoint_resume if request is not None else None
                    ),
                )
            except Exception as exc:
                log.warning(
                    "Pattern %s failed for session %s: %s",
                    pattern.name,
                    active_session.id,
                    exc,
                    exc_info=True,
                )
                return AgentResponse(message=str(exc), error=str(exc))

    async def _publish_resume_resolved(self, request: ExecutionRequest) -> None:
        """Record the runtime event for a checkpoint resume.

        IOA feedback messages are written by the checkpoint feedback route that
        receives the human reply. The agent loop only records local session
        state and continues execution.
        """
        resume = request.checkpoint_resume
        if resume is None:
            return
        checkpoint_entity_id = resume.entity_id

        source_node_id = ""
        session = self.sessions.load(request.session_id)
        if session is not None:
            for cp in session.checkpoints:
                if cp.entity_id == checkpoint_entity_id:
                    source_node_id = cp.source_node_id or ""
                    break

        from intent_claw.models.checkpoint import CheckpointFeedbackEvent

        event = CheckpointFeedbackEvent(
            entity_id=checkpoint_entity_id,
            reviewer="human",
            feedback=request.content,
            source_node_id=source_node_id,
            execution_id="",
            decision=resume.resume_decision,
        )
        self._append_session_event(request.session_id, event)

    def _publish_session_metadata(self, session: Session) -> None:
        """Publish SessionMetadataEvent to record session lifecycle metadata."""
        from intent_core.models.event import SessionMetadataEvent

        event = SessionMetadataEvent(
            session_id=session.id,
            created_at=session.created_at,
            parent_session_id=session.parent_session_id,
            task_id=session.task_id,
            trigger=session.trigger,
            executor=session.executor.model_dump(
                mode="json",
                exclude_none=True,
            ),
        )
        self._append_session_event(session.id, event)

    def _append_session_event(self, session_id: str, event) -> None:
        """Persist a manually-created runtime event and update derived indexes."""
        from google.protobuf.json_format import MessageToDict

        from intent_core.aop.event_pb2 import Event as AOPEvent
        from intent_core.models.event import BaseEvent
        from intent_core.tracing.models import EventRecord
        from intent_claw.context import current_request_context

        req_ctx = current_request_context()
        if req_ctx is not None:
            req_ctx.bind_event(event)

        is_aop = isinstance(event, AOPEvent)
        event_data = (
            MessageToDict(event, preserving_proto_field_name=False)
            if is_aop
            else event.model_dump(mode="json")
        )
        timestamp = (
            event.emitted_at.ToJsonString()
            if is_aop and event.HasField("emitted_at")
            else datetime.now(timezone.utc).isoformat()
        )
        record = EventRecord(
            event_type="AOPEvent" if is_aop else type(event).__name__,
            session_id=session_id,
            timestamp=timestamp,
            data=event_data,
        )
        self.sessions.append_event(session_id, record)

        if isinstance(event, BaseEvent):
            from intent_claw.session.index_sink import SessionIndexSink

            sink = SessionIndexSink(self.workspace, context_bus=self._context_bus)
            try:
                sink.on_record(session_id, record, event=event)
            finally:
                sink.close()

        bus = self._context_bus or self.event_bus
        if bus is None:
            return
        bus.publish(event)

    def _load_seed_messages_from_jsonl(self, path: Path) -> list[MessageDict] | None:
        if not path.exists():
            return None
        messages: list[MessageDict] = []
        try:
            with path.open(encoding="utf-8") as handle:
                for raw_line in handle:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    role = str(payload.get("role") or "")
                    content = str(payload.get("content") or "")
                    if role and content:
                        messages.append({"role": role, "content": content})
        except OSError:
            return None
        return messages or None

    def _load_seed_messages_from_db(self, session_id: str) -> list[MessageDict] | None:
        session = self.sessions.load(session_id)
        if session is not None and session.messages:
            return list(session.messages)

        messages: list[MessageDict] = []
        for record in self.sessions.read_event_records(session_id):
            if record.event_type not in {"ModelRequestEvent", "ModelResponseEvent"}:
                continue
            parts = record.data.get("parts")
            if not isinstance(parts, list):
                continue
            content = " ".join(
                str(part.get("content") or "")
                for part in parts
                if isinstance(part, dict) and part.get("content")
            ).strip()
            if not content:
                continue
            if record.event_type == "ModelRequestEvent":
                messages.append({"role": "user", "content": content})
            else:
                messages.append({"role": "assistant", "content": content})

        return messages or None

    def _chat_runtime_deps(self, session: Session, instance: RuntimeInstance, registry):
        from intent_core.runtime.oracle_function import (
            OracleFunction,
            OracleRuntimeDeps,
        )
        from intent_core.tracing.history import messages_to_events

        executor = self._active_executor()
        deps = OracleRuntimeDeps(instance=instance, oracle=OracleFunction(executor))
        deps.history = messages_to_events(session.messages)
        deps.registry = registry
        deps.mcp_url = executor.mcp_url
        deps.prefer_bound_runtime_tools = True
        return deps

    async def _run_turn(self, session: Session, user_message: str) -> str:
        from intent_claw.context import current_request_context
        from intent_claw.models.runtime import RequestContext

        executor = self._active_executor()
        runtime_instance = self._runtime_instance_for_session(session.id)
        req_ctx = current_request_context()
        request_metadata = req_ctx.metadata if req_ctx is not None else {}
        request_metadata.setdefault(
            "channel", req_ctx.channel if req_ctx is not None else ""
        )
        request_metadata.setdefault("session_id", session.id)
        request_metadata.setdefault("workspace_name", self._logical_workspace_name())
        activation_request = req_ctx or RequestContext(
            channel=str(request_metadata.get("channel") or ""),
            session_id=session.id,
            metadata=request_metadata,
        )

        with self.tools.activate(
            instance=runtime_instance,
            request_context=activation_request,
        ) as registry:
            deps = self._chat_runtime_deps(session, runtime_instance, registry)
            system_prompt = await self.context_builder.build_system_prompt(
                session,
                user_message,
                active_memory=self.memory,
            )
            result = await executor.run(
                user_message,
                system=system_prompt,
                deps=deps,
                registry=registry,
                session_id=session.id,
            )
        return result.to_markdown()

    async def _execute_session_inner(
        self,
        request: ExecutionRequest,
        conversation_id: str,
        *,
        seed_messages: list[MessageDict] | None = None,
    ):
        from intent_core.models.agent import AgentResponse

        session = self.sessions.load(conversation_id)
        if session is None:
            session = Session(
                id=conversation_id,
                created_at=datetime.now(timezone.utc).isoformat(),
            )

        if not session.messages and seed_messages:
            session.messages = list(seed_messages)

        if request.task_id and not session.task_id:
            session.task_id = request.task_id
        if not session.trigger and request.trigger:
            session.trigger = request.trigger
        session.executor = request.executor
        self._publish_session_metadata(session)

        assistant_message = await self._run_turn(session, request.content)
        session.messages.append({"role": "user", "content": request.content})
        session.messages.append({"role": "assistant", "content": assistant_message})
        self.sessions.save(session)
        return AgentResponse(
            message=assistant_message, raw_response=assistant_message, usage={}
        )
