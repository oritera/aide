from __future__ import annotations

from pathlib import Path

import pytest

from intent_config import AideConfig, ConfigManager
from intent_core.runtime.node_emitter import _prompt_dump_root, _prompt_dump_run_label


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


def test_prompt_dump_helpers_fall_back_to_runtime_config(tmp_path: Path, _restore_config_manager_state):
    config = AideConfig()
    config.claw.prompt_dump.dir = str(tmp_path / "prompt-dumps")
    config.claw.prompt_dump.run_label = "cfg-run"
    ConfigManager().set_runtime_config(config)

    assert _prompt_dump_root({}) == (tmp_path / "prompt-dumps").resolve()
    assert _prompt_dump_run_label({}) == "cfg-run"


def test_prompt_dump_metadata_overrides_config(tmp_path: Path, _restore_config_manager_state):
    config = AideConfig()
    config.claw.prompt_dump.dir = str(tmp_path / "from-config")
    config.claw.prompt_dump.run_label = "cfg-run"
    ConfigManager().set_runtime_config(config)

    assert _prompt_dump_root({"prompt_dump_dir": str(tmp_path / "from-metadata")}) == (
        tmp_path / "from-metadata"
    ).resolve()
    assert _prompt_dump_run_label({"prompt_dump_run_label": "meta-run"}) == "meta-run"
