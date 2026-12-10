"""Base executor interface."""

from __future__ import annotations

import copy
import itertools
import os
import uuid
from abc import ABC
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from intent_core.models.types import OutputSchema, UsageMetrics

if TYPE_CHECKING:
    from intent_core.models.agent import AgentResponse
    from intent_core.models.event import ModelRequestEvent, ModelResponseEvent
    from intent_core.runtime.event import EventBus
    from intent_core.runtime.oracle_function import OracleRuntimeDeps
    from mtp.infra.registry import Registry


_DEFAULT_EXECUTOR_ENV: dict[str, str] = {
    "AIDE_NON_INTERACTIVE": "1",
    "AIDE_SHELL_TTY": "0",
    "CI": "1",
    "DEBIAN_FRONTEND": "noninteractive",
    "NO_COLOR": "1",
    "PAGER": "cat",
    "MANPAGER": "cat",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "PIP_REQUIRE_VIRTUALENV": "1",
    "PIP_ROOT_USER_ACTION": "ignore",
    "PYTHONUNBUFFERED": "1",
    "TERM": "dumb",
}


def build_executor_env(
    extra: Mapping[str, str] | None = None,
    *,
    workspace: Path | None = None,
    workspace_name: str = "",
) -> dict[str, str]:
    """Build a conservative executor environment for unattended agent shells."""
    env = os.environ.copy()
    for key, value in _DEFAULT_EXECUTOR_ENV.items():
        env.setdefault(key, value)
    if workspace is not None:
        env.setdefault("AIDE_WORKSPACE_ROOT", str(workspace))
    if workspace_name:
        env.setdefault("AIDE_WORKSPACE_NAME", workspace_name)
    if extra:
        env.update(extra)
    return env


class Executor(ABC):
    """Base executor interface with shared event-publishing helpers.

    ``model`` is intentionally ``object`` in the base class because each
    backend stores a different handle: claude_code / codex / opencode use a
    ``str`` model name, while PydanticExecutor holds a ``pydantic_ai.Model``
    instance. Subclasses narrow the type in their own ``__init__`` signature.
    """

    def __init__(
        self,
        model: object | None = None,
        event_bus: EventBus | None = None,
        *,
        mcp_url: str | None = None,
    ):
        self.model = model
        self.event_bus = event_bus
        self.mcp_url = mcp_url
        self._registry: Registry | None = None
        self.workspace: Path | None = None
        self.workspace_name: str = ""
        self.infra_paths: list[Path] = []

    def clone(self) -> "Executor":
        """Return a disconnected copy that preserves runtime bindings.

        The default implementation is intentionally conservative: it uses a
        shallow copy, reapplies the shared runtime bindings, and clears any
        executor-local registry cache. Executors with live clients, subprocess
        handles, or other connection state must override this method.
        """
        try:
            clone = copy.copy(self)
        except Exception as exc:  # pragma: no cover - fallback for exotic executors
            raise NotImplementedError(
                f"{type(self).__name__}.clone() must be implemented for this executor"
            ) from exc
        clone.model = self.model
        clone.event_bus = self.event_bus
        clone._registry = None
        return self._copy_runtime_bindings_to(clone)

    def bind_workspace(self, workspace: Path | None) -> None:
        """Attach or clear the workspace context for this executor."""
        self.workspace = workspace

    def bind_runtime(
        self,
        *,
        infra_paths: Sequence[Path] | None = None,
        workspace: Path | None = None,
        workspace_name: str | None = None,
        mcp_url: str | None = None,
    ) -> "Executor":
        """Apply runtime bindings. Only non-None fields are updated."""
        if infra_paths is not None:
            self.infra_paths = list(infra_paths)
        if workspace is not None:
            self.bind_workspace(workspace)
        if workspace_name is not None:
            self.workspace_name = workspace_name
        if mcp_url is not None:
            self.mcp_url = mcp_url
        return self

    def _copy_runtime_bindings_to(self, clone: "Executor") -> "Executor":
        """Copy shared workspace bindings into a cloned executor."""
        clone.infra_paths = list(self.infra_paths)
        clone.workspace = self.workspace
        clone.workspace_name = self.workspace_name
        clone.mcp_url = self.mcp_url
        return clone

    def _executor_env(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """Return the subprocess environment for executor-managed shells."""
        return build_executor_env(
            extra,
            workspace=self.workspace,
            workspace_name=self.workspace_name,
        )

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
    ) -> AgentResponse:
        """Execute and return AgentResponse."""
        raise NotImplementedError

    async def disconnect(self) -> None:
        """Clean up resources. Override in subclasses that need cleanup."""

    async def connect(self) -> None:
        """Prepare executor resources before a run. Override when needed."""

    def clone_for_template(
        self,
        *,
        template: str | None,
        infra_paths: Sequence[Path],
    ) -> "Executor":
        """Return an executor configured for a pattern template."""
        _ = template
        _ = infra_paths
        return self

    # ── Shared helpers (used by subclasses) ──────────────────────────

    @staticmethod
    def _make_turn_id() -> str:
        return str(uuid.uuid4())

    @staticmethod
    def _make_msg_counter() -> Callable[[], int]:
        counter = itertools.count()
        return lambda: next(counter)

    def _publish_turn_start(
        self, turn_id: str, agent_name: str, prompt: str, system: str | None,
    ) -> None:
        """Publish ConversationTurnStartEvent + system/user prompt events."""
        if not self.event_bus:
            return
        from . import adapter
        from intent_core.models import ConversationTurnStartEvent

        self.event_bus.publish(ConversationTurnStartEvent(
            turn_id=turn_id, agent_name=agent_name,
            user_prompt=prompt, system_prompt=system,
            timestamp=adapter._now(),
        ))
        ctx = adapter.EventContext(turn_id=turn_id, agent_name=agent_name)
        if system:
            self.event_bus.publish(adapter.system_prompt_event(system, ctx))
        self.event_bus.publish(adapter.user_prompt_event(prompt, ctx))

    def _publish_turn_complete(
        self,
        turn_id: str,
        agent_name: str,
        total_messages: int,
        usage: UsageMetrics,
    ) -> None:
        """Publish ConversationTurnCompleteEvent with token usage."""
        if not self.event_bus:
            return
        from . import adapter
        from intent_core.models import ConversationTurnCompleteEvent

        token_keys = ("input_tokens", "output_tokens", "total_tokens")
        token_usage = {k: v for k, v in usage.items() if k in token_keys} or None
        self.event_bus.publish(ConversationTurnCompleteEvent(
            turn_id=turn_id, agent_name=agent_name,
            total_messages=total_messages,
            total_usage=token_usage,
            timestamp=adapter._now(),
        ))

    def _publish_message_event(
        self,
        message: "ModelRequestEvent | ModelResponseEvent",
    ) -> None:
        if self.event_bus:
            self.event_bus.publish(message)

    def _publish_message_events(
        self,
        messages: Sequence["ModelRequestEvent | ModelResponseEvent"],
    ) -> None:
        if not self.event_bus:
            return
        for message in messages:
            self.event_bus.publish(message)

    @staticmethod
    def _build_agent_response(
        output: object, raw_response: str, usage: UsageMetrics,
    ) -> "AgentResponse":
        """Construct AgentResponse from executor output.

        Two distinct shapes land here:

        - Structured output (Pydantic model) — e.g. ``TitleSummary`` from
          ``oracle.reasoning(schema=TitleSummary)``. Forward the typed
          instance to :attr:`AgentResponse.data`; leave ``message`` empty
          so downstream code that renders ``message`` does not show a
          Python repr.
        - Free text (str, or anything else) — goes to ``message`` as the
          node's natural-language output.
        """
        from pydantic import BaseModel as _BaseModel
        from intent_core.models.agent import AgentResponse

        if isinstance(output, _BaseModel):
            return AgentResponse(
                data=output,
                raw_response=raw_response,
                usage=usage,
            )
        return AgentResponse(
            message=str(output) if output is not None else "",
            raw_response=raw_response,
            usage=usage,
        )
