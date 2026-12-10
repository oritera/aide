"""OpenCode executor implementation.

Uses the ``opencode-ai`` Python SDK to communicate with a running OpenCode
server instance.  The executor manages sessions, streams SSE events, and
publishes fine-grained APG events through the event bus.

Requires a running OpenCode server (``opencode serve``).
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from intent_core.aop import AOPEmitter

from .aop_consumer import AOPConsumer

log = logging.getLogger(__name__)

try:
    from opencode_ai import AsyncOpencode
    from opencode_ai.types import (
        TextPart as OcTextPart,
        ToolPart as OcToolPart,
        StepFinishPart as OcStepFinishPart,
        AssistantMessage as OcAssistantMessage,
        ToolStateCompleted,
        ToolStateRunning,
        ToolStateError,
        ToolStatePending,
    )
    from opencode_ai.types.event_list_response import (
        EventMessageUpdated,
        EventMessagePartUpdated,
        EventSessionIdle,
        EventSessionError,
    )
    _OPENCODE_IMPORT_ERROR: ModuleNotFoundError | None = None
except ModuleNotFoundError as exc:
    AsyncOpencode = None  # type: ignore[assignment]

    class _MissingOpenCodeType:
        """Sentinel used when opencode-ai is not installed."""

    OcTextPart = _MissingOpenCodeType
    OcToolPart = _MissingOpenCodeType
    OcStepFinishPart = _MissingOpenCodeType
    OcAssistantMessage = _MissingOpenCodeType
    ToolStateCompleted = _MissingOpenCodeType
    ToolStateRunning = _MissingOpenCodeType
    ToolStateError = _MissingOpenCodeType
    ToolStatePending = _MissingOpenCodeType
    EventMessageUpdated = _MissingOpenCodeType
    EventMessagePartUpdated = _MissingOpenCodeType
    EventSessionIdle = _MissingOpenCodeType
    EventSessionError = _MissingOpenCodeType
    _OPENCODE_IMPORT_ERROR = exc

from .base import Executor
from . import adapter
from intent_core.models.types import RuntimeMap, UsageMetrics

if TYPE_CHECKING:
    from intent_core.runtime.event import EventBus
    from intent_core.runtime.oracle_function import OracleRuntimeDeps
    from mtp.infra.registry import Registry

from intent_core.models import (
    MessageKind,
    MessagePart,
    MessageStartEvent,
    ModelRequestEvent,
    ModelResponseEvent,
)


def _initial_request_message(
    turn_id: str,
    agent_name: str,
    prompt: str,
    system: str | None,
) -> ModelRequestEvent:
    return ModelRequestEvent(
        turn_id=turn_id,
        agent_name=agent_name,
        message_index=0,
        parts=[MessagePart(part_kind="user-prompt", content=prompt)],
        instructions=system,
        timestamp=adapter._now(),
    )


def _token_usage(input_tokens: int, output_tokens: int) -> UsageMetrics:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }


@dataclass
class _ResponseSnapshot:
    event: ModelResponseEvent
    part_order: list[str] = field(default_factory=list)
    parts_by_id: dict[str, MessagePart] = field(default_factory=dict)

    def upsert_part(self, part_id: str, part: MessagePart) -> None:
        if part_id not in self.parts_by_id:
            self.part_order.append(part_id)
        self.parts_by_id[part_id] = part
        self.event.parts = [self.parts_by_id[key] for key in self.part_order]


class OpenCodeExecutor(Executor):
    """Executor based on OpenCode SDK with persistent session.

    Connects to a running OpenCode server and uses its session/chat API.
    SSE events are streamed for real-time observability:
    - ``EventMessagePartUpdated`` (TextPart/ToolPart) → native AOPEvent
    - ``EventMessageUpdated`` (AssistantMessage) → usage extraction
    - ``EventSessionIdle``                      → turn completion
    """

    def __init__(
        self,
        model_id: str = "claude-sonnet-4-20250514",
        provider_id: str = "anthropic",
        event_bus: EventBus | None = None,
        *,
        base_url: str | None = None,
        mode: str | None = None,
    ):
        super().__init__(model_id, event_bus)
        self.model_id = model_id
        self.provider_id = provider_id
        self.base_url = base_url
        self.mode = mode or "code"
        self._client: AsyncOpencode | None = None
        self._session_id: str | None = None

    def clone(self) -> "OpenCodeExecutor":
        clone = OpenCodeExecutor(
            model_id=self.model_id,
            provider_id=self.provider_id,
            event_bus=self.event_bus,
            base_url=self.base_url,
            mode=self.mode,
        )
        return self._copy_runtime_bindings_to(clone)

    # ---- Lifecycle ----

    async def connect(self) -> None:
        """Establish connection to OpenCode server and create a session."""
        if self._client is not None:
            return
        if AsyncOpencode is None:
            raise RuntimeError(
                "OpenCode support requires the optional 'opencode-ai' package."
            ) from _OPENCODE_IMPORT_ERROR
        kwargs: dict[str, str] = {}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        self._client = AsyncOpencode(**kwargs)

        # extra_body={} works around an SDK bug where POST with no body
        # sends Content-Type: application/json, causing server to reject
        # it as "Malformed JSON".
        session = await self._client.session.create(extra_body={})
        self._session_id = session.id

    async def disconnect(self) -> None:
        """Tear down the client connection."""
        if self._client is not None:
            if self._session_id:
                try:
                    await self._client.session.delete(self._session_id)
                except Exception as e:
                    log.debug("Session delete failed: %s", e)
                self._session_id = None
            await self._client.close()
            self._client = None

    # ---- Core execution ----

    async def run(
        self,
        prompt: str,
        *,
        system: str | None = None,
        deps: OracleRuntimeDeps | None = None,
        registry: Registry | None = None,
        allow_tools: bool = True,
        session_id: str | None = None,
    ) -> "AgentResponse":
        turn_id = self._make_turn_id()
        agent_name = self.__class__.__name__
        requested_session_id = session_id
        owns_session = requested_session_id is None

        await self.connect()
        client = self._client
        assert client is not None
        session_id = self._session_id
        assert session_id is not None
        consumer = AOPConsumer(self.event_bus)
        emitter = AOPEmitter(requested_session_id or session_id, agent_name, turn_id, self.event_bus)
        started = emitter.session_started(self.model_id)
        if started is not None:
            consumer.handle(started)
        consumer.handle(emitter.turn_started())
        consumer.handle(emitter.message(prompt, role="user", message_id=f"{turn_id}:input"))

        # Inject user messages as independent conversation turns
        user_msgs = deps.user_messages if deps else []
        for msg_text in user_msgs:
            await self._send_and_drain(session_id, msg_text)

        self._publish_turn_start(turn_id, agent_name, prompt, system)

        next_idx = self._make_msg_counter()
        turn_messages: list[ModelRequestEvent | ModelResponseEvent] = [
            _initial_request_message(turn_id, agent_name, prompt, system),
        ]
        response_snapshots: dict[str, _ResponseSnapshot] = {}
        emitted_tool_returns: set[str] = set()

        # Subscribe to SSE BEFORE sending chat to avoid missing events
        event_stream = await client.event.list()

        chat_kwargs: RuntimeMap = {
            "model_id": self.model_id,
            "provider_id": self.provider_id,
            "parts": [{"type": "text", "text": prompt}],
        }
        if system:
            chat_kwargs["system"] = system
        if self.mode:
            chat_kwargs["mode"] = self.mode

        # Chat runs concurrently — response arrives via SSE
        chat_task = asyncio.create_task(
            client.session.chat(session_id, **chat_kwargs)
        )

        final_text_parts: list[str] = []
        usage: UsageMetrics = {}
        response_started = False

        try:
            async for event in event_stream:
                if isinstance(event, EventMessagePartUpdated):
                    part = event.properties.part
                    if part.session_id != session_id:
                        continue

                    if isinstance(part, OcTextPart):
                        if part.text:
                            if not response_started:
                                self._publish_message_start(
                                    turn_id, agent_name, next_idx(), MessageKind.RESPONSE,
                                )
                                response_started = True
                            self._record_text_snapshot(
                                part,
                                turn_id=turn_id,
                                agent_name=agent_name,
                                turn_messages=turn_messages,
                                response_snapshots=response_snapshots,
                            )
                            final_text_parts.append(part.text)

                    elif isinstance(part, OcToolPart):
                        self._process_tool_part(
                            part, turn_id, agent_name, next_idx,
                            response_started, consumer, emitter,
                        )
                        self._record_tool_snapshot(
                            part,
                            turn_id=turn_id,
                            agent_name=agent_name,
                            turn_messages=turn_messages,
                            response_snapshots=response_snapshots,
                            emitted_tool_returns=emitted_tool_returns,
                        )
                        if not response_started:
                            response_started = True

                    elif isinstance(part, OcStepFinishPart):
                        if part.tokens:
                            inp = int(part.tokens.input)
                            out = int(part.tokens.output)
                            usage["input_tokens"] = usage.get("input_tokens", 0) + inp
                            usage["output_tokens"] = usage.get("output_tokens", 0) + out
                        if part.cost:
                            usage["total_cost_usd"] = usage.get("total_cost_usd", 0) + part.cost
                        snapshot = response_snapshots.get(part.message_id)
                        if snapshot is not None and part.tokens:
                            snapshot.event.usage = _token_usage(
                                int(part.tokens.input),
                                int(part.tokens.output),
                            )

                elif isinstance(event, EventMessageUpdated):
                    info = event.properties.info
                    if info.session_id != session_id:
                        continue
                    if isinstance(info, OcAssistantMessage):
                        if info.tokens:
                            usage["input_tokens"] = int(info.tokens.input)
                            usage["output_tokens"] = int(info.tokens.output)
                        if info.cost:
                            usage["total_cost_usd"] = info.cost
                        snapshot = response_snapshots.get(info.id)
                        if snapshot is not None:
                            snapshot.event.model_name = info.api_model_id or self.model_id
                            snapshot.event.provider_name = info.provider_id or self.provider_id
                            if info.tokens:
                                snapshot.event.usage = _token_usage(
                                    int(info.tokens.input),
                                    int(info.tokens.output),
                                )

                elif isinstance(event, EventSessionIdle):
                    if event.properties.session_id == session_id:
                        break

                elif isinstance(event, EventSessionError):
                    if event.properties.session_id == session_id:
                        err = event.properties.error
                        consumer.handle(emitter.error(str(err)))
                        final_text_parts.append(f"\n[error] {err}")
                        break

        finally:
            if not chat_task.done():
                chat_task.cancel()
                try:
                    await chat_task
                except asyncio.CancelledError:
                    pass
                except Exception as e:
                    log.debug("Unexpected error awaiting cancelled task: %s", e)

        if "input_tokens" in usage and "output_tokens" in usage:
            usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]

        # Last text part is the final answer (earlier ones may be partial updates)
        final_text = self._final_text_from_messages(turn_messages)
        if not final_text and final_text_parts:
            final_text = final_text_parts[-1]

        self._publish_message_events(turn_messages)
        self._publish_turn_complete(
            turn_id,
            agent_name,
            len(turn_messages),
            usage,
        )

        output = final_text
        if final_text:
            consumer.handle(emitter.message(final_text))
        if usage:
            consumer.handle(emitter.usage(usage, self.model_id))
        consumer.handle(emitter.turn_ended())
        if owns_session:
            ended = emitter.session_ended()
            if ended is not None:
                consumer.handle(ended)
        return self._build_agent_response(output, final_text, usage)

    # ---- SSE event handlers ----

    def _process_tool_part(
        self,
        part: OcToolPart,
        turn_id: str,
        agent_name: str,
        next_idx: Callable[[], int],
        response_started: bool,
        consumer: AOPConsumer,
        emitter: AOPEmitter,
    ) -> None:
        state = part.state
        if isinstance(state, (ToolStatePending, ToolStateRunning)):
            if not response_started:
                self._publish_message_start(
                    turn_id, agent_name, next_idx(), MessageKind.RESPONSE,
                )
            args: RuntimeMap = {}
            if isinstance(state, ToolStateRunning) and isinstance(state.input, dict):
                args = dict(state.input)
            consumer.handle(emitter.tool_call(part.call_id, part.tool, args))

        elif isinstance(state, ToolStateCompleted):
            consumer.handle(emitter.tool_result(part.call_id, part.tool, state.output))

        elif isinstance(state, ToolStateError):
            consumer.handle(emitter.tool_result(part.call_id, part.tool, f"[error] {state.error}", True))

    def _ensure_response_snapshot(
        self,
        message_id: str,
        *,
        turn_id: str,
        agent_name: str,
        turn_messages: list[ModelRequestEvent | ModelResponseEvent],
        response_snapshots: dict[str, _ResponseSnapshot],
    ) -> _ResponseSnapshot:
        snapshot = response_snapshots.get(message_id)
        if snapshot is not None:
            return snapshot

        response_event = ModelResponseEvent(
            turn_id=turn_id,
            agent_name=agent_name,
            message_index=len(turn_messages),
            parts=[],
            model_name=self.model_id,
            provider_name=self.provider_id,
            timestamp=adapter._now(),
        )
        snapshot = _ResponseSnapshot(event=response_event)
        response_snapshots[message_id] = snapshot
        turn_messages.append(response_event)
        return snapshot

    def _record_text_snapshot(
        self,
        part: OcTextPart,
        *,
        turn_id: str,
        agent_name: str,
        turn_messages: list[ModelRequestEvent | ModelResponseEvent],
        response_snapshots: dict[str, _ResponseSnapshot],
    ) -> None:
        snapshot = self._ensure_response_snapshot(
            part.message_id,
            turn_id=turn_id,
            agent_name=agent_name,
            turn_messages=turn_messages,
            response_snapshots=response_snapshots,
        )
        snapshot.upsert_part(
            part.id,
            MessagePart(part_kind="text", content=part.text),
        )

    def _record_tool_snapshot(
        self,
        part: OcToolPart,
        *,
        turn_id: str,
        agent_name: str,
        turn_messages: list[ModelRequestEvent | ModelResponseEvent],
        response_snapshots: dict[str, _ResponseSnapshot],
        emitted_tool_returns: set[str],
    ) -> None:
        snapshot = self._ensure_response_snapshot(
            part.message_id,
            turn_id=turn_id,
            agent_name=agent_name,
            turn_messages=turn_messages,
            response_snapshots=response_snapshots,
        )

        state = part.state
        args: RuntimeMap = {}
        if isinstance(state, ToolStateRunning) and isinstance(state.input, dict):
            args = dict(state.input)

        snapshot.upsert_part(
            part.id,
            MessagePart(
                part_kind="tool-call",
                tool_name=part.tool,
                tool_call_id=part.call_id,
                args=args,
            ),
        )

        if part.call_id in emitted_tool_returns:
            return

        content: object | None = None
        if isinstance(state, ToolStateCompleted):
            content = state.output
        elif isinstance(state, ToolStateError):
            content = f"[error] {state.error}"
        else:
            return

        turn_messages.append(ModelRequestEvent(
            turn_id=turn_id,
            agent_name=agent_name,
            message_index=len(turn_messages),
            parts=[
                MessagePart(
                    part_kind="tool-return",
                    tool_name=part.tool,
                    tool_call_id=part.call_id,
                    content=content,
                ),
            ],
            timestamp=adapter._now(),
        ))
        emitted_tool_returns.add(part.call_id)

    @staticmethod
    def _final_text_from_messages(
        turn_messages: list[ModelRequestEvent | ModelResponseEvent],
    ) -> str:
        for message in reversed(turn_messages):
            if not isinstance(message, ModelResponseEvent):
                continue
            text = "".join(
                str(part.content)
                for part in message.parts
                if part.part_kind == "text" and isinstance(part.content, str)
            )
            if text:
                return text
        return ""

    # ---- Helpers ----

    async def _send_and_drain(self, session_id: str, text: str) -> None:
        """Send a message and wait for the session to go idle.

        Chat must run concurrently with SSE consumption to avoid deadlock.
        """
        client = self._client
        assert client is not None

        event_stream = await client.event.list()
        chat_task = asyncio.create_task(
            client.session.chat(
                session_id,
                model_id=self.model_id,
                provider_id=self.provider_id,
                parts=[{"type": "text", "text": text}],
            )
        )
        try:
            async for event in event_stream:
                if isinstance(event, EventSessionIdle):
                    if event.properties.session_id == session_id:
                        break
        finally:
            if not chat_task.done():
                chat_task.cancel()
                try:
                    await chat_task
                except asyncio.CancelledError:
                    pass
                except Exception as e:
                    log.debug("Unexpected error awaiting cancelled task: %s", e)
            else:
                await chat_task

    def _publish_message_start(
        self, turn_id: str, agent_name: str, idx: int, kind: MessageKind,
    ) -> None:
        if not self.event_bus:
            return
        self.event_bus.publish(MessageStartEvent(
            turn_id=turn_id, agent_name=agent_name,
            message_index=idx, message_kind=kind,
            timestamp=adapter._now(),
        ))
