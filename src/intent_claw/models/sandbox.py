"""Sandbox models."""

from __future__ import annotations

import hashlib
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class WorkspaceMount(StrEnum):
    NONE = "none"
    RO = "ro"
    RW = "rw"


class SandboxConfig(BaseModel):
    """Container sandbox configuration."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    image: str = Field(default="m.daocloud.io/docker.io/library/python:3.12-slim")
    workspace_mount: WorkspaceMount = WorkspaceMount.RW
    mtp_port: int = Field(default=8100)
    packages: list[str] = Field(default_factory=list)
    container_prefix: str = "apg-sandbox"
    network_disabled: bool = False
    global_data_root: str = "~/.aide"  # host path for intent.db
    # Third-party image support
    setup_commands: list[str] = Field(default_factory=list)
    python_bin: str = "python"
    pip_install_prefix: str = "pip install --no-cache-dir"

    def image_tag(self) -> str:
        """Deterministic tag from base image + packages + setup (moltis pattern)."""
        content = "\n".join([
            self.image,
            self.pip_install_prefix,
            *sorted(self.packages),
            *self.setup_commands,
        ])
        digest = hashlib.sha256(content.encode()).hexdigest()[:12]
        return f"{self.container_prefix}:{digest}"


class ExecResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
