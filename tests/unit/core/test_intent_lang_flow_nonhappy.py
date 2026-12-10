from __future__ import annotations

import pytest

try:
    from intent_core import NodeType
    from intent_lang import configure
    from intent_lang.flow import For, If, While
    from intent_lang.intent import Intent
    from intent_lang.state import State
    import intent_lang.runtime as intent_runtime
except ImportError:
    pytest.skip("intent-lang DSL not installed (experimental)", allow_module_level=True)


@pytest.fixture(autouse=True)
def _configured_fast_path_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    # These tests exercise decorated-function fast paths only, so the supervisor
    # dependency container is not involved after construction.
    monkeypatch.setattr(
        intent_runtime._IntentRuntime,
        "_build_deps",
        lambda self, intent, input_value: object(),
    )
    configure(name="intent-lang-flow-nonhappy-test", record=False)


def _intent_from(func, *, node_type: NodeType = NodeType.ACTION) -> Intent:
    return Intent.from_function(func, node_type=node_type, produces=set())


def test_if_null_condition_uses_else_branch_without_running_then() -> None:
    calls: list[str] = []

    def null_condition() -> None:
        calls.append("condition")
        return None

    def then_branch() -> dict[str, bool]:
        calls.append("then")
        return {"then": True}

    def else_branch() -> dict[str, bool]:
        calls.append("else")
        return {"else": True}

    logic = If(
        _intent_from(null_condition, node_type=NodeType.EVALUATION),
        _intent_from(then_branch),
        _intent_from(else_branch),
    )

    result = logic(State())

    assert result.error is None
    assert calls == ["condition", "else"]
    assert "else" in result.facts
    assert "then" not in result.facts


def test_while_with_zero_max_steps_does_not_run_plan_or_add_goal_fact() -> None:
    calls: list[str] = []

    def plan(state: State) -> dict[str, bool]:
        calls.append("plan")
        return {"done": True}

    goal = Intent.from_string("Reach done state", id="goal", produces={"done"})
    loop = While(goal, _intent_from(plan), max_steps=0)

    result = loop(State())

    assert result.error is None
    assert calls == []
    assert "done" not in result.facts


def test_while_stops_after_plan_error_without_retrying() -> None:
    calls: list[str] = []

    def failing_plan(state: State) -> State:
        calls.append("plan")
        return state.with_error("plan failed", node_name="failing_plan")

    goal = Intent.from_string("Reach done state", id="goal", produces={"done"})
    loop = While(goal, _intent_from(failing_plan), max_steps=5)

    result = loop(State())

    assert calls == ["plan"]
    assert result.error == "plan failed"
    assert "done" not in result.facts


def test_while_breaks_after_no_progress_iteration() -> None:
    calls: list[str] = []

    def no_progress_plan(state: State) -> dict[str, bool]:
        calls.append("plan")
        return {}

    goal = Intent.from_string("Reach done state", id="goal", produces={"done"})
    loop = While(goal, _intent_from(no_progress_plan), max_steps=5)

    result = loop(State())

    assert result.error is None
    assert calls == ["plan"]
    assert "done" not in result.facts


def test_for_non_iterable_value_returns_error_without_running_body() -> None:
    calls: list[object] = []

    def body(state: State) -> dict[str, bool]:
        calls.append(state.data.get("_item"))
        return {"processed": True}

    loop = For("items", _intent_from(body))

    result = loop(State(data={"items": "not-a-list"}))

    assert calls == []
    assert result.error == "each: state.data['items'] is not iterable"
    assert "processed" not in result.facts


def test_for_stops_after_body_error_and_keeps_failed_item_context() -> None:
    calls: list[str] = []

    def body(state: State) -> State | dict[str, bool]:
        item = state.data["_item"]
        calls.append(item)
        if item == "bad":
            return state.with_error("bad item", node_name="body")
        return {f"processed_{item}": True}

    loop = For("items", _intent_from(body))

    result = loop(State(data={"items": ["ok", "bad", "after"]}))

    assert calls == ["ok", "bad"]
    assert result.error == "bad item"
    assert result.data["_item"] == "bad"
    assert result.data["_index"] == 1
    assert "processed_ok" in result.facts
    assert "processed_after" not in result.facts
