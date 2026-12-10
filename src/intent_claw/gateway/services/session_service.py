"""Typed session history loading and message reconstruction."""

from __future__ import annotations

from intent_claw.gateway.services.workspace_helpers import (
    extract_visible_user_message,
    humanize_markdown_value,
    session_manager,
)
from intent_claw.models.history import (
    ConversationTurnStartPayload,
    ExecutionEventView,
    ExecutionGraphPayload,
    HistoryMessage,
    MtpToolCallPayload,
    MtpToolCallView,
    SessionEventView,
    SessionHistoryView,
)
from intent_claw.models.session import Session as SessionModel
from intent_claw.workspace.manager import WorkspaceManager
from intent_core.models.event import ModelRequestEvent, ModelResponseEvent
from intent_core.tracing.history import request_prompt_text, response_text
from intent_core.tracing.models import EventRecord
from intent_core.tracing.reconstitute import reconstitute_event



def _ensure_visible_turn(
    visible_turns: dict[str, dict[str, object]],
    turn_order: list[str],
    turn_id: str,
    *,
    user_text: str = "",
) -> dict[str, object]:
    turn = visible_turns.get(turn_id)
    if turn is None:
        turn = {
            "user": user_text,
            "assistant_parts": [],
            "assistant_final": "",
        }
        visible_turns[turn_id] = turn
        turn_order.append(turn_id)
        return turn

    if user_text and not str(turn.get("user") or ""):
        turn["user"] = user_text
    return turn


def _visible_messages_from_turns(
    visible_turns: dict[str, dict[str, object]],
    turn_order: list[str],
) -> list[HistoryMessage]:
    messages: list[HistoryMessage] = []
    for turn_id in turn_order:
        turn = visible_turns.get(turn_id)
        if turn is None:
            continue
        user_text = str(turn.get("user") or "").strip()
        assistant_text = str(turn.get("assistant_final") or "").strip()
        if not assistant_text:
            assistant_text = "".join(
                part
                for part in turn.get("assistant_parts", [])
                if isinstance(part, str)
            ).strip()
        if (
            user_text
            and not assistant_text
            and len(messages) >= 2
            and messages[-2].role == "user"
            and messages[-1].role == "assistant"
            and messages[-2].content == user_text
        ):
            continue
        if user_text:
            messages.append(HistoryMessage(role="user", content=user_text))
        if assistant_text:
            messages.append(HistoryMessage(role="assistant", content=assistant_text))
    return messages


def _agent_event_view(
    record: EventRecord,
    *,
    visible_session_id: str,
) -> SessionEventView:
    return SessionEventView(
        event_type=record.event_type,
        session_id=visible_session_id,
        timestamp=record.timestamp or "",
        data=humanize_markdown_value(dict(record.data)),
    )


def load_session_history(
    name: str,
    sid: str,
    mgr: WorkspaceManager,
    session: SessionModel,
    *,
    display_session_id: str = "",
) -> SessionHistoryView:
    sm = session_manager(name, mgr)
    records = sm.read_event_records(sid)
    visible_session_id = display_session_id or sid

    mtp_tool_calls_by_id: dict[str, MtpToolCallView] = {}
    execution_events: list[ExecutionEventView] = []
    events: list[SessionEventView] = []
    seen_execution: set[str] = set()
    seen_events: set[tuple[str, str, str]] = set()
    visible_turns: dict[str, dict[str, object]] = {}
    turn_order: list[str] = []

    for record in records:
        event_key = (
            record.event_type,
            record.timestamp or "",
            repr(record.data),
        )
        if event_key not in seen_events:
            seen_events.add(event_key)
            events.append(_agent_event_view(record, visible_session_id=visible_session_id))

        if record.event_type == "CheckpointSubmittedEvent":
            from intent_claw.models.checkpoint import CheckpointSubmittedEvent
            from intent_claw.models.checkpoint import Checkpoint

            try:
                checkpoint = CheckpointSubmittedEvent.model_validate(record.data).checkpoint
            except Exception:
                # Historical records stored the Checkpoint fields directly,
                # before CheckpointSubmittedEvent gained a nested envelope.
                checkpoint = Checkpoint.model_validate(record.data)
            entity_id = checkpoint.entity_id
            if entity_id and not any(cp.entity_id == entity_id for cp in session.checkpoints):
                session.checkpoints.append(checkpoint)
        elif record.event_type == "CheckpointFeedbackEvent":
            from intent_claw.models.checkpoint import CheckpointFeedbackEvent

            try:
                feedback_event = CheckpointFeedbackEvent.model_validate(record.data)
                entity_id = feedback_event.entity_id
                feedback = feedback_event.feedback
            except Exception:
                # Legacy feedback records predate the required reviewer field.
                entity_id = str(record.data.get("entity_id") or "")
                feedback = str(record.data.get("feedback") or "")
            if entity_id and feedback:
                for cp in session.checkpoints:
                    if cp.entity_id == entity_id:
                        cp.human_feedback = feedback
                        break

        if record.event_type == "ExecutionGraphEvent":
            payload = ExecutionGraphPayload.model_validate(record.data)
            item = ExecutionEventView(
                timestamp=payload.timestamp or (record.timestamp or ""),
                execution_id=payload.execution_id,
                session_id=payload.session_id,
                event_name=payload.event_name,
                kind=payload.kind,
                phase=payload.phase,
                entity_id=payload.entity_id,
                parent_id=payload.parent_id,
                node_id=payload.node_id,
                label=payload.label,
                status=payload.status,
                data=humanize_markdown_value(payload.data),
            )
            execution_key = repr(item.model_dump(mode="json"))
            if execution_key not in seen_execution:
                seen_execution.add(execution_key)
                execution_events.append(item)
            continue

        if record.event_type in {"MtpToolCallStartEvent", "MtpToolCallCompleteEvent"}:
            try:
                payload = MtpToolCallPayload.model_validate(record.data)
            except Exception:
                payload = MtpToolCallPayload(call_id="")
            if payload.call_id:
                current = mtp_tool_calls_by_id.get(payload.call_id)
                if current is None:
                    current = MtpToolCallView(
                        call_id=payload.call_id,
                        parent_call_id=payload.parent_call_id,
                        call_depth=payload.call_depth,
                        namespace=payload.namespace,
                        toolset=payload.toolset,
                        tool_name=payload.tool_name,
                        qualified_name=payload.qualified_name,
                        infra_type=payload.infra_type,
                        cwd=payload.cwd,
                        args=list(payload.args),
                        kwargs=dict(payload.kwargs),
                    )
                if record.event_type == "MtpToolCallStartEvent":
                    current.started_at = record.timestamp or ""
                    current.status = "running"
                else:
                    current.result = payload.result
                    current.error = payload.error
                    current.duration_ms = payload.duration_ms
                    current.finished_at = record.timestamp or ""
                    current.status = "error" if payload.error else "done"
                mtp_tool_calls_by_id[payload.call_id] = current
            continue

        if record.event_type == "ConversationTurnStartEvent":
            try:
                payload = ConversationTurnStartPayload.model_validate(record.data)
            except Exception:
                continue
            _ensure_visible_turn(
                visible_turns,
                turn_order,
                payload.turn_id,
                user_text=extract_visible_user_message(payload.user_prompt),
            )
            continue

        if record.event_type in {"ModelRequestEvent", "ModelResponseEvent"}:
            event = reconstitute_event(record.event_type, record.data)
            if not isinstance(event, (ModelRequestEvent, ModelResponseEvent)):
                continue
            turn = _ensure_visible_turn(visible_turns, turn_order, event.turn_id)
            user_text = request_prompt_text(event) if isinstance(event, ModelRequestEvent) else ""
            assistant_text = response_text(event) if isinstance(event, ModelResponseEvent) else ""
            if user_text:
                turn["user"] = extract_visible_user_message(user_text)
            if assistant_text:
                turn["assistant_final"] = assistant_text
            continue

    visible_messages = _visible_messages_from_turns(visible_turns, turn_order)
    if visible_messages:
        session.messages = [message.model_dump(mode="json") for message in visible_messages]
    elif not session.messages:
        session.messages = []

    mtp_tool_calls = sorted(
        mtp_tool_calls_by_id.values(),
        key=lambda item: (item.started_at or item.finished_at, item.call_id),
    )
    execution_events.sort(
        key=lambda item: (item.timestamp, item.execution_id, item.entity_id, item.event_name),
    )
    events.sort(key=lambda item: (item.timestamp, item.event_type))

    return SessionHistoryView(
        session=session,
        mtp_tool_calls=mtp_tool_calls,
        execution_events=execution_events,
        events=events,
    )
