"""Runtime helpers for building registry clients from aide config."""

from __future__ import annotations

from pathlib import Path

from intent_config import AideConfig, ConfigManager

from intent_claw.registry.manager import RegistryManager

_DEFAULT_CLAWHUB_URL = "https://clawhub.ai"


def registry_cache_dir(config: AideConfig | None = None) -> Path:
    active = config or ConfigManager().config
    return Path(active.claw.data_root).expanduser() / "registry-cache"


def build_registry_manager(
    config: AideConfig | None = None,
    *,
    include_default_clawhub: bool = False,
) -> RegistryManager | None:
    active = config or ConfigManager().config
    registry = active.claw.registry
    manager = RegistryManager()

    hub_url = registry.clawhub_url or (_DEFAULT_CLAWHUB_URL if include_default_clawhub else "")
    if hub_url:
        from intent_claw.registry.http_registry import HttpRegistry

        manager.add(HttpRegistry(hub_url, token=registry.clawhub_token or None))

    if registry.git_repo:
        from intent_claw.registry.git_registry import GitRegistry

        manager.add(GitRegistry(registry.git_repo, registry_cache_dir(active)))

    return manager if manager.has_registries else None
