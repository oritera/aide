"""
Decorators for intent-lang nodes.
"""

from __future__ import annotations

from typing import Any, Callable, Optional, Set, Union
from functools import wraps

from intent_core import NodeType
from intent_lang.intent import Intent


def intent(
    *,
    prompt: Optional[str] = None,
    id: Optional[str] = None,
    node_type: NodeType = NodeType.ACTION,
    history: bool = False,
    produces: Optional[Set[str]] = None,
    **metadata: Any,
) -> Union[Callable[[Callable], Callable], Intent]:
    """
    Decorator/factory for creating Intent nodes.

    Usage:
        # As decorator
        @intent()
        def load_data() -> dict:
            '''Load data from source.'''
            return {"data_loaded": True}

        state = load_data(state)

        # As factory (pure prompt, no function)
        state = intent(prompt="analyze data")(state)

        # Compose with operators
        pipeline = intent(prompt="step1") * intent(prompt="step2")
    """
    if prompt is not None:
        return Intent.from_string(
            prompt,
            node_type=node_type,
            id=id,
            history=history,
            produces=produces,
            **metadata,
        )
    return _make_decorator(node_type, id, history, produces, metadata)


# Backward compatibility alias
action = intent


def _make_decorator(
    node_type: NodeType,
    id: Optional[str],
    history: bool,
    produces: Optional[Set[str]],
    metadata: dict,
) -> Callable[[Callable], Callable]:
    """Create decorator that wraps function as Intent."""

    def decorator(func: Callable) -> Callable:
        intent_obj = Intent.from_function(
            func,
            node_type=node_type,
            id=id,
            history=history,
            produces=produces,
            **metadata,
        )

        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return intent_obj(*args, **kwargs)

        wrapper.__intent__ = intent_obj
        return wrapper

    return decorator


def get_intent(func: Callable) -> Intent:
    """Get the Intent from a decorated function."""
    obj = getattr(func, "__intent__", None)
    if obj is None:
        raise ValueError(f"Function {func.__name__} is not decorated with @intent.")
    return obj


