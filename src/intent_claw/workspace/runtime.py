"""Workspace worker runtime — utilities."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from intent_claw.models.sandbox import SandboxConfig, WorkspaceMount

if TYPE_CHECKING:
    from intent_config import AideConfig
    from intent_config.manager import SandboxConfig as RuntimeSandboxConfig


def sandbox_config_for_workspace(
    config: "AideConfig",
    *,
    image_override: str = "",
) -> SandboxConfig:
    source: "RuntimeSandboxConfig" = config.claw.sandbox
    image = image_override or source.image
    return SandboxConfig(
        enabled=True,
        image=image,
        workspace_mount=WorkspaceMount(source.workspace_mount),
        mtp_port=source.mtp_port,
        packages=list(source.packages),
        container_prefix=source.container_prefix,
        network_disabled=source.network_disabled,
        global_data_root=source.global_data_root,
        setup_commands=list(source.setup_commands),
        python_bin=source.python_bin,
        pip_install_prefix=source.pip_install_prefix,
    )


def is_sandbox_worker_child() -> bool:
    return os.environ.get("AIDE_SANDBOX_WORKER", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
