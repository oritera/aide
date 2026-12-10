"""Lazy exports for workspace management."""

from __future__ import annotations

from importlib import import_module

_EXPORTS = {
    "Catalog": "intent_claw.models.workspace",
    "WorkspaceCreate": "intent_claw.models.workspace",
    "WorkspaceInfo": "intent_claw.models.workspace",
    "WorkspaceStatus": "intent_claw.models.workspace",
    "WorkspaceUpdate": "intent_claw.models.workspace",
    "WorkspaceInstance": "intent_claw.workspace.manager",
    "WorkspaceManager": "intent_claw.workspace.manager",
    "WorkspaceRecord": "intent_claw.workspace.store",
    "WorkspaceStore": "intent_claw.workspace.store",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(module_name)
    return getattr(module, name)
