from __future__ import annotations

from pathlib import Path

import yaml
import pytest

from intent_config import (
    AideConfig,
    ConfigManager,
    ExecutorConfig,
    ProviderConfig,
    patch_config_group,
    read_config_group,
)


@pytest.fixture(autouse=True)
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


def test_runtime_config_scope_overrides_active_config_without_mutating_default():
    manager = ConfigManager()
    base = AideConfig(
        providers={
            "default": ProviderConfig(
                provider="openai",
                model="base-model",
                api_key="sk-base-secret",
                base_url="https://base.example/v1",
            ),
        }
    )
    manager.set_runtime_config(base)

    override = base.model_copy(deep=True)
    override.providers["default"].model = "override-model"
    override.providers["default"].base_url = "https://override.example/v1"

    assert manager.get_runtime_config() is None
    assert manager.config.providers["default"].model == "base-model"

    with manager.runtime_config_scope(override):
        assert manager.get_runtime_config() is override
        assert manager.config.providers["default"].model == "override-model"
        assert manager.default_config.providers["default"].model == "base-model"

    assert manager.get_runtime_config() is None
    assert manager.config.providers["default"].model == "base-model"


def test_patch_group_preserves_masked_secret_and_persists(tmp_path: Path):
    config_path = tmp_path / "aide.yaml"
    config_path.write_text(
        yaml.dump(
            {
                "providers": {
                    "default": {
                        "provider": "openai",
                        "model": "gpt-4.1",
                        "api_key": "sk-real-secret",
                        "base_url": "https://initial.example/v1",
                    }
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    manager = ConfigManager()
    manager.reload(config_path)

    updated = manager.patch_group(
        "providers",
        {
            "default": {
                "model": "gpt-5.4",
                "api_key": "sk-****cret",
                "base_url": "https://patched.example/v1",
            },
        },
        persist=True,
        allow_missing_file=False,
    )

    assert updated.providers["default"].model == "gpt-5.4"
    assert updated.providers["default"].base_url == "https://patched.example/v1"
    assert updated.providers["default"].api_key == "sk-real-secret"

    persisted = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert persisted["providers"]["default"]["model"] == "gpt-5.4"
    assert persisted["providers"]["default"]["base_url"] == "https://patched.example/v1"
    assert persisted["providers"]["default"]["api_key"] == "sk-real-secret"


def test_read_config_group_masks_sensitive_values():
    config = AideConfig(
        providers={
            "default": ProviderConfig(
                provider="openai",
                model="gpt-5.4",
                api_key="sk-super-secret",
                base_url="https://api.example/v1",
            ),
        }
    )

    unmasked = read_config_group(config, "providers", mask_secrets=False)
    masked = read_config_group(config, "providers", mask_secrets=True)

    assert unmasked == {
        "default": {
            "provider": "openai",
            "model": "gpt-5.4",
            "api_key": "sk-super-secret",
            "base_url": "https://api.example/v1",
            "max_retries": 10,
        },
    }
    assert masked is not None
    assert masked["default"]["api_key"] == "sk-****cret"
    assert read_config_group(config, "missing") is None


def test_read_providers_group_masks_nested_api_keys():
    config = AideConfig(
        providers={
            "default": ProviderConfig(
                provider="openai",
                model="gpt-5.4",
                api_key="sk-default-secret",
            ),
            "codex-remote": ProviderConfig(
                provider="codex",
                model="gpt-5.4",
                api_key="sk-codex-secret",
                base_url="https://codex.example/v1",
            ),
        },
    )

    masked = read_config_group(config, "providers", mask_secrets=True)

    assert masked is not None
    assert masked["default"]["api_key"] == "sk-****cret"
    assert masked["codex-remote"]["api_key"] == "sk-****cret"
    assert masked["codex-remote"]["base_url"] == "https://codex.example/v1"


def test_patch_providers_group_preserves_masked_nested_secret_and_persists(tmp_path: Path):
    config_path = tmp_path / "aide.yaml"
    config_path.write_text(
        yaml.dump(
            {
                "providers": {
                    "default": {
                        "provider": "openai",
                        "model": "deepseek-v4-pro",
                        "api_key": "sk-default-secret",
                        "base_url": "https://api.deepseek.com",
                    },
                    "codex-remote": {
                        "provider": "codex",
                        "model": "gpt-5.4",
                        "api_key": "sk-codex-secret",
                        "base_url": "https://codex.example/v1",
                    },
                },
                "executors": {
                    "codex": {
                        "provider": "codex-remote",
                    },
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    manager = ConfigManager()
    manager.reload(config_path)

    updated = manager.patch_group(
        "providers",
        {
            "codex-remote": {
                "provider": "codex",
                "model": "gpt-5.5",
                "api_key": "sk-****cret",
                "base_url": "https://codex.example/v1",
            },
        },
        persist=True,
        allow_missing_file=False,
    )

    assert updated.providers["codex-remote"].model == "gpt-5.5"
    assert updated.providers["codex-remote"].api_key == "sk-codex-secret"

    persisted = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert persisted["providers"]["codex-remote"]["model"] == "gpt-5.5"
    assert persisted["providers"]["codex-remote"]["api_key"] == "sk-codex-secret"


def test_patch_executors_group_updates_named_executor():
    config = AideConfig(
        providers={
            "default": ProviderConfig(provider="openai", model="deepseek-v4-pro"),
            "codex-remote": ProviderConfig(provider="codex", model="gpt-5.4"),
        },
        executors={
            "codex": ExecutorConfig(provider="codex-remote"),
        },
    )

    updated, cleaned = patch_config_group(
        config,
        "executors",
        {
            "codex": {
                "provider": "codex-remote",
                "model": "gpt-5.5",
                "reasoning_effort": "high",
            },
        },
    )

    assert cleaned["codex"]["model"] == "gpt-5.5"
    assert updated.executors["codex"].model == "gpt-5.5"
    assert updated.executors["codex"].reasoning_effort == "high"


def test_patch_config_group_skips_masked_secret_placeholders():
    config = AideConfig(
        providers={
            "default": ProviderConfig(
                provider="openai",
                model="gpt-4.1",
                api_key="sk-real-secret",
                base_url="https://initial.example/v1",
            ),
        }
    )

    updated, cleaned = patch_config_group(
        config,
        "providers",
        {
            "default": {
                "model": "gpt-5.4",
                "api_key": "sk-****cret",
                "base_url": "https://patched.example/v1",
            },
        },
    )

    assert cleaned == {
        "default": {
            "model": "gpt-5.4",
            "base_url": "https://patched.example/v1",
        },
    }
    assert updated.providers["default"].model == "gpt-5.4"
    assert updated.providers["default"].base_url == "https://patched.example/v1"
    assert updated.providers["default"].api_key == "sk-real-secret"
    assert config.providers["default"].model == "gpt-4.1"


def test_patch_claw_group_updates_cli_tools():
    config = AideConfig()

    updated, cleaned = patch_config_group(
        config,
        "claw",
        {
            "cli_tools": ["mapping"],
        },
    )

    assert cleaned == {"cli_tools": ["mapping"]}
    assert updated.claw.cli_tools == ["mapping"]
    assert config.claw.cli_tools == []


def test_patch_claw_group_updates_integrations():
    config = AideConfig()

    updated, cleaned = patch_config_group(
        config,
        "claw",
        {
            "integrations": {
                "github": {
                    "repo": "owner/repo",
                    "labels": "triage",
                }
            }
        },
    )

    assert cleaned == {
        "integrations": {
            "github": {
                "repo": "owner/repo",
                "labels": "triage",
            }
        }
    }
    assert updated.claw.integrations["github"]["repo"] == "owner/repo"
    assert config.claw.integrations == {}


def test_patch_prompt_dump_group_updates_settings():
    config = AideConfig()

    updated, cleaned = patch_config_group(
        config,
        "prompt_dump",
        {
            "dir": "~/tmp/prompt-dumps",
            "run_label": "trace",
        },
    )

    assert cleaned == {
        "dir": "~/tmp/prompt-dumps",
        "run_label": "trace",
    }
    assert updated.claw.prompt_dump.dir == "~/tmp/prompt-dumps"
    assert updated.claw.prompt_dump.run_label == "trace"


def test_load_config_applies_prompt_dump_env_overrides(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("AIDE_PROMPT_DUMP_DIR", str(tmp_path / "dumps"))
    monkeypatch.setenv("AIDE_PROMPT_DUMP_RUN_LABEL", "from-env")

    manager = ConfigManager()
    config = manager.load_config(tmp_path / "missing-aide.yaml")

    assert config.claw.prompt_dump.dir == str(tmp_path / "dumps")
    assert config.claw.prompt_dump.run_label == "from-env"


def test_old_top_level_provider_config_is_rejected():
    with pytest.raises(ValueError, match="providers.default"):
        AideConfig.model_validate({
            "provider": {
                "provider": "openai",
                "model": "gpt-5.4",
            }
        })


def test_old_top_level_claw_fields_are_rejected():
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        AideConfig.model_validate({"workspace": "/tmp/aide"})


def test_executor_connection_fields_must_live_under_providers():
    with pytest.raises(ValueError, match="may not define api_key"):
        AideConfig.model_validate({
            "providers": {
                "default": {
                    "provider": "openai",
                    "model": "gpt-5.4",
                }
            },
            "executors": {
                "codex": {
                    "provider": "default",
                    "api_key": "secret",
                }
            },
        })


def test_executor_provider_reference_must_exist():
    with pytest.raises(ValueError, match="unknown provider"):
        AideConfig(
            executors={
                "codex": ExecutorConfig(provider="missing"),
            }
        )


def test_intent_core_config_manager_reexports_shared_intent_config():
    from intent_core.config import ConfigManager as CoreConfigManager
    from intent_core.config.manager import config_manager as core_config_manager
    from intent_config import config_manager

    assert CoreConfigManager is ConfigManager
    assert core_config_manager is config_manager


def test_find_config_file_prefers_local_aide_yaml_over_home(monkeypatch, tmp_path: Path):
    home_dir = tmp_path / "home" / ".aide"
    home_dir.mkdir(parents=True)
    (home_dir / "aide.yaml").write_text("providers:\n  default:\n    provider: openai\n", encoding="utf-8")

    project = tmp_path / "project"
    project.mkdir()
    local = project / "aide.yaml"
    local.write_text("providers:\n  default:\n    provider: openai\n", encoding="utf-8")

    monkeypatch.chdir(project)
    monkeypatch.setattr("intent_config.manager.AIDE_HOME_DIR", home_dir)

    assert ConfigManager.find_config_file() == local


def test_find_config_file_discovers_workspace_local_dot_aide(monkeypatch, tmp_path: Path):
    home_dir = tmp_path / "home" / ".aide"
    home_dir.mkdir(parents=True)

    project = tmp_path / "project"
    nested = project / "src" / "pkg"
    nested.mkdir(parents=True)
    workspace_config = project / ".aide" / "aide.yaml"
    workspace_config.parent.mkdir(parents=True)
    workspace_config.write_text(
        "providers:\n  default:\n    provider: openai\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(nested)
    monkeypatch.setattr("intent_config.manager.AIDE_HOME_DIR", home_dir)

    assert ConfigManager.find_config_file() == workspace_config


def test_find_config_file_ignores_historical_default_names(monkeypatch, tmp_path: Path):
    home_dir = tmp_path / "home" / ".aide"
    home_dir.mkdir(parents=True)

    project = tmp_path / "project"
    project.mkdir()
    (project / "config.yaml").write_text("providers: {}\n", encoding="utf-8")
    for retired_name in ("intent", "apg"):
        retired_dir = project / f".{retired_name}"
        retired_dir.mkdir()
        (retired_dir / "config.yaml").write_text("providers: {}\n", encoding="utf-8")

    monkeypatch.chdir(project)
    monkeypatch.setitem(ConfigManager.find_config_file.__globals__, "AIDE_HOME_DIR", home_dir)

    assert ConfigManager.find_config_file() is None
