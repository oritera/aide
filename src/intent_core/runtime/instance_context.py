"""Request context carried by the active MTP runtime instance.

Pydantic-AI may execute ``python_exec`` tool calls through tasks/threads that
do not preserve every application ContextVar. The MTP ``Instance`` is still
the stable runtime object for the node, so request-scoped mechanism state is
also bound there for tool implementations that need it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ConfigDict, SkipValidation

from intent_core.models.types import RuntimeMap

if TYPE_CHECKING:
    from intent_core.runtime.context import IntentContext


class RuntimeInstanceContext(BaseModel):
    """Mechanism context bound to an active MTP runtime instance."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    request_metadata: SkipValidation[RuntimeMap]
    apg_context: SkipValidation[object | None] = None
    execution_id: str = ""
    node_id: str = ""
    node_name: str = ""


def bind_instance_context(
    instance: object,
    *,
    request_metadata: RuntimeMap,
    apg_context: "IntentContext | None",
    execution_id: str,
    node_id: str,
    node_name: str,
) -> None:
    """Bind request/node mechanism context to an MTP runtime instance."""
    instance._intent_runtime_context = RuntimeInstanceContext(  # type: ignore[union-attr]
        request_metadata=request_metadata,
        apg_context=apg_context,
        execution_id=execution_id,
        node_id=node_id,
        node_name=node_name,
    )


def current_instance() -> object | None:
    """Return the current MTP instance when called from python_exec/tool code."""
    from mtp.runtime import get_instance

    return get_instance()


def context_from_current_instance() -> RuntimeInstanceContext | None:
    instance = current_instance()
    if instance is None:
        return None
    context = instance._intent_runtime_context  # type: ignore[union-attr]
    return context if isinstance(context, RuntimeInstanceContext) else None


def request_metadata_from_current_instance() -> RuntimeMap | None:
    context = context_from_current_instance()
    return context.request_metadata if context is not None else None


def apg_context_from_current_instance() -> "IntentContext | None":
    context = context_from_current_instance()
    return cast("IntentContext | None", context.apg_context) if context is not None else None


def execution_id_from_current_instance() -> str:
    context = context_from_current_instance()
    return context.execution_id if context is not None else ""


def node_id_from_current_instance() -> str:
    context = context_from_current_instance()
    return context.node_id if context is not None else ""


def node_name_from_current_instance() -> str:
    context = context_from_current_instance()
    return context.node_name if context is not None else ""
