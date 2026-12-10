"""Non-happy path tests for intent-lang State."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from intent_lang.state import State, get_current_state, reset_state, set_current_state


@pytest.mark.parametrize("field", ["facts", "data", "metadata"])
def test_state_rejects_none_for_collection_fields(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        State(**{field: None})


@pytest.mark.parametrize(
    "operation",
    [
        lambda state: state + object(),
        lambda state: state - object(),
        lambda state: state | object(),
    ],
    ids=["add", "subtract", "parallel_merge"],
)
def test_state_operators_reject_non_state_operands(
    operation: Callable[[State], object],
) -> None:
    with pytest.raises(TypeError, match="unsupported operand type"):
        operation(State())


def test_satisfies_rejects_target_without_produces() -> None:
    with pytest.raises(AttributeError, match="produces"):
        State(facts={"ready"}).satisfies(SimpleNamespace())


def test_with_result_dict_keeps_falsy_values_out_of_fact_set() -> None:
    base = State(facts={"existing"}, data={"preserve": "yes"})

    updated = base.with_result(
        {
            "truthy": 1,
            "zero": 0,
            "empty": "",
            "false": False,
            "none": None,
        },
        node_name="apply_result",
    )

    assert updated.data == {
        "preserve": "yes",
        "truthy": 1,
        "zero": 0,
        "empty": "",
        "false": False,
        "none": None,
    }
    assert updated.facts == {"existing", "truthy"}
    assert updated.step_count == 1
    assert updated.last_node_name == "apply_result"
    assert base.facts == {"existing"}
    assert base.data == {"preserve": "yes"}


def test_with_result_state_propagates_error_state() -> None:
    base = State(
        facts={"base"},
        data={"kept": True},
        result={"previous": "value"},
        last_node_name="previous_node",
        step_count=2,
    )
    failed = State(
        facts={"partial"},
        data={"detail": "dependency failed"},
        error="dependency failed",
        last_node_name="failing_node",
        step_count=3,
    )

    merged = base.with_result(failed, node_name="wrapper_node")

    assert merged.facts == {"base", "partial"}
    assert merged.data == {"kept": True, "detail": "dependency failed"}
    assert merged.result is None
    assert merged.error == "dependency failed"
    assert not merged.ok
    assert merged.last_node_name == "wrapper_node"
    assert merged.step_count == 6
    assert base.ok
    assert base.result == {"previous": "value"}


def test_get_current_state_recovers_from_none_context_value() -> None:
    stale = State(facts={"stale"})
    set_current_state(stale)

    try:
        set_current_state(None)  # type: ignore[arg-type]

        fresh = get_current_state()

        assert fresh is not stale
        assert fresh.facts == set()
        assert get_current_state() is fresh
    finally:
        reset_state()
