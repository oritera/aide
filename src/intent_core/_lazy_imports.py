"""Shared helpers for package-level lazy re-exports."""

from __future__ import annotations

from importlib import import_module

ExportSpec = tuple[str, tuple[str, ...]]
__all__ = ["ExportSpec", "build_exports", "resolve_export"]


def build_exports(*specs: ExportSpec) -> dict[str, str]:
    """Build a ``name -> module`` map from grouped export specs."""
    exports: dict[str, str] = {}
    for module_name, names in specs:
        for name in names:
            exports[name] = module_name
    return exports


def resolve_export(name: str, exports: dict[str, str], package_name: str) -> object:
    """Resolve one lazy export or raise the standard AttributeError."""
    module_name = exports.get(name)
    if module_name is None:
        raise AttributeError(f"module {package_name!r} has no attribute {name!r}")
    module = import_module(module_name)
    return getattr(module, name)
