from __future__ import annotations

from intent_core.models.agent import AgentResponse
from intent_core.models.graph import SubGraph
from intent_core.models.node import Node, NodeType
from intent_core.runtime.context import IntentContext
from intent_core.runtime.exceptions import ErrorCategory, ErrorException
from intent_core.runtime.state import SupervisorState


class _BlankMessageError(Exception):
    def __str__(self) -> str:
        return ""


def _make_state() -> SupervisorState:
    start = Node(id="start", type=NodeType.INTENTION, name="Start", prompt="start")
    graph = SubGraph(name="g", description="desc", nodes=[start])
    return SupervisorState(
        apg_context=IntentContext(user_intent="test"),
        apg_graph=graph,
        current_apg_node=start,
        total_steps=1,
    )


def test_error_exception_from_exception_uses_type_name_when_message_blank() -> None:
    error = ErrorException.from_exception(
        _BlankMessageError(),
        category=ErrorCategory.AI_INVOCATION,
        node_id="n1",
        node_name="Node",
    )

    assert error.message == "_BlankMessageError"
    assert error.exception_type == "_BlankMessageError"


def test_supervisor_state_complete_and_result_fail_when_has_error_even_if_result_error_is_empty() -> None:
    state = _make_state()
    state.record_error()
    result = AgentResponse(message="", data={}, error="")

    complete = state.complete(result, state.execution_error_message(result))
    result_event = state.result(result, session_id="task:test", context_file="ctx.jsonl")

    assert complete.success is False
    assert complete.error_message == "Execution failed"
    assert result_event.success is False

