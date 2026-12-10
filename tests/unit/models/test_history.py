"""Non-happy path tests for session history view models."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError

from intent_claw.models.history import (
    ConversationTurnCompletePayload,
    ConversationTurnStartPayload,
    ExecutionEventView,
    ExecutionGraphPayload,
    HistoryMessage,
    MtpToolCallPayload,
    MtpToolCallView,
    PartTextPayload,
    SessionEventView,
    SessionHistoryView,
    SessionTurnMessage,
)


def _error_types(exc: ValidationError) -> dict[tuple[str | int, ...], str]:
    return {error["loc"]: error["type"] for error in exc.errors()}


@pytest.mark.parametrize(
    ("model_cls", "payload", "expected_errors"),
    [
        (HistoryMessage, {"role": None}, {("role",): "string_type"}),
        (HistoryMessage, {"content": 123}, {("content",): "string_type"}),
        (
            SessionTurnMessage,
            {"message_kind": None},
            {("message_kind",): "string_type"},
        ),
        (
            ExecutionGraphPayload,
            {"timestamp": None},
            {("timestamp",): "string_type"},
        ),
        (ExecutionEventView, {"status": None}, {("status",): "string_type"}),
        (SessionEventView, {"event_type": None}, {("event_type",): "string_type"}),
        (
            MtpToolCallPayload,
            {"tool_name": None},
            {("tool_name",): "string_type"},
        ),
        (MtpToolCallView, {"started_at": None}, {("started_at",): "string_type"}),
        (
            ConversationTurnStartPayload,
            {"user_prompt": None},
            {("user_prompt",): "string_type"},
        ),
        (
            ConversationTurnCompletePayload,
            {"turn_id": None},
            {("turn_id",): "string_type"},
        ),
        (PartTextPayload, {"content": None}, {("content",): "string_type"}),
    ],
)
def test_history_models_reject_null_or_non_string_text_fields(
    model_cls: type[BaseModel],
    payload: dict[str, object],
    expected_errors: dict[tuple[str | int, ...], str],
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        model_cls.model_validate(payload)

    assert _error_types(exc_info.value) == expected_errors


@pytest.mark.parametrize(
    ("model_cls", "payload", "expected_errors"),
    [
        (SessionTurnMessage, {"parts": None}, {("parts",): "list_type"}),
        (SessionTurnMessage, {"parts": "text"}, {("parts",): "list_type"}),
        (ExecutionGraphPayload, {"data": None}, {("data",): "dict_type"}),
        (ExecutionGraphPayload, {"data": []}, {("data",): "dict_type"}),
        (ExecutionEventView, {"data": None}, {("data",): "dict_type"}),
        (SessionEventView, {"data": []}, {("data",): "dict_type"}),
        (MtpToolCallPayload, {"args": None}, {("args",): "list_type"}),
        (MtpToolCallPayload, {"args": {}}, {("args",): "list_type"}),
        (MtpToolCallPayload, {"kwargs": None}, {("kwargs",): "dict_type"}),
        (MtpToolCallPayload, {"kwargs": []}, {("kwargs",): "dict_type"}),
        (MtpToolCallView, {"args": "bad"}, {("args",): "list_type"}),
        (MtpToolCallView, {"kwargs": None}, {("kwargs",): "dict_type"}),
    ],
)
def test_history_models_reject_invalid_collection_shapes(
    model_cls: type[BaseModel],
    payload: dict[str, object],
    expected_errors: dict[tuple[str | int, ...], str],
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        model_cls.model_validate(payload)

    assert _error_types(exc_info.value) == expected_errors


@pytest.mark.parametrize(
    ("model_cls", "payload", "expected_errors"),
    [
        (MtpToolCallPayload, {"call_depth": None}, {("call_depth",): "int_type"}),
        (
            MtpToolCallPayload,
            {"call_depth": "deep"},
            {("call_depth",): "int_parsing"},
        ),
        (
            MtpToolCallPayload,
            {"duration_ms": None},
            {("duration_ms",): "float_type"},
        ),
        (
            MtpToolCallPayload,
            {"duration_ms": "slow"},
            {("duration_ms",): "float_parsing"},
        ),
        (MtpToolCallView, {"call_depth": None}, {("call_depth",): "int_type"}),
        (
            MtpToolCallView,
            {"duration_ms": "slow"},
            {("duration_ms",): "float_parsing"},
        ),
    ],
)
def test_tool_call_history_models_reject_invalid_numeric_fields(
    model_cls: type[BaseModel],
    payload: dict[str, object],
    expected_errors: dict[tuple[str | int, ...], str],
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        model_cls.model_validate(payload)

    assert _error_types(exc_info.value) == expected_errors


@pytest.mark.parametrize(
    ("payload", "expected_errors"),
    [
        ({"mtp_tool_calls": None}, {("mtp_tool_calls",): "list_type"}),
        ({"mtp_tool_calls": [None]}, {("mtp_tool_calls", 0): "model_type"}),
        (
            {"mtp_tool_calls": [{"call_depth": "deep"}]},
            {("mtp_tool_calls", 0, "call_depth"): "int_parsing"},
        ),
        (
            {"execution_events": [{"data": []}]},
            {("execution_events", 0, "data"): "dict_type"},
        ),
        (
            {"events": [{"event_type": None}]},
            {("events", 0, "event_type"): "string_type"},
        ),
    ],
)
def test_session_history_view_rejects_malformed_nested_records(
    payload: dict[str, object],
    expected_errors: dict[tuple[str | int, ...], str],
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        SessionHistoryView.model_validate(payload)

    assert _error_types(exc_info.value) == expected_errors


def test_history_mutable_defaults_are_not_shared_between_instances() -> None:
    first_turn = SessionTurnMessage()
    second_turn = SessionTurnMessage()
    first_turn.parts.append({"type": "text"})

    first_graph = ExecutionGraphPayload()
    second_graph = ExecutionGraphPayload()
    first_graph.data["mutated"] = True

    first_tool_call = MtpToolCallPayload()
    second_tool_call = MtpToolCallPayload()
    first_tool_call.args.append("arg")
    first_tool_call.kwargs["name"] = "value"

    first_history = SessionHistoryView()
    second_history = SessionHistoryView()
    first_history.mtp_tool_calls.append(MtpToolCallView(call_id="call-1"))
    first_history.execution_events.append(ExecutionEventView(entity_id="node-1"))
    first_history.events.append(SessionEventView(event_type="turn.started"))

    assert second_turn.parts == []
    assert second_graph.data == {}
    assert second_tool_call.args == []
    assert second_tool_call.kwargs == {}
    assert second_history.mtp_tool_calls == []
    assert second_history.execution_events == []
    assert second_history.events == []
