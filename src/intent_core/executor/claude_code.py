"""Claude Code SDK executor implementation.

Uses ``ClaudeSDKClient`` for persistent, bidirectional conversation so that
user messages injected mid-execution are sent as independent turns with full
LLM attention, and cross-node context is preserved within a session.
"""

from __future__ import annotations

import importlib.metadata
import json as _json
import logging
import os
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from claude_code_sdk import ClaudeSDKClient, ClaudeCodeOptions
from claude_code_sdk.types import (
    AssistantMessage,
    UserMessage,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ToolUseBlock,
    ToolResultBlock,
)

from .base import Executor, build_executor_env
from .aop_consumer import AOPConsumer
from intent_core.aop import AOPEmitter
from intent_core.models.types import OutputSchema

if TYPE_CHECKING:
    from intent_core.models.agent import AgentResponse
    from intent_core.runtime.event import EventBus
    from intent_core.runtime.oracle_function import OracleRuntimeDeps
    from mtp.infra.registry import Registry

log = logging.getLogger(__name__)

DEFAULT_DISALLOWED_TOOLS = (
    "EnterPlanMode",
    "AskUserQuestion",
    "ExitPlanMode",
    "Config",
)
_FORCE_DISCONNECT_VALIDATED_SDK_VERSIONS = frozenset({"0.0.25"})


def _running_as_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    if not callable(geteuid):
        return False
    try:
        return bool(geteuid() == 0)
    except OSError:
        return False


def _claude_code_sdk_version() -> str | None:
    try:
        return importlib.metadata.version("claude-code-sdk")
    except importlib.metadata.PackageNotFoundError:
        return None

# ── Claude Code SDK → AOP conversion ───────────────────────────

def _claude_msgs_to_aop(msg: object, emitter: AOPEmitter, message_id: str) -> list[object]:
    """Convert one Claude Code SDK message to generated AOP events."""
    if isinstance(msg, StreamEvent):
        event_data = msg.event
        if event_data.get("type") == "content_block_delta":
            delta = event_data.get("delta", {})
            if delta.get("type") == "text_delta":
                text = delta.get("text", "")
                if text:
                    return [emitter.message_delta(str(text), message_id)]
        return []

    if isinstance(msg, AssistantMessage):
        events: list[object] = []
        for block in msg.content:
            if isinstance(block, TextBlock):
                if block.text:
                    events.append(emitter.message(block.text, message_id=message_id))
            elif isinstance(block, ToolUseBlock):
                if not isinstance(block.input, dict):
                    raise ValueError(f"claude tool arguments must be an object: {block.input!r}")
                args = dict(block.input)
                events.append(emitter.tool_call(block.id, block.name, args))
            elif isinstance(block, ToolResultBlock):
                events.append(emitter.tool_result(block.tool_use_id, "", block.content or ""))
        return events

    if isinstance(msg, UserMessage):
        content = msg.content
        if isinstance(content, str):
            return []
        events = []
        for block in content:
            if isinstance(block, ToolResultBlock):
                events.append(emitter.tool_result(block.tool_use_id, "", block.content or ""))
        return events

    if isinstance(msg, ResultMessage):
        usage_data = msg.usage or {}
        inp = int(usage_data.get("input_tokens", 0))
        out = int(usage_data.get("output_tokens", 0))
        usage: dict = {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out}
        return [emitter.usage(usage)]

    return []


class ClaudeCodeExecutor(Executor):
    """Executor based on Claude Code SDK with persistent conversation.

    Uses ``ClaudeSDKClient`` so that:
    - User messages are sent as independent conversation turns (full LLM attention).
    - Cross-node context is preserved within a session.
    - StreamEvent  → TextPartEvent (real-time text deltas)
    - AssistantMessage → ToolCallPartEvent / ToolReturnPartEvent
    - ResultMessage → usage extraction + turn completion
    """

    def __init__(
            self,
            model: str = "claude-sonnet-4-20250514",
            event_bus: EventBus | None = None,
            *,
            permission_mode: str | None = None,
            max_turns: int | None = None,
            env: dict[str, str] | None = None,
            disallowed_tools: Sequence[str] | None = None,
    ):
        # Build options BEFORE super().__init__() because the base class
        # assigns self.mcp_url which triggers our property setter that
        # reads self.options.
        effective_permission_mode = permission_mode or "bypassPermissions"
        _env = dict(env or {})
        _env.setdefault("CLAUDECODE", "")
        _env.setdefault("CLAUDE_CODE_SESSION_ID", "")
        # Claude CLI blocks bypass mode for root unless it detects a sandboxed
        # environment. Aide commonly runs as root inside disposable labs.
        if effective_permission_mode == "bypassPermissions" and _running_as_root():
            _env.setdefault("IS_SANDBOX", "1")
        _env = build_executor_env(_env)
        blocked_tools = (
            DEFAULT_DISALLOWED_TOOLS
            if disallowed_tools is None
            else list(disallowed_tools)
        )
        self.options = ClaudeCodeOptions(
            model=model,
            system_prompt=None,  # set per-run
            include_partial_messages=True,  # enable StreamEvent deltas
            # Aide runs Claude Code in unattended agent loops where MCP tool
            # approval prompts would deadlock execution. Default to the SDK's
            # autonomous mode unless a caller explicitly overrides it.
            permission_mode=effective_permission_mode,
            max_turns=max_turns,
            env=_env,
            disallowed_tools=blocked_tools,
        )
        self._mcp_url: str | None = None
        super().__init__(model, event_bus)
        self._client: ClaudeSDKClient | None = None
        # Track the system prompt the current client was initialized with.
        # The SDK bakes --system-prompt into the CLI subprocess at connect()
        # time, so we must reconnect when it changes.
        self._active_system_prompt: str | None = None
        self._active_mcp_url: str | None = None
        # Track the last SDK session_id so we can resume after reconnect.
        self._last_session_id: str | None = None

    @property
    def mcp_url(self) -> str | None:
        return self._mcp_url

    @mcp_url.setter
    def mcp_url(self, url: str | None) -> None:
        self._mcp_url = url
        self._apply_options_mcp_url(url)

    def _apply_options_mcp_url(self, url: str | None) -> None:
        servers = (
            dict(self.options.mcp_servers)
            if isinstance(self.options.mcp_servers, dict)
            else {}
        )
        if url:
            servers["mtp"] = {"type": "http", "url": url}
        else:
            servers.pop("mtp", None)
        self.options.mcp_servers = servers

    def clone(self) -> "ClaudeCodeExecutor":
        """Return a disconnected clone preserving SDK and MCP options."""
        clone = ClaudeCodeExecutor(
            model=str(self.model),
            event_bus=self.event_bus,
            permission_mode=self.options.permission_mode,
            max_turns=self.options.max_turns,
            env=dict(self.options.env),
            disallowed_tools=list(self.options.disallowed_tools),
        )
        clone.options.mcp_servers = dict(self.options.mcp_servers or {})
        clone._active_mcp_url = self._active_mcp_url
        return self._copy_runtime_bindings_to(clone)

    def clone_for_template(
        self,
        *,
        template: str | None,
        infra_paths: Sequence[Path],
    ) -> "ClaudeCodeExecutor":
        _ = template
        _ = infra_paths
        return self

    async def connect(self) -> None:
        """Establish a persistent ClaudeSDKClient connection."""
        if self._client is not None:
            return
        # Clear nesting guard from the process env as well — some SDK
        # versions inherit os.environ directly rather than merging opts.env.
        import os as _os
        for _key in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID"):
            _os.environ.pop(_key, None)
        # Resume from last SDK session on reconnect
        if self._last_session_id:
            self.options.resume = self._last_session_id
            log.info(
                "ClaudeCodeExecutor.connect(): resuming session=%s model=%s",
                self._last_session_id, self.options.model,
            )
        else:
            log.info(
                "ClaudeCodeExecutor.connect(): model=%s",
                self.options.model,
            )
        client = ClaudeSDKClient(self.options)
        try:
            await client.connect()
        except Exception:
            # Reset so subsequent retries attempt a fresh connection.
            try:
                await client.disconnect()
            except Exception:
                pass
            raise
        finally:
            # Clear one-shot resume flag regardless of success/failure
            self.options.resume = None
        self._client = client
        self._active_system_prompt = self.options.system_prompt
        self._active_mcp_url = self._mcp_url
        log.info("ClaudeCodeExecutor: connected successfully")

    async def disconnect(self) -> None:
        """Tear down the client connection."""
        if self._client is not None:
            client = self._client
            try:
                await client.disconnect()
            except RuntimeError as exc:
                log.warning(
                    "ClaudeCodeExecutor.disconnect(): SDK disconnect failed; "
                    "forcing transport shutdown: %s",
                    exc,
                )
                try:
                    await self._force_disconnect(client)
                except Exception as force_exc:
                    raise RuntimeError(
                        "ClaudeCodeExecutor.disconnect() failed and the private SDK "
                        "force-disconnect fallback is incompatible with the installed "
                        "claude-code-sdk version or internals"
                    ) from force_exc
            self._client = None
            self._active_system_prompt = None
            self._active_mcp_url = None

    async def _force_disconnect(self, client: ClaudeSDKClient) -> None:
        """Best-effort fallback when SDK disconnect cannot run in this task."""
        # This path deliberately uses private SDK internals, so fail loudly when
        # the installed package version or object shape diverges from what was
        # validated in this repository.
        version = _claude_code_sdk_version()
        if version not in _FORCE_DISCONNECT_VALIDATED_SDK_VERSIONS:
            raise RuntimeError(
                "Forced Claude disconnect is only validated for claude-code-sdk "
                f"{sorted(_FORCE_DISCONNECT_VALIDATED_SDK_VERSIONS)}; found {version or 'unknown'}"
            )

        if not hasattr(client, "_query"):
            raise RuntimeError("ClaudeSDKClient no longer exposes private attribute _query")
        if not hasattr(client, "_transport"):
            raise RuntimeError("ClaudeSDKClient no longer exposes private attribute _transport")

        query = client._query  # type: ignore[attr-defined]
        transport = client._transport  # type: ignore[attr-defined]

        if query is not None:
            if not hasattr(query, "_closed"):
                raise RuntimeError("Claude SDK query object no longer exposes _closed")
            tg = getattr(query, "_tg", None)
            cancel_scope = getattr(tg, "cancel_scope", None)
            if cancel_scope is None or not hasattr(cancel_scope, "cancel"):
                raise RuntimeError(
                    "Claude SDK query object no longer exposes _tg.cancel_scope.cancel()"
                )
            query._closed = True
            cancel_scope.cancel()

        if transport is not None:
            close = getattr(transport, "close", None)
            if close is None or not callable(close):
                raise RuntimeError("Claude SDK transport no longer exposes an awaitable close()")
            try:
                await close()
            except Exception as exc:
                log.debug("Forced Claude transport close failed: %s", exc)

        client._query = None  # type: ignore[attr-defined]
        client._transport = None  # type: ignore[attr-defined]

    async def run(
            self,
            prompt: str,
            *,
            schema: OutputSchema | None = None,
            system: str | None = None,
            deps: OracleRuntimeDeps | None = None,
            registry: Registry | None = None,
            allow_tools: bool = True,
            session_id: str | None = None,
    ) -> "AgentResponse":
        # Claude Code SDK produces free text; schema is accepted for API
        # compatibility but ignored (structured output happens via the
        # reasoning oracle pass, not via executor-level schema validation).
        return await self._run_persistent(
            prompt,
            system=system,
            deps=deps,
            allow_tools=allow_tools,
            session_id=session_id,
        )

    async def _run_persistent(
            self,
            prompt: str,
            *,
            system: str | None = None,
            deps: OracleRuntimeDeps | None = None,
            allow_tools: bool = True,
            session_id: str | None = None,
    ) -> "AgentResponse":
        """Free-form call via persistent ``ClaudeSDKClient`` session."""
        turn_id = self._make_turn_id()
        agent_name = self.__class__.__name__
        effective_mcp_url = (
            deps.mcp_url if allow_tools and deps is not None and deps.mcp_url
            else self.mcp_url if allow_tools
            else None
        )

        if (
            self._client is not None
            and (
                self._active_system_prompt != system
                or self._active_mcp_url != effective_mcp_url
            )
        ):
            await self.disconnect()

        # Set system prompt via SDK option for new connections.
        self.options.system_prompt = system
        self._mcp_url = effective_mcp_url
        self._apply_options_mcp_url(effective_mcp_url)

        # Lazy-connect: establish persistent client on first run
        await self.connect()
        client = self._client
        assert client is not None

        # Inject user messages as independent conversation turns
        sdk_session_id = session_id or uuid4().hex
        owns_session = session_id is None
        user_msgs = deps.user_messages if deps else []
        for msg_text in user_msgs:
            await client.query(msg_text, session_id=sdk_session_id)
            async for _msg in client.receive_response():
                pass  # drain response for each user message turn

        self._publish_turn_start(turn_id, agent_name, prompt, system)
        consumer = AOPConsumer(self.event_bus)
        emitter = AOPEmitter(sdk_session_id, agent_name, turn_id, self.event_bus)
        started = emitter.session_started(self.model)
        if started is not None:
            consumer.handle(started)
        consumer.handle(emitter.turn_started())
        consumer.handle(emitter.message(prompt, role="user", message_id=f"{turn_id}:input"))
        self._last_session_id = sdk_session_id
        await client.query(prompt, session_id=sdk_session_id)

        final_text = ""
        message_id = f"{turn_id}:assistant"
        async for msg in client.receive_response():
            for event in _claude_msgs_to_aop(msg, emitter, message_id):
                consumer.handle(event)
            if isinstance(msg, ResultMessage):
                final_text = msg.result or ""

        consumer.handle(emitter.turn_ended())
        if owns_session:
            ended = emitter.session_ended()
            if ended is not None:
                consumer.handle(ended)

        self._publish_turn_complete(turn_id, agent_name, consumer.count, consumer.usage)
        return self._build_agent_response(
            final_text or consumer.final_text,
            final_text or consumer.final_text,
            consumer.usage,
        )
