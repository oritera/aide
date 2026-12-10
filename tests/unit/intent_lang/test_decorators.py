from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from intent_lang import decorators


def test_get_intent_rejects_undecorated_function() -> None:
    def plain_function() -> None:
        return None

    with pytest.raises(ValueError, match="plain_function.*not decorated"):
        decorators.get_intent(plain_function)


def test_intent_prompt_factory_propagates_invalid_node_type() -> None:
    with pytest.raises(ValidationError, match="Input should be .*action"):
        decorators.intent(prompt="Reject invalid node type", node_type="invalid")


def test_intent_prompt_factory_propagates_from_string_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_from_string(*args: object, **kwargs: object) -> object:
        raise RuntimeError("from_string unavailable")

    monkeypatch.setattr(
        decorators,
        "Intent",
        SimpleNamespace(from_string=failing_from_string),
    )

    with pytest.raises(RuntimeError, match="from_string unavailable"):
        decorators.intent(prompt="")


def test_intent_decorator_propagates_from_function_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_from_function(*args: object, **kwargs: object) -> object:
        raise RuntimeError("from_function unavailable")

    monkeypatch.setattr(
        decorators,
        "Intent",
        SimpleNamespace(from_function=failing_from_function),
    )

    def will_not_wrap() -> None:
        return None

    with pytest.raises(RuntimeError, match="from_function unavailable"):
        decorators.intent()(will_not_wrap)
