"""Shared pytest bootstrap for repository-local imports and layered markers."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Final

import pytest

from tests._paths import REPO_ROOT, RESOURCE_DIR, SRC_DIR, SUITES_DIR, TESTS_DIR


def _patch_windows_resource_module() -> None:
    """Prometheus expects resource.getpagesize even on Windows."""
    if sys.platform != "win32":
        return
    try:
        import resource
    except ImportError:
        return
    if not hasattr(resource, "getpagesize"):
        resource.getpagesize = lambda: 4096  # type: ignore[attr-defined]


_patch_windows_resource_module()

MTP_SRC_ROOT = SRC_DIR / "mtp"

for path in (MTP_SRC_ROOT, SRC_DIR, REPO_ROOT, TESTS_DIR):
    path_str = str(path)
    if path_str not in sys.path:
        sys.path.insert(0, path_str)


LAYER_MARKERS: Final[dict[str, str]] = {
    "unit": "unit",
    "integration": "integration",
    "live": "live",
    "benchmark": "benchmark",
}


@pytest.fixture(scope="session")
def resource_dir() -> Path:
    return RESOURCE_DIR


@pytest.fixture(scope="session")
def suites_dir() -> Path:
    return SUITES_DIR


def _relative_parts(item: pytest.Item) -> tuple[str, ...]:
    return Path(str(item.fspath)).resolve().relative_to(REPO_ROOT).parts


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Apply markers from the top-level layer directory under tests/."""
    for item in items:
        rel_parts = _relative_parts(item)
        if len(rel_parts) < 2 or rel_parts[0] != "tests":
            continue
        marker_name = LAYER_MARKERS.get(rel_parts[1])
        if marker_name is None:
            continue
        item.add_marker(getattr(pytest.mark, marker_name))
