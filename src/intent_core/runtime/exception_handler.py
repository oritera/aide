"""Encapsulates exception → (event, AgentResponse) conversion.

Extracted from SupervisorState to decouple error handling from runtime
state internals.  The handler delegates side-effects (record_error,
push_result, execution_path) to a *StateCallback* protocol so callers
can supply any compatible object.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel

from intent_core.models.agent import AgentResponse
from intent_core.models.event import RaiseReason

if TYPE_CHECKING:
    from intent_core.models.event import ErrorCategory
    from intent_core.runtime.exceptions import (
        ErrorException,
        PanicException,
        RaiseException,
    )


class StateCallback(Protocol):
    """Minimal interface required by ExceptionHandler."""

    def record_error(self) -> None: ...
    def push_result(self, result: AgentResponse) -> None: ...
    def execution_path(self) -> list[str]: ...


class ExceptionHandler:
    """Converts ErrorException / RaiseException / PanicException into
    ``(event, AgentResponse)`` tuples while delegating state mutations
    to the provided *StateCallback*.
    """

    def __init__(self, state: StateCallback) -> None:
        self._state = state

    # ------------------------------------------------------------------
    # Core builder
    # ------------------------------------------------------------------

    def _build_error_response(
        self, event: BaseModel, message: str
    ) -> tuple[BaseModel, AgentResponse]:
        self._state.record_error()
        response = AgentResponse(
            data={},
            error=message,
            execution_path=self._state.execution_path(),
        )
        self._state.push_result(response)
        return event, response

    def _build_suspended_response(
        self, event: BaseModel, message: str,
    ) -> tuple[BaseModel, AgentResponse]:
        response = AgentResponse(
            status="suspended",
            message=message,
            execution_path=self._state.execution_path(),
        )
        self._state.push_result(response)
        return event, response

    # ------------------------------------------------------------------
    # Typed entry points
    # ------------------------------------------------------------------

    def error(self, error_exc: ErrorException) -> tuple[BaseModel, AgentResponse]:
        return self._build_error_response(error_exc.event(), error_exc.message)

    def raise_(self, raise_exc: RaiseException) -> tuple[BaseModel, AgentResponse]:
        if raise_exc.reason == RaiseReason.SUSPENDED:
            return self._build_suspended_response(
                raise_exc.event(),
                raise_exc.execution_summary,
            )
        return self._build_error_response(raise_exc.event(), raise_exc.execution_summary)

    def panic(self, panic_exc: PanicException) -> tuple[BaseModel, AgentResponse]:
        return self._build_error_response(panic_exc.event(), panic_exc.message)

    # ------------------------------------------------------------------
    # Catch-all dispatcher
    # ------------------------------------------------------------------

    def handle_exception(
        self,
        exc: Exception,
        *,
        category: ErrorCategory,
        node_id: str,
        node_name: str,
    ) -> tuple[BaseModel, AgentResponse]:
        from intent_core.runtime.exceptions import (
            ErrorException,
            PanicException,
            RaiseException,
        )

        if isinstance(exc, ErrorException):
            return self.error(exc)
        if isinstance(exc, RaiseException):
            return self.raise_(exc)
        if isinstance(exc, PanicException):
            return self.panic(exc)

        error_exc = ErrorException.from_exception(
            exc=exc,
            category=category,
            node_id=node_id,
            node_name=node_name,
        )
        return self.error(error_exc)

    # ------------------------------------------------------------------
    # Factory helper
    # ------------------------------------------------------------------

    @staticmethod
    def error_exc(
        *,
        category: ErrorCategory,
        message: str,
        node_id: str,
        node_name: str,
        exception_type: str | None = None,
        stack_trace: str | None = None,
    ) -> ErrorException:
        from intent_core.runtime.exceptions import ErrorException

        return ErrorException.create(
            category=category,
            message=message,
            node_id=node_id,
            node_name=node_name,
            exception_type=exception_type,
            stack_trace=stack_trace,
        )
