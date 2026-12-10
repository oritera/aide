"""Canonical filesystem naming for Aide config and workspace data."""

from __future__ import annotations

from pathlib import Path

AIDE_CONFIG_FILENAME = "aide.yaml"
AIDE_WORKSPACE_DIRNAME = ".aide"
AIDE_DEFAULT_DATA_ROOT = "~/.aide"
AIDE_DEFAULT_WORKSPACE_ROOT = "~/.aide/workspace"
AIDE_HOME_DIR = Path(AIDE_DEFAULT_DATA_ROOT).expanduser()
AIDE_CONTAINER_CONFIG_PATH = f"/app/{AIDE_CONFIG_FILENAME}"

