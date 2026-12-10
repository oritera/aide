"""Sandbox factory — create Sandbox instances from configuration."""

from __future__ import annotations

from pathlib import Path

from intent_claw.models.sandbox import SandboxConfig
from intent_claw.sandbox.base import Sandbox


def create_sandbox(
    config: SandboxConfig,
    workspace: Path,
    *,
    project_root: Path | None = None,
    config_path: Path | None = None,
) -> Sandbox:
    """Create a Sandbox instance based on configuration.

    Currently supports Docker only. Extend with match on a `backend` field
    when K8s/Podman support is added.
    """
    from intent_claw.sandbox.docker import DockerSandbox

    return DockerSandbox(workspace, project_root=project_root, config_path=config_path)


def container_id(workspace_name: str, config: SandboxConfig) -> str:
    """Generate deterministic container ID for a workspace."""
    return f"{config.container_prefix}-{workspace_name}"
