"""Aide canonical builtin Registry (process-wide singleton).

Holds the `mtp` namespace populated by MTP builtin decorator imports.
Each workspace starts by deep-cloning this canonical into its own Registry,
then layers builtin resource and workspace-local tools on top via the normal loader.
Replaces the previous per-workspace `importlib.reload` hack.
"""

from __future__ import annotations

import importlib
import sys

from mtp.infra import registry as _mtp_global
from mtp.infra import reset_context_registry, set_context_registry
from mtp.infra.registry import Registry

from intent_core.runtime.tool_registrar import clone_namespace

_CANONICAL: Registry | None = None


def _populate_global_builtin_registry(*, reload_modules: bool = False) -> None:
    """Register MTP builtins into the process-global registry.

    Builtin modules may be imported while a workspace/context registry is
    active. In that case decorator registration targets the context registry,
    and later normal imports are cached. Force the default registry while
    importing, and reload on fallback when the modules were already cached.
    """
    token = set_context_registry(_mtp_global)
    try:
        if reload_modules:
            for module_name in (
                "mtp.tools.builtins.fs",
                "mtp.tools.builtins.job",
                "mtp.tools.builtins.web",
                "mtp.tools.builtins.tool",
                "mtp.runtime.runtime_tools",
            ):
                module = sys.modules.get(module_name)
                if module is None:
                    importlib.import_module(module_name)
                else:
                    importlib.reload(module)
            return

        from mtp.tools.builtins import register_builtin_tools
        import mtp.runtime.runtime_tools  # noqa: F401  # import triggers @toolset("runtime")

        register_builtin_tools()
    finally:
        reset_context_registry(token)


def get_builtin_registry() -> Registry:
    """Return the process-wide canonical builtin Registry, populating on first call."""
    global _CANONICAL
    if _CANONICAL is not None:
        return _CANONICAL

    _populate_global_builtin_registry()

    mtp_ns = _mtp_global.get_namespace("mtp")
    if mtp_ns is None:
        _populate_global_builtin_registry(reload_modules=True)
        mtp_ns = _mtp_global.get_namespace("mtp")
        if mtp_ns is None:
            raise RuntimeError(
                "MTP global registry lacks 'mtp' namespace after builtin import — "
                "builtins may have been first-imported under a non-default context registry."
            )

    canonical = Registry()
    canonical._namespaces["mtp"] = clone_namespace(mtp_ns)
    _CANONICAL = canonical
    return _CANONICAL


def clone_builtin_registry() -> Registry:
    """Deep-clone the canonical registry for a fresh workspace."""
    src = get_builtin_registry()
    dst = Registry()
    for ns_name in src.list_namespaces():
        ns = src.get_namespace(ns_name)
        if ns is not None:
            dst._namespaces[ns_name] = clone_namespace(ns)
    return dst
