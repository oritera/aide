"""Lazy exports for agent runtime types."""

from __future__ import annotations

from importlib import import_module

__all__ = ["AgentLoop"]


def __getattr__(name: str):
    if name != "AgentLoop":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module("intent_claw.agent.loop")
    return module.AgentLoop
