"""Shared sandbox CLI option handling."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from intent_config import SandboxConfig as RuntimeSandboxConfig


class SandboxPreset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    image: str | None = None
    python_bin: str | None = None
    pip_install_prefix: str | None = None
    setup_commands: list[str] = Field(default_factory=list)


SANDBOX_PRESETS: dict[str, SandboxPreset] = {
    "kali": SandboxPreset(
        image="kalilinux/kali-rolling",
        python_bin="python3",
        pip_install_prefix="pip3 install --no-cache-dir --break-system-packages",
        setup_commands=[
            "for i in 1 2 3; do apt-get update && apt-get install -y --fix-missing python3-pip && break || sleep 5; done && rm -rf /var/lib/apt/lists/*",
        ],
    ),
}


def apply_sandbox_config(
    cfg: RuntimeSandboxConfig,
    sandbox_value: str | None,
) -> None:
    """Enable sandbox and apply preset/image override from a CLI value."""
    cfg.enabled = True
    if sandbox_value is None:
        return
    if sandbox_value == "":
        return
    if sandbox_value in SANDBOX_PRESETS:
        preset = SANDBOX_PRESETS[sandbox_value]
        if preset.image is not None:
            cfg.image = preset.image
        if preset.python_bin is not None:
            cfg.python_bin = preset.python_bin
        if preset.pip_install_prefix is not None:
            cfg.pip_install_prefix = preset.pip_install_prefix
        cfg.setup_commands = list(preset.setup_commands)
    else:
        cfg.image = sandbox_value
