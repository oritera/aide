"""Public trace tools.

This layer resolves Claw workspace/session context. Core JSONL loading and
trace projections live in ``intent_core.tracing``.
"""

from __future__ import annotations

from intent_claw.session.manager import SessionManager
from intent_claw.tools.context import _get_workspace, get_session_id
from intent_core.tracing.analysis import JsonMap, Tracing


def trace_summary(*, session_id: str | None = None) -> JsonMap:
    """Return session-level trace counts, ids, status, and warnings."""
    trace, resolved_session_id, warning = _load_trace(session_id)
    if trace is None:
        return _warning_summary(resolved_session_id, warning)
    return trace.summary()


def trace_evidence(
    *,
    session_id: str | None = None,
    node_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> JsonMap:
    """Return node, tool-call, report, and evaluation evidence."""
    trace, resolved_session_id, warning = _load_trace(session_id)
    if trace is None:
        return _warning_evidence(
            session_id=resolved_session_id,
            warning=warning,
            node_id=node_id,
            limit=limit,
            offset=offset,
        )
    return trace.evidence(node_id=node_id, limit=limit, offset=offset)


def trace_events(
    *,
    session_id: str | None = None,
    node_id: str | None = None,
    turn_id: str | None = None,
    event_types: list[str] | None = None,
    limit: int = 50,
    offset: int = 0,
    include_payload: bool = False,
) -> JsonMap:
    """Return filtered raw trace events."""
    trace, resolved_session_id, warning = _load_trace(session_id)
    if trace is None:
        return _warning_events(
            session_id=resolved_session_id,
            warning=warning,
            node_id=node_id,
            turn_id=turn_id,
            event_types=event_types,
            limit=limit,
            offset=offset,
            include_payload=include_payload,
        )
    return trace.events(
        node_id=node_id,
        turn_id=turn_id,
        event_types=event_types,
        limit=limit,
        offset=offset,
        include_payload=include_payload,
    )


def _load_trace(session_id: str | None) -> tuple[Tracing | None, str, str]:
    resolved_session_id = (session_id or get_session_id() or "").strip()
    if not resolved_session_id:
        return None, "", "No session_id provided and no active session context is available."

    try:
        workspace = _get_workspace()
    except RuntimeError as exc:
        return None, resolved_session_id, str(exc)

    records = SessionManager(workspace).read_event_records(resolved_session_id)
    return Tracing.from_records(resolved_session_id, records), resolved_session_id, ""


def _warning_summary(session_id: str, warning: str) -> JsonMap:
    response = Tracing.from_records(session_id, []).summary()
    response["warnings"] = [warning]
    return response


def _warning_evidence(
    *,
    session_id: str,
    warning: str,
    node_id: str | None,
    limit: int,
    offset: int,
) -> JsonMap:
    response = Tracing.from_records(session_id, []).evidence(
        node_id=node_id,
        limit=limit,
        offset=offset,
    )
    response["warnings"] = [warning]
    return response


def _warning_events(
    *,
    session_id: str,
    warning: str,
    node_id: str | None,
    turn_id: str | None,
    event_types: list[str] | None,
    limit: int,
    offset: int,
    include_payload: bool,
) -> JsonMap:
    response = Tracing.from_records(session_id, []).events(
        node_id=node_id,
        turn_id=turn_id,
        event_types=event_types,
        limit=limit,
        offset=offset,
        include_payload=include_payload,
    )
    response["warnings"] = [warning]
    return response


__all__ = ["trace_summary", "trace_evidence", "trace_events"]
