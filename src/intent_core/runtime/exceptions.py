"""
APG异常处理机制

异常负责抛出，事件负责传递。
"""

from __future__ import annotations

from typing import Generic, TypeVar

from intent_core.models.event import (
    ErrorEvent,
    RaiseEvent,
    PanicEvent,
    ErrorCategory,
    RaiseReason,
    PanicReason,
)

__all__ = [
    "ErrorException",
    "RaiseException",
    "PanicException",
    "ErrorCategory",
    "RaiseReason",
    "PanicReason",
]

EventT = TypeVar("EventT", ErrorEvent, RaiseEvent, PanicEvent)


class EventException(Exception, Generic[EventT]):
    """Base exception that wraps an event model."""

    def __init__(self, event: EventT, message: str) -> None:
        super().__init__(message)
        self._event = event

    def event(self) -> EventT:
        return self._event


class ErrorException(EventException[ErrorEvent]):
    """系统异常"""

    def __init__(self, event: ErrorEvent) -> None:
        super().__init__(event, event.message)

    @property
    def message(self) -> str:
        return self._event.message

    @property
    def node_id(self) -> str:
        return self._event.node_id

    @property
    def node_name(self) -> str:
        return self._event.node_name

    @property
    def category(self) -> ErrorCategory:
        return self._event.category

    @property
    def exception_type(self) -> str | None:
        return self._event.exception_type

    @property
    def stack_trace(self) -> str | None:
        return self._event.stack_trace

    @classmethod
    def create(
        cls,
        *,
        category: ErrorCategory,
        message: str,
        node_id: str,
        node_name: str,
        exception_type: str | None = None,
        stack_trace: str | None = None,
    ) -> "ErrorException":
        return cls(ErrorEvent(
            node_id=node_id,
            node_name=node_name,
            message=message,
            category=category,
            exception_type=exception_type,
            stack_trace=stack_trace,
        ))

    @classmethod
    def from_exception(
        cls,
        exc: Exception,
        category: ErrorCategory,
        node_id: str | None = None,
        node_name: str | None = None
    ) -> "ErrorException":
        import traceback
        message = str(exc).strip() or type(exc).__name__
        return cls(ErrorEvent(
            node_id=node_id or "unknown",
            node_name=node_name or "Unknown",
            message=message,
            category=category,
            exception_type=type(exc).__name__,
            stack_trace=traceback.format_exc(),
        ))


class RaiseException(EventException[RaiseEvent]):
    """可控异常"""

    def __init__(self, event: RaiseEvent) -> None:
        super().__init__(event, event.execution_summary)

    @property
    def node_id(self) -> str:
        return self._event.node_id

    @property
    def node_name(self) -> str:
        return self._event.node_name

    @property
    def reason(self) -> RaiseReason:
        return self._event.reason

    @property
    def execution_summary(self) -> str:
        return self._event.execution_summary

    @classmethod
    def create(
        cls,
        *,
        reason: RaiseReason,
        execution_summary: str,
        node_id: str,
        node_name: str,
    ) -> "RaiseException":
        return cls(RaiseEvent(
            node_id=node_id,
            node_name=node_name,
            reason=reason,
            execution_summary=execution_summary,
        ))


class PanicException(EventException[PanicEvent]):
    """不可恢复异常"""

    def __init__(self, event: PanicEvent) -> None:
        super().__init__(event, event.message)

    @property
    def reason(self) -> PanicReason:
        return self._event.reason

    @property
    def message(self) -> str:
        return self._event.message

    @property
    def node_id(self) -> str:
        return self._event.node_id

    @property
    def node_name(self) -> str:
        return self._event.node_name

    @property
    def stack_trace(self) -> str | None:
        return self._event.stack_trace

    @classmethod
    def create(
        cls,
        *,
        reason: PanicReason,
        message: str,
        node_id: str,
        node_name: str,
        stack_trace: str | None = None,
    ) -> "PanicException":
        return cls(PanicEvent(
            node_id=node_id,
            node_name=node_name,
            reason=reason,
            message=message,
            stack_trace=stack_trace,
        ))

