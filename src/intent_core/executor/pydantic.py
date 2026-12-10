"""Pydantic AI executor implementation."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterable, Sequence
from typing import TYPE_CHECKING, AsyncContextManager, Protocol, cast, runtime_checkable
from uuid import uuid4

from pydantic import BaseModel
from pydantic_ai import CallToolsNode, ModelRequestNode
from pydantic_ai import Agent as PydanticAIAgent, AgentRunResultEvent, FunctionToolset
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    ThinkingPart,
)
from pydantic_graph import End

from mtp.adapters import PydanticAdapter
from intent_core.aop import AOPEmitter
from intent_core.models.types import OutputSchema, UsageMetrics

from .base import Executor
from . import adapter
from .aop_consumer import AOPConsumer

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from pydantic_ai.models import Model
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.run import AgentRunResult
    from intent_core.runtime.event import EventBus
    from intent_core.runtime.instance_port import RuntimeInstance
    from intent_core.runtime.oracle_function import OracleRuntimeDeps
    from mtp.infra.registry import Registry


@runtime_checkable
class _SupportsRunStreamEvents(Protocol):
    def run_stream_events(
        self,
        prompt: str,
        *,
        deps: OracleRuntimeDeps | None = None,
        message_history: Sequence[ModelMessage] | None = None,
    ) -> AsyncIterable[object]: ...


@runtime_checkable
class _SupportsAgentIter(Protocol):
    def iter(
        self,
        prompt: str,
        *,
        deps: OracleRuntimeDeps | None = None,
        message_history: Sequence[ModelMessage] | None = None,
    ) -> AsyncContextManager[object]: ...


class PydanticExecutor(Executor):
    """Executor based on Pydantic AI."""

    def __init__(self, model: Model, event_bus: EventBus | None = None):
        super().__init__(model, event_bus)

    def clone(self) -> "PydanticExecutor":
        clone = PydanticExecutor(model=self.model, event_bus=self.event_bus)
        return self._copy_runtime_bindings_to(clone)

    async def run(
        self,
        prompt: str,
        *,
        schema: OutputSchema | None = None,
        system: str | None = None,
        deps: OracleRuntimeDeps | None = None,
        message_history: Sequence[ModelMessage] | None = None,
        registry: Registry | None = None,
        allow_tools: bool = True,
        session_id: str | None = None,
    ) -> "AgentResponse":
        turn_id = self._make_turn_id()
        agent_name = self.__class__.__name__
        owns_session = session_id is None
        aop_session_id = session_id or uuid4().hex
        consumer = AOPConsumer(self.event_bus)
        emitter = AOPEmitter(aop_session_id, agent_name, turn_id, self.event_bus)
        model_name = getattr(self.model, "model_name", None)
        started = emitter.session_started(
            model_name if isinstance(model_name, str) else str(self.model or "")
        )
        if started is not None:
            consumer.handle(started)
        consumer.handle(emitter.turn_started())
        consumer.handle(
            emitter.message(prompt, role="user", message_id=f"{turn_id}:input")
        )

        # Publish turn start + prompt events
        self._publish_turn_start(turn_id, agent_name, prompt, system)

        # Create agent — pass instance from deps so that workspace tools
        # (memory, fs, craft, etc.) are available as builtins in python_exec.
        mtp_instance = deps.instance if deps is not None else None
        ai_agent = self._create_agent(
            schema,
            system,
            registry=registry,
            allow_tools=allow_tools,
            instance=mtp_instance,
            mcp_url=deps.mcp_url if deps is not None else None,
            prefer_bound_runtime_tools=(
                deps.prefer_bound_runtime_tools if deps is not None else False
            ),
        )

        # Merge history: directly-passed message_history takes priority, deps.history appended
        hist = message_history
        if deps and deps.history:
            from intent_core.tracing.history import events_to_pydantic_history

            deps_hist = events_to_pydantic_history(deps.history)
            hist = (hist or []) + deps_hist

        # Inject user messages as independent ModelRequest entries
        user_msgs = deps.user_messages if deps else []
        if user_msgs:
            from pydantic_ai.messages import UserPromptPart

            extra = [ModelRequest(parts=[UserPromptPart(content=m)]) for m in user_msgs]
            hist = (hist or []) + extra

        try:
            result = await self._run_agent(
                ai_agent,
                prompt=prompt,
                deps=deps,
                hist=hist,
                consumer=consumer,
                emitter=emitter,
                aop_session_id=aop_session_id,
                agent_name=agent_name,
            )
        except Exception as exc:
            # Diagnostic: capture the exact shape of the LAST model response
            # when pydantic-ai raises so we can tell whether the LLM really
            # returned an empty payload, a tool-only response, or something
            # else. This log is the forensic evidence we need to decide
            # whether to reinstate absorb or fix the root cause.
            import traceback

            last_msgs: list[object] = []
            try:
                last_msgs = []
            except Exception:
                pass
            if not last_msgs and hist:
                last_msgs = list(hist)
            diag_parts = []
            for idx, msg in enumerate(last_msgs[-3:]):
                try:
                    parts_repr = getattr(msg, "parts", None)
                    kind = type(msg).__name__
                    diag_parts.append(f"  [-{3 - idx}] {kind}: parts={parts_repr!r}")
                except Exception as part_exc:
                    diag_parts.append(f"  [-{3 - idx}] <repr failed: {part_exc}>")
            log.error(
                "PydanticExecutor.run raised %s: %s\n"
                "  turn_id=%s agent=%s\n"
                "  schema=%r system=%r\n"
                "  last_messages (up to 3):\n%s\n"
                "  traceback:\n%s",
                type(exc).__name__,
                str(exc)[:500],
                turn_id,
                agent_name,
                schema,
                (system or "")[:200],
                "\n".join(diag_parts) or "  (no messages captured)",
                "".join(traceback.format_exception(exc))[-1500:],
            )
            raise

        if not result:
            raise RuntimeError("No result from agent")

        usage = result.usage
        if not hasattr(usage, "input_tokens") and callable(usage):
            usage = usage()

        # Publish message events and turn complete
        msg_events = self._publish_messages(turn_id, agent_name, result)
        usage_dict: UsageMetrics = (
            {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "total_tokens": usage.total_tokens,
            }
            if usage
            else {}
        )
        self._publish_turn_complete(
            turn_id,
            agent_name,
            len(msg_events),
            usage_dict,
        )

        # Build response
        output = result.output
        if isinstance(output, str):
            raw = output
        elif isinstance(output, BaseModel):
            raw = output.model_dump_json()
        else:
            raw = str(output)

        if raw:
            consumer.handle(emitter.message(raw))
        if usage_dict:
            consumer.handle(emitter.usage(usage_dict))
        consumer.handle(emitter.turn_ended())
        if owns_session:
            ended = emitter.session_ended()
            if ended is not None:
                consumer.handle(ended)

        return self._build_agent_response(output, raw, usage_dict)

    def _create_agent(
        self,
        schema: OutputSchema | None,
        system: str | None,
        registry: Registry | None = None,
        *,
        allow_tools: bool = True,
        instance: "RuntimeInstance | None" = None,
        mcp_url: str | None = None,
        prefer_bound_runtime_tools: bool = False,
    ) -> PydanticAIAgent:
        effective_registry = registry or self._registry
        toolsets: list[object] = []
        effective_mcp_url = mcp_url or self.mcp_url
        if allow_tools:
            if (
                instance is not None
                or prefer_bound_runtime_tools
                or not effective_mcp_url
            ):
                mtp_adapter = PydanticAdapter(
                    instance=instance, registry=effective_registry
                )
                toolsets.append(FunctionToolset(tools=[mtp_adapter.tool()]))
            else:
                from pydantic_ai.mcp import MCPServerStreamableHTTP

                toolsets.append(MCPServerStreamableHTTP(url=effective_mcp_url))
        kwargs: dict[str, object] = {
            "model": self.model,
            "output_type": schema if schema is not None else str,
            "toolsets": toolsets,
            # pydantic-ai's default output_retries=1 means "try once, if the
            # model goes silent after a terminal tool call, raise". Real
            # gpt-5.4 hits this ~20% of the time (measured). Bumping to 5
            # lets pydantic-ai prompt the model "please respond" a few more
            # times, which typically produces a short confirmation and
            # terminates cleanly.
            "output_retries": 5,
        }
        if system:
            kwargs["system_prompt"] = system
        return PydanticAIAgent(**kwargs)

    async def _run_agent(
        self,
        ai_agent: PydanticAIAgent,
        *,
        prompt: str,
        deps: OracleRuntimeDeps | None,
        hist: Sequence[ModelMessage] | None,
        consumer: AOPConsumer,
        emitter: AOPEmitter,
        aop_session_id: str,
        agent_name: str,
    ) -> AgentRunResult[object] | None:
        if isinstance(ai_agent, _SupportsRunStreamEvents):
            return await self._run_agent_with_stream_events(
                ai_agent,
                prompt=prompt,
                deps=deps,
                hist=hist,
                consumer=consumer,
                emitter=emitter,
                aop_session_id=aop_session_id,
                agent_name=agent_name,
            )

        if isinstance(ai_agent, _SupportsAgentIter):
            return await self._run_agent_with_iter(
                ai_agent,
                prompt=prompt,
                deps=deps,
                hist=hist,
                consumer=consumer,
                emitter=emitter,
                aop_session_id=aop_session_id,
                agent_name=agent_name,
            )

        raise RuntimeError(
            "Pydantic agent does not expose a supported streaming interface"
        )

    async def _run_agent_with_iter(
        self,
        ai_agent: PydanticAIAgent,
        *,
        prompt: str,
        deps: OracleRuntimeDeps | None,
        hist: Sequence[ModelMessage] | None,
        consumer: AOPConsumer,
        emitter: AOPEmitter,
        aop_session_id: str,
        agent_name: str,
    ) -> AgentRunResult[object] | None:
        agent_with_iter = cast(_SupportsAgentIter, ai_agent)
        async with agent_with_iter.iter(
            prompt, deps=deps, message_history=hist
        ) as agent_run:
            next_node = agent_run.next_node
            while not isinstance(next_node, End):
                if isinstance(next_node, ModelRequestNode):
                    async with next_node.stream(agent_run.ctx) as event_stream:
                        await self._publish_stream(
                            event_stream, consumer, emitter, aop_session_id, agent_name
                        )
                elif isinstance(next_node, CallToolsNode):
                    async with next_node.stream(agent_run.ctx) as event_stream:
                        await self._publish_stream(
                            event_stream, consumer, emitter, aop_session_id, agent_name
                        )

                next_node = await agent_run.next(next_node)

            return agent_run.result

    async def _run_agent_with_stream_events(
        self,
        ai_agent: PydanticAIAgent,
        *,
        prompt: str,
        deps: OracleRuntimeDeps | None,
        hist: Sequence[ModelMessage] | None,
        consumer: AOPConsumer,
        emitter: AOPEmitter,
        aop_session_id: str,
        agent_name: str,
    ) -> AgentRunResult[object] | None:
        result: AgentRunResult[object] | None = None
        agent_with_stream = cast(_SupportsRunStreamEvents, ai_agent)
        async for event in agent_with_stream.run_stream_events(
            prompt, deps=deps, message_history=hist
        ):
            if isinstance(event, AgentRunResultEvent):
                result = event.result
                continue
            self._publish_event(event, consumer, emitter, aop_session_id, agent_name)

        return result

    async def _publish_stream(
        self,
        events: AsyncIterable[object],
        consumer: AOPConsumer,
        emitter: AOPEmitter,
        aop_session_id: str,
        agent_name: str,
    ) -> None:
        async for event in events:
            self._publish_event(event, consumer, emitter, aop_session_id, agent_name)

    def _publish_event(
        self,
        event: object,
        consumer: AOPConsumer,
        emitter: AOPEmitter,
        aop_session_id: str,
        agent_name: str,
    ) -> None:
        # Diagnostic: log model-response events at DEBUG so a post-mortem can
        # see exactly what the LLM emitted before a failure. Keep it compact.
        try:
            from pydantic_ai.messages import (
                FinalResultEvent,
                FunctionToolCallEvent,
                FunctionToolResultEvent,
                PartStartEvent,
                TextPart,
                ThinkingPart,
                ToolCallPart,
            )

            if isinstance(event, PartStartEvent):
                part = event.part
                kind = type(part).__name__
                if isinstance(part, TextPart):
                    preview = (part.content or "")[:120]
                    log.debug("stream: text part start: %r", preview)
                elif isinstance(part, ToolCallPart):
                    log.debug(
                        "stream: tool call: %s args=%s",
                        part.tool_name,
                        str(part.args)[:200],
                    )
                else:
                    log.debug("stream: part start kind=%s", kind)
            elif isinstance(event, FunctionToolCallEvent):
                log.debug("stream: tool_call_event: %s", event.part.tool_name)
            elif isinstance(event, FunctionToolResultEvent):
                r = event.result
                result_str = str(getattr(r, "content", r))[:150]
                log.debug("stream: tool_result_event: %s", result_str)
        except Exception:
            pass

        generated = None
        message_id = f"{emitter.turn_id}:assistant"
        if isinstance(event, PartStartEvent):
            if isinstance(event.part, ThinkingPart) and event.part.content:
                generated = emitter.reasoning_delta(event.part.content, message_id)
            elif isinstance(event.part, TextPart) and event.part.content:
                generated = emitter.message_delta(event.part.content, message_id)
        elif isinstance(event, PartDeltaEvent):
            kind = event.delta.part_delta_kind
            if kind == "thinking-delta" and event.delta.content_delta:
                generated = emitter.reasoning_delta(
                    event.delta.content_delta, message_id
                )
            elif kind == "text" and event.delta.content_delta:
                generated = emitter.message_delta(event.delta.content_delta, message_id)
        elif isinstance(event, FunctionToolCallEvent):
            generated = emitter.tool_call(
                event.part.tool_call_id,
                event.part.tool_name,
                adapter._parse_tool_args(event.part.args),
            )
        elif isinstance(event, FunctionToolResultEvent):
            generated = emitter.tool_result(
                event.tool_call_id, event.result.tool_name, event.result.content
            )
        if generated is not None:
            consumer.handle(generated)

    def _publish_messages(
        self,
        turn_id: str,
        agent_name: str,
        result: AgentRunResult[object],
    ) -> list["ModelRequestEvent | ModelResponseEvent"]:
        if not self.event_bus:
            return []
        events: list["ModelRequestEvent | ModelResponseEvent"] = []
        for idx, msg in enumerate(result.new_messages()):
            ctx = adapter.EventContext(
                turn_id=turn_id, agent_name=agent_name, message_index=idx
            )
            if msg.kind == "request":
                evt = adapter.request_event(cast(ModelRequest, msg), ctx)
            elif msg.kind == "response":
                evt = adapter.response_event(cast(ModelResponse, msg), ctx)
            else:
                continue
            self.event_bus.publish(evt)
            events.append(evt)
        return events
