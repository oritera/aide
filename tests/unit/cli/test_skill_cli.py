from __future__ import annotations

from pathlib import Path

import pytest

from aide.cli.cmd.skill import _build_registry_manager
from intent_claw.registry.git_registry import GitRegistry
from intent_claw.registry.http_registry import HttpRegistry
from intent_config import AideConfig, ConfigManager


@pytest.fixture
def _restore_config_manager_state():
    manager = ConfigManager()
    original_config = manager._config
    original_config_path = manager._config_path
    original_model = manager._model
    try:
        yield manager
    finally:
        manager._config = original_config
        manager._config_path = original_config_path
        manager._model = original_model


def test_build_registry_manager_uses_config_sources(tmp_path: Path, _restore_config_manager_state):
    config = AideConfig()
    config.claw.data_root = str(tmp_path)
    config.claw.registry.clawhub_url = "https://hub.example.com"
    config.claw.registry.clawhub_token = "hub-token"
    config.claw.registry.git_repo = "https://example.com/skills.git"
    ConfigManager().set_runtime_config(config)

    manager = _build_registry_manager()

    assert manager is not None
    http_registry = next(
        registry for registry in manager._registries if isinstance(registry, HttpRegistry)
    )
    git_registry = next(
        registry for registry in manager._registries if isinstance(registry, GitRegistry)
    )

    assert http_registry._base_url == "https://hub.example.com"
    assert http_registry._token == "hub-token"
    assert git_registry._local_path == tmp_path / "registry-cache"
