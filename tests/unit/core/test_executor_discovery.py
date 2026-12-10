from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from intent_config import AideConfig, ConfigManager
from intent_core.executor.discovery import (
    CLI_EXECUTOR_NAMES,
    DiscoveredExecutor,
    DiscoveryResult,
    discover_cli_executors,
    enrich_config_with_discovered_executors,
)
from intent_core.executor.factory import resolve_executor_config


def _minimal_config() -> AideConfig:
    return AideConfig(
        providers={"default": {"provider": "openai", "model": "gpt-5.1-all"}},
    )


@pytest.fixture(autouse=True)
def _stable_aiscan_availability():
    with (
        patch("intent_core.executor.discovery._aiscan_available", return_value=False),
        patch("intent_core.executor.discovery._codex_model", return_value=""),
        patch("intent_core.executor.discovery._codex_base_url", return_value=""),
    ):
        yield


def _patch_all_available():
    return (
        patch("intent_core.executor.discovery._claude_code_available", return_value=True),
        patch("intent_core.executor.discovery._codex_available", return_value=True),
        patch("intent_core.executor.discovery._opencode_available", return_value=True),
        patch("intent_core.executor.discovery._claude_code_auth", return_value="ok"),
        patch("intent_core.executor.discovery._codex_auth", return_value="ok"),
        patch("intent_core.executor.discovery._opencode_auth", return_value="ok"),
    )


def _patch_none_available():
    return (
        patch("intent_core.executor.discovery._claude_code_available", return_value=False),
        patch("intent_core.executor.discovery._codex_available", return_value=False),
        patch("intent_core.executor.discovery._opencode_available", return_value=False),
    )


class TestDiscoverCliExecutors:
    def test_discovers_aiscan(self):
        with (
            patch("intent_core.executor.discovery._claude_code_available", return_value=False),
            patch("intent_core.executor.discovery._codex_available", return_value=False),
            patch("intent_core.executor.discovery._opencode_available", return_value=False),
            patch("intent_core.executor.discovery._aiscan_available", return_value=True),
        ):
            found = discover_cli_executors()

        assert [result.name for result in found] == ["aiscan"]

    def test_returns_available_tools(self):
        with (
            patch("intent_core.executor.discovery._claude_code_available", return_value=True),
            patch("intent_core.executor.discovery._codex_available", return_value=False),
            patch("intent_core.executor.discovery._opencode_available", return_value=True),
            patch("intent_core.executor.discovery._claude_code_auth", return_value="ok"),
            patch("intent_core.executor.discovery._opencode_auth", return_value="ok"),
        ):
            found = discover_cli_executors()

        names = {r.name for r in found}
        assert names == {"claude-code", "opencode"}

    def test_returns_empty_when_nothing_available(self):
        p1, p2, p3 = _patch_none_available()
        with p1, p2, p3:
            found = discover_cli_executors()
        assert found == []

    def test_returns_all_when_everything_available(self):
        patches = _patch_all_available()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            found = discover_cli_executors()
        assert {r.name for r in found} == {"claude-code", "codex", "opencode"}

    def test_probe_exception_is_swallowed(self):
        with (
            patch("intent_core.executor.discovery._claude_code_available", side_effect=RuntimeError("boom")),
            patch("intent_core.executor.discovery._codex_available", return_value=True),
            patch("intent_core.executor.discovery._opencode_available", return_value=False),
            patch("intent_core.executor.discovery._codex_auth", return_value="ok"),
        ):
            found = discover_cli_executors()
        assert [r.name for r in found] == ["codex"]


class TestAuthProbing:
    def test_claude_code_auth_ok(self):
        patches = _patch_all_available()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            found = discover_cli_executors()
        cc = next(r for r in found if r.name == "claude-code")
        assert cc.auth_ok
        assert cc.auth_status == "ok"

    def test_codex_auth_missing_key(self):
        with (
            patch("intent_core.executor.discovery._codex_available", return_value=True),
            patch("intent_core.executor.discovery._claude_code_available", return_value=False),
            patch("intent_core.executor.discovery._opencode_available", return_value=False),
            patch("intent_core.executor.discovery._codex_auth", return_value="missing OPENAI_API_KEY"),
        ):
            found = discover_cli_executors()
        codex = found[0]
        assert not codex.auth_ok
        assert "OPENAI_API_KEY" in codex.auth_status

    def test_codex_captures_api_key_from_env(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-123")
        with (
            patch("intent_core.executor.discovery._codex_available", return_value=True),
            patch("intent_core.executor.discovery._claude_code_available", return_value=False),
            patch("intent_core.executor.discovery._opencode_available", return_value=False),
            patch("intent_core.executor.discovery._codex_auth", return_value="ok"),
        ):
            found = discover_cli_executors()
        codex = found[0]
        assert codex.auth_ok
        assert codex.api_key == "sk-test-123"

    def test_auth_probe_failure_does_not_crash(self):
        with (
            patch("intent_core.executor.discovery._claude_code_available", return_value=True),
            patch("intent_core.executor.discovery._codex_available", return_value=False),
            patch("intent_core.executor.discovery._opencode_available", return_value=False),
            patch("intent_core.executor.discovery._claude_code_auth", side_effect=OSError("permission")),
        ):
            found = discover_cli_executors()
        assert len(found) == 1
        assert found[0].auth_status == "unknown"


class TestEnrichConfig:
    def test_injects_provider_and_executor(self):
        config = _minimal_config()
        patches = _patch_all_available()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            enrich_config_with_discovered_executors(config)

        assert "claude-code" in config.executors
        assert "codex" in config.executors
        assert "opencode" in config.executors
        assert "_auto_claude-code" in config.providers
        assert "_auto_codex" in config.providers
        assert "_auto_opencode" in config.providers

        assert config.providers["_auto_codex"].provider == "codex"
        assert config.providers["_auto_codex"].model == "gpt-5.4"
        assert config.executors["codex"].provider == "_auto_codex"

    def test_explicit_executor_not_overwritten(self):
        config = AideConfig(
            providers={
                "default": {"provider": "openai", "model": "gpt-5.1-all"},
                "my-codex": {"provider": "codex", "model": "gpt-5.0"},
            },
            executors={
                "codex": {"provider": "my-codex", "model": "gpt-5.0"},
            },
        )
        patches = _patch_all_available()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            enrich_config_with_discovered_executors(config)

        assert config.executors["codex"].provider == "my-codex"
        assert config.executors["codex"].model == "gpt-5.0"
        assert "_auto_codex" not in config.providers
        assert "claude-code" in config.executors
        assert "opencode" in config.executors

    def test_no_injection_when_nothing_available(self):
        config = _minimal_config()
        p1, p2, p3 = _patch_none_available()
        with p1, p2, p3:
            enrich_config_with_discovered_executors(config)

        assert len(config.executors) == 0
        assert list(config.providers.keys()) == ["default"]

    def test_codex_api_key_injected_into_provider(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-injected")
        config = _minimal_config()
        with (
            patch("intent_core.executor.discovery._claude_code_available", return_value=False),
            patch("intent_core.executor.discovery._codex_available", return_value=True),
            patch("intent_core.executor.discovery._opencode_available", return_value=False),
            patch("intent_core.executor.discovery._codex_auth", return_value="ok"),
        ):
            enrich_config_with_discovered_executors(config)

        assert config.providers["_auto_codex"].api_key == "sk-injected"


class TestFactoryIntegration:
    def test_resolve_auto_discovered_executor(self):
        config = _minimal_config()
        patches = _patch_all_available()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            enrich_config_with_discovered_executors(config)

        resolved = resolve_executor_config(config, "codex")
        assert resolved.provider.provider == "codex"
        assert resolved.provider.model == "gpt-5.4"

    def test_resolve_unknown_cli_tool_gives_hint(self):
        config = _minimal_config()

        with pytest.raises(ValueError, match="known CLI tool but was not found"):
            resolve_executor_config(config, "codex")

    def test_resolve_truly_unknown_gives_generic_error(self):
        config = _minimal_config()

        with pytest.raises(ValueError, match="Unknown executor"):
            resolve_executor_config(config, "nonexistent")


class TestConfigManagerIntegration:
    def test_load_config_runs_discovery(self, monkeypatch, tmp_path: Path):
        config_path = tmp_path / "aide.yaml"
        config_path.write_text(
            yaml.safe_dump(
                {"providers": {"default": {"provider": "openai", "model": "gpt-5.1-all"}}},
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        patches = _patch_all_available()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            config = ConfigManager().load_config(config_path)

        assert "codex" in config.executors
        assert "claude-code" in config.executors
        assert "opencode" in config.executors

    def test_load_config_skips_discovery_when_disabled(self, monkeypatch, tmp_path: Path):
        config_path = tmp_path / "aide.yaml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "providers": {"default": {"provider": "openai", "model": "gpt-5.1-all"}},
                    "claw": {"auto_discover_executors": False},
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        patches = _patch_all_available()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            config = ConfigManager().load_config(config_path)

        assert len(config.executors) == 0

    def test_env_var_disables_discovery(self, monkeypatch, tmp_path: Path):
        config_path = tmp_path / "aide.yaml"
        config_path.write_text(
            yaml.safe_dump(
                {"providers": {"default": {"provider": "openai", "model": "gpt-5.1-all"}}},
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("AIDE_AUTO_DISCOVER_EXECUTORS", "false")

        patches = _patch_all_available()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            config = ConfigManager().load_config(config_path)

        assert len(config.executors) == 0


class TestCliExecutorNames:
    def test_contains_known_names(self):
        assert "claude-code" in CLI_EXECUTOR_NAMES
        assert "codex" in CLI_EXECUTOR_NAMES
        assert "opencode" in CLI_EXECUTOR_NAMES
        assert "aiscan" in CLI_EXECUTOR_NAMES
