"""Tool execution context — single ContextVar with typed accessors.

ToolContext is the protocol layer between the core system and tool
implementations (which live in resources/tools/). Tools import getter
functions from this module to access workspace state, services, and
credentials at runtime.
"""

from __future__ import annotations

from dataclasses import dataclass
from contextvars import ContextVar, Token
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from intent_claw.context import ContextAwareEventBus
from intent_claw.models.checkpoint import Checkpoint
from intent_claw.models.runtime import RequestContext
from intent_claw.models.types import JsonObject
from intent_core.models.constants import CURRENT_NODE_TYPE_KEY, CURRENT_STEP_KEY, EVALUATE_MODE_KEY
from intent_core.models.node import NodeType
from intent_core.runtime.instance_context import request_metadata_from_current_instance
from intent_core.models.types import ToolPolicy

if TYPE_CHECKING:
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.ioa.client import IOAClient
    from intent_claw.scheduler import SessionScheduler
    from intent_claw.tools.checkpoint import CheckpointIOARepository
    from intent_claw.workspace.manager import WorkspaceManager
    from intent_core.runtime.event import EventBus
else:
    CronScheduler = object
    SessionScheduler = object
    WorkspaceManager = object
    EventBus = object


# ── Single ContextVar for tool-level state ───────────────────────────

class ToolContext(BaseModel):
    """Immutable per-workspace tool context — supports nesting via derive().

    Injected by WorkspaceToolManager.activate(). Tools access fields via
    getter functions (e.g. _get_workspace()). Extensible for future needs
    such as credential injection from gateway config.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True, extra="forbid")

    # Workspace paths
    workspace: Path | None = None
    project_root: Path | None = None
    workspace_name: str = ""

    # Services (injected at activation time)
    workspace_manager: SkipValidation[WorkspaceManager | None] = None
    cron_scheduler: SkipValidation[CronScheduler | None] = None
    event_bus: SkipValidation[EventBus | ContextAwareEventBus | None] = None
    task_scheduler: SkipValidation[SessionScheduler | None] = None
    # Dynamic key-value injection (populated from gateway/workspace config).
    # Tools access via get_var(). Similar to env vars but tool-scoped.
    vars: dict[str, object] = Field(default_factory=dict)

    # Request/session facts visible to tools.
    request: RequestContext = Field(default_factory=RequestContext)

    # Tool policy is intentionally separate from request.metadata so request
    # annotations cannot become control flow.
    tool_policy: ToolPolicy = Field(default_factory=ToolPolicy)

    @property
    def channel(self) -> str:
        return self.request.channel

    @property
    def session_id(self) -> str:
        return self.request.session_id

    @property
    def metadata(self) -> JsonObject:
        return self.request.metadata

    @property
    def executor(self):
        return self.request.executor

    @property
    def publish_outbound(self) -> bool:
        return self.request.publish_outbound

    @property
    def allow_delegation(self) -> bool:
        return self.request.allow_delegation

    @property
    def binding(self):
        return self.request.binding

    def derive(self, **overrides: object) -> ToolContext:
        """Create child context — inherits all fields, selectively overrides."""
        return self.model_copy(update=overrides)

    def apply(self) -> Token:
        """Activate this context, return token for reset."""
        return _current_ws_context.set(self)

    @staticmethod
    def restore(token: Token) -> None:
        """Reset context to state before apply()."""
        _current_ws_context.reset(token)


# Public alias retained for external imports.
WorkspaceContext = ToolContext

_current_ws_context: ContextVar[ToolContext | None] = ContextVar(
    "claw_ws_context", default=None,
)


# ── Turn-scoped callback for report persistence ──────────────────────
# Set by AgentLoop before each turn, consumed by report/hitl tools.

_on_report: ContextVar[Callable[[Checkpoint], None] | None] = ContextVar(
    "claw_on_report",
    default=None,
)

_current_checkpoint_repo: ContextVar[CheckpointIOARepository | None] = ContextVar(
    "claw_checkpoint_repo",
    default=None,
)

_current_ioa_client: ContextVar[IOAClient | None] = ContextVar(
    "claw_ioa_client",
    default=None,
)

@dataclass(frozen=True, slots=True)
class RuntimeToolServices:
    """Mechanism services carried by the active MTP runtime instance."""

    ioa_client: IOAClient | None = None
    checkpoint_repo: CheckpointIOARepository | None = None


def bind_instance_tool_services(
    instance: object,
    services: RuntimeToolServices,
) -> RuntimeToolServices | None:
    """Bind mechanism services to an MTP runtime instance."""
    previous = instance._aide_tool_services  # type: ignore[union-attr]
    instance._aide_tool_services = services  # type: ignore[union-attr]
    return previous if isinstance(previous, RuntimeToolServices) else None


def restore_instance_tool_services(
    instance: object,
    previous: RuntimeToolServices | None,
) -> None:
    instance._aide_tool_services = previous  # type: ignore[union-attr]


def _services_from_current_instance() -> RuntimeToolServices | None:
    from intent_core.runtime.instance_context import current_instance

    instance = current_instance()
    if instance is None:
        return None
    services = instance._aide_tool_services  # type: ignore[union-attr]
    return services if isinstance(services, RuntimeToolServices) else None


def require_mtp_mechanism_context(capability: str) -> None:
    """Require an active MTP tool call before exposing mechanism services."""
    from mtp.runtime import ToolCallBlockedError, current_tool_call_spec

    if current_tool_call_spec() is None:
        raise ToolCallBlockedError(
            f"{capability} is a mechanism capability and must be used through an active MTP tool"
        )


def get_checkpoint_repo() -> CheckpointIOARepository | None:
    """Return the active CheckpointIOARepository or None."""
    require_mtp_mechanism_context("Checkpoint repository")
    repo = _current_checkpoint_repo.get(None)
    if repo is not None:
        return repo
    services = _services_from_current_instance()
    return services.checkpoint_repo if services is not None else None


def get_ioa_client() -> IOAClient | None:
    """Return the active IOAClient or None."""
    require_mtp_mechanism_context("IOA client")
    client = _current_ioa_client.get(None)
    if client is not None:
        return client
    services = _services_from_current_instance()
    return services.ioa_client if services is not None else None


def _get_ws_context() -> ToolContext | None:
    """Return the active tool context or None."""
    return _current_ws_context.get()


# ── ContextVar field proxies ─────────────────────────────────────────
# These names proxy individual fields from the single ToolContext.
# Existing tool code imports them directly, so they remain stable.

class _ProxyVar:
    """Read-only proxy that delegates .get() to a ToolContext field."""

    def __init__(self, field: str) -> None:
        self._field = field

    def get(self, default=None):
        ctx = _current_ws_context.get()
        if ctx is None:
            return default
        return getattr(ctx, self._field, default)

    def set(self, value):
        ctx = _current_ws_context.get()
        next_ctx = (ctx or ToolContext()).derive(**{self._field: value})
        return _current_ws_context.set(next_ctx)

    def reset(self, token) -> None:
        _current_ws_context.reset(token)


_current_workspace = _ProxyVar("workspace")
_current_workspace_name = _ProxyVar("workspace_name")
_current_project_root = _ProxyVar("project_root")
_current_workspace_manager = _ProxyVar("workspace_manager")
_current_cron_scheduler = _ProxyVar("cron_scheduler")
_current_event_bus = _ProxyVar("event_bus")
_current_task_scheduler = _ProxyVar("task_scheduler")


# ── Request-level getters (read from RequestContext) ─────────────────

def get_channel() -> str | None:
    ctx = _current_ws_context.get()
    if ctx and ctx.request.channel:
        return ctx.request.channel
    from intent_claw.context import current_request_context

    req = current_request_context()
    if req is not None and req.channel:
        return req.channel
    metadata = request_metadata_from_current_instance()
    if metadata is None:
        return None
    channel = str(metadata.get("channel") or "")
    return channel or None


def get_session_id() -> str | None:
    ctx = _current_ws_context.get()
    if ctx and ctx.request.session_id:
        return ctx.request.session_id
    from intent_claw.context import current_request_context

    req = current_request_context()
    if req is not None and req.session_id:
        return req.session_id
    metadata = request_metadata_from_current_instance()
    if metadata is None:
        return None
    session_id = str(metadata.get("session_id") or "")
    return session_id or None


def get_metadata() -> JsonObject:
    instance_metadata = request_metadata_from_current_instance()
    if instance_metadata:
        return instance_metadata

    ctx = _current_ws_context.get()
    if ctx and ctx.request.metadata:
        return ctx.request.metadata

    from intent_claw.context import current_request_context

    req = current_request_context()
    request_metadata = req.metadata if req is not None and req.metadata else None
    return request_metadata or {}


def get_ioa_reply_to_message_id() -> str:
    ctx = _current_ws_context.get()
    if ctx is not None:
        return ctx.request.ioa.reply_to_message_id

    from intent_claw.context import current_request_context

    req = current_request_context()
    return req.ioa.reply_to_message_id if req is not None else ""


def set_ioa_reply_to_message_id(message_id: str) -> None:
    message_id = message_id.strip()
    if not message_id:
        return

    ctx = _current_ws_context.get()
    if ctx is not None:
        ctx.request.ioa.reply_to_message_id = message_id
        return

    from intent_claw.context import current_request_context

    req = current_request_context()
    if req is not None:
        req.ioa.reply_to_message_id = message_id


def get_workspace_name(default: str = "") -> str:
    ctx = _current_ws_context.get()
    if ctx and ctx.workspace_name:
        return ctx.workspace_name
    if ctx and ctx.request.workspace_name:
        return ctx.request.workspace_name
    from intent_claw.context import current_request_context

    req = current_request_context()
    if req is not None and req.workspace_name:
        return req.workspace_name
    metadata = get_metadata()
    value = str(metadata.get("workspace_name") or "").strip()
    return value or default


def get_task_id(default: str = "") -> str:
    ctx = _current_ws_context.get()
    if ctx and ctx.request.task_id:
        return ctx.request.task_id
    from intent_claw.context import current_request_context

    req = current_request_context()
    if req is not None and req.task_id:
        return req.task_id
    metadata = get_metadata()
    value = str(metadata.get("task_id") or "").strip()
    return value or default


def get_current_step() -> int:
    m = get_metadata()
    v = m.get(CURRENT_STEP_KEY, 0)
    return int(v) if v else 0


def get_current_node_type() -> NodeType | None:
    m = get_metadata()
    value = m.get(CURRENT_NODE_TYPE_KEY)
    return NodeType(value) if value else None


def get_evaluate_mode() -> str:
    m = get_metadata()
    v = m.get(EVALUATE_MODE_KEY, "hitl")
    return str(v) if v else "hitl"


def get_executor():
    ctx = _current_ws_context.get()
    if ctx is not None:
        executor = ctx.request.executor
    else:
        from intent_claw.context import current_request_context

        req = current_request_context()
        if req is None:
            return None
        executor = req.executor
    return None if executor.is_inherit() else executor


def get_allow_delegation() -> bool:
    ctx = _current_ws_context.get()
    if ctx is not None:
        return bool(ctx.request.allow_delegation)
    from intent_claw.context import current_request_context

    req = current_request_context()
    return bool(req.allow_delegation) if req is not None else True


def get_binding():
    ctx = _current_ws_context.get()
    if ctx is not None:
        return ctx.request.binding
    from intent_claw.context import current_request_context

    req = current_request_context()
    return req.binding if req is not None else None


# ── Workspace-level getters ──────────────────────────────────────────

def _get_workspace() -> Path:
    ws = _current_workspace.get()
    if ws is None:
        raise RuntimeError("No workspace set — workspace tools unavailable outside agent loop")
    return ws


def _get_project_root() -> Path:
    root = _current_project_root.get()
    if root is not None:
        return root
    return _get_workspace()


def _get_request_metadata() -> JsonObject:
    return get_metadata()


def get_var(key: str, default: object = None) -> object:
    """Get a dynamic tool variable injected via gateway/workspace config."""
    ctx = _current_ws_context.get()
    if ctx is None:
        return default
    return ctx.vars.get(key, default)


def require_mtp_tool_invocation(namespace: str, toolset: str, tool_name: str) -> None:
    """Require the current call to originate from the named MTP tool.

    Protocol mechanism functions may be importable Python functions, but
    side-effecting protocol access must flow through the typed MTP tool
    registry so node policy, tracing, and scoped registries apply.
    """
    from mtp.runtime import ToolCallBlockedError, current_tool_call_spec

    spec = current_tool_call_spec()
    if (
        spec is None
        or spec.namespace != namespace
        or spec.toolset != toolset
        or spec.tool_name != tool_name
    ):
        qualified = ".".join(part for part in (namespace, toolset, tool_name) if part)
        raise ToolCallBlockedError(
            f"Tool '{qualified}' must be called through the active MTP tool registry"
        )


def _get_fs_root() -> Path:
    root = _current_project_root.get()
    if root is not None:
        return root
    return _get_workspace()


def _safe_resolve(workspace: Path, rel_path: str) -> Path:
    resolved = (workspace / rel_path).resolve()
    if not resolved.is_relative_to(workspace.resolve()):
        raise PermissionError(f"Path escapes workspace boundary: {rel_path}")
    return resolved


# ── Cross-tool utility (used by report.py and hitl.py) ───────────────

# Legacy report submission callbacks have been removed. All report
# persistence now flows through ``submit_checkpoint(kind="report", ...)`` →
# ``hitl.requested`` ExecutionGraphEvent. The turn-scoped ``_on_report``
# callback is invoked from ``_checkpoint_impl`` instead.
