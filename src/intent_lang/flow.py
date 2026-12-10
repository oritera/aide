"""
Intent-lang flow control — thin wrappers over Intent operators.

If    = % (branch)
While = pursue (satisfaction loop)
For   = each (iteration)
"""
from __future__ import annotations
from typing import Optional
from intent_lang.intent import Intent


def If(
    condition: Intent,
    then_do: Intent,
    else_do: Optional[Intent] = None,
) -> Intent:
    """State-based branching — single execution.

    Returns a composed Intent:  condition % (then_do, else_do or noop)
    """
    return condition % (then_do, else_do or Intent.noop())


def While(
    goal: Intent,
    plan: Intent,
    *,
    max_steps: int = 20,
) -> Intent:
    """Goal-driven loop — repeat plan until goal is satisfied.

    Returns a composed Intent:  goal.pursue(plan)
    """
    return goal.pursue(plan, max_steps=max_steps)


def For(
    key: str,
    body: Intent,
    *,
    item_key: str = "_item",
) -> Intent:
    """Iteration — apply body to each element in state.data[key].

    Returns a composed Intent:  body.each(key)
    """
    return body.each(key, item_key=item_key)
