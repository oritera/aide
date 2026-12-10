"""GitHub workspace detection and resource management."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import yaml

log = logging.getLogger(__name__)

_RESOURCE_YAML = Path(__file__).parent / "resources" / "github.yaml"


def detect(project_root: Path) -> bool:
    """Detect whether *project_root* is a GitHub repository."""
    try:
        result = subprocess.run(
            ["git", "remote", "-v"],
            cwd=str(project_root),
            capture_output=True, text=True, timeout=5,
        )
        return "github.com" in result.stdout
    except Exception:
        return False


def load_yaml() -> dict:
    """Load GitHub resource definitions from bundled YAML."""
    with open(_RESOURCE_YAML, encoding="utf-8") as f:
        return yaml.safe_load(f)
