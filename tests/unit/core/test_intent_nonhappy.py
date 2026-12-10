from __future__ import annotations

import pytest

from intent_core import NodeType
from intent_lang import Intent, State


def test_call_returns_error_without_running_when_needs_are_missing() -> None:
    def should_not_run() -> dict:
        raise AssertionError("precondition failure should skip runtime execution")

    blocked = Intent.from_function(
        should_not_run,
        id="blocked_action",
        produces={"blocked action completed"},
    )
    blocked.needs = {"approval granted"}

    result = blocked(State())

    assert result.error == "Precondition not met: missing ['approval granted']"
    assert result.last_node == "blocked_action"
    assert "blocked action completed" not in result.facts


@pytest.mark.parametrize("branches", [(), (Intent.from_string("Only one branch"),), []])
def test_branch_operator_rejects_invalid_branch_container(branches: object) -> None:
    condition = Intent.from_string(
        "Check whether the unsafe path should run",
        node_type=NodeType.EVALUATION,
        produces=set(),
    )

    with pytest.raises(ValueError, match="Branch requires a tuple"):
        condition % branches


def test_each_returns_error_for_non_iterable_state_value_without_running_source() -> None:
    def should_not_run() -> dict:
        raise AssertionError("invalid each input should skip item execution")

    source = Intent.from_function(
        should_not_run,
        id="process_item",
        produces={"item processed"},
    )

    each_loop = source.each("items")
    assert each_loop.func is not None

    result = each_loop.func(State(data={"items": 42}))

    assert result.error == "each: state.data['items'] is not iterable"
    assert result.last_node == "process_item"
    assert "item processed" not in result.facts


def test_pursue_stops_after_no_progress_instead_of_retrying_until_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def no_progress(state: State, *, intent_override: str | None = None) -> State:
        calls.append("run")
        return state

    goal = Intent.from_string(
        "The missing fact is eventually produced",
        id="goal",
        produces={"missing fact produced"},
    )
    plan = Intent.from_string("Make no progress", id="no_progress", produces=set())
    monkeypatch.setattr(plan, "_execute", no_progress)

    pursue_loop = goal.pursue(plan, max_steps=5)
    assert pursue_loop.func is not None

    result = pursue_loop.func(State())

    assert calls == ["run"]
    assert result.error is None
    assert "missing fact produced" not in result.facts


def test_pursue_propagates_plan_error_and_does_not_retry_failed_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def failing_plan(state: State, *, intent_override: str | None = None) -> State:
        calls.append("run")
        return state.with_error("downstream plan failed", node_name="failing_plan")

    goal = Intent.from_string(
        "The missing fact is eventually produced",
        id="goal",
        produces={"missing fact produced"},
    )
    plan = Intent.from_string(
        "Fail while producing the missing fact",
        id="failing_plan",
        produces=set(),
    )
    monkeypatch.setattr(plan, "_execute", failing_plan)

    pursue_loop = goal.pursue(plan, max_steps=5)
    assert pursue_loop.func is not None

    result = pursue_loop.func(State())

    assert calls == ["run"]
    assert result.error == "downstream plan failed"
    assert "missing fact produced" not in result.facts
