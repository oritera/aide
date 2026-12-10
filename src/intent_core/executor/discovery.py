"""Auto-discovery of CLI-based executors.

Probes the local environment for known CLI tools (codex, claude-code,
opencode) and injects synthetic provider + executor entries into an
AideConfig so they are available as named executors without manual
configuration.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from intent_config import AideConfig

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DiscoveredExecutor:
    """Descriptor for a CLI executor that can be auto-discovered."""

    name: str
    provider_type: str
    default_model: str
    probe: Callable[[], bool]
    auth_probe: Callable[[], str]


@dataclass
class DiscoveryResult:
    """Discovery outcome for a single executor: presence + auth status."""

    executor: DiscoveredExecutor
    auth_status: str = ""
    api_key: str = ""
    base_url: str = ""
    model: str = ""

    @property
    def name(self) -> str:
        return self.executor.name

    @property
    def provider_type(self) -> str:
        return self.executor.provider_type

    @property
    def default_model(self) -> str:
        return self.model or self.executor.default_model

    @property
    def auth_ok(self) -> bool:
        return self.auth_status == "ok"


# ── Auth probes ──────────────────────────────────────────────────────


def _claude_code_auth() -> str:
    """Check if Claude Code has valid OAuth credentials."""
    cred_path = Path.home() / ".claude" / ".credentials.json"
    if not cred_path.exists():
        return "no credentials (run `claude` to login)"
    try:
        data = json.loads(cred_path.read_text(encoding="utf-8"))
        oauth = data.get("claudeAiOauth") or data.get("claude_ai_oauth")
        if oauth and oauth.get("accessToken"):
            return "ok"
        return "credentials incomplete"
    except Exception:
        return "credentials unreadable"


def _codex_auth() -> str:
    """Check if codex has an API key available."""
    if _codex_api_key():
        return "ok"
    return "missing OPENAI_API_KEY"


def _opencode_auth() -> str:
    """OpenCode manages auth via its own server process."""
    return "ok"


def _codex_config() -> dict:
    """Read Codex CLI config.toml when available."""
    config_path = Path.home() / ".codex" / "config.toml"
    if not config_path.exists():
        return {}
    try:
        return tomllib.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        log.debug("Codex config unreadable: %s", config_path, exc_info=True)
        return {}


def _codex_auth_json() -> dict:
    auth_path = Path.home() / ".codex" / "auth.json"
    if not auth_path.exists():
        return {}
    try:
        data = json.loads(auth_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        log.debug("Codex auth unreadable: %s", auth_path, exc_info=True)
        return {}


def _string_value(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _codex_api_key() -> str:
    env_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if env_key:
        return env_key

    auth = _codex_auth_json()
    for key in ("OPENAI_API_KEY", "openai_api_key", "api_key"):
        value = _string_value(auth.get(key))
        if value:
            return value
    return ""


def _codex_model() -> str:
    return _string_value(_codex_config().get("model"))


def _codex_base_url() -> str:
    config = _codex_config()
    provider_id = _string_value(config.get("model_provider"))
    providers = config.get("model_providers")
    if not provider_id or not isinstance(providers, dict):
        return ""
    provider = providers.get(provider_id)
    if not isinstance(provider, dict):
        return ""
    return _string_value(provider.get("base_url"))


# ── Availability probes ──────────────────────────────────────────────


def _claude_code_available() -> bool:
    return (
        importlib.util.find_spec("claude_code_sdk") is not None
        and shutil.which("claude") is not None
    )


def _codex_available() -> bool:
    return shutil.which("codex") is not None


def _opencode_available() -> bool:
    return importlib.util.find_spec("opencode_ai") is not None


def _aiscan_available() -> bool:
    return shutil.which("aiscan") is not None


_CLI_EXECUTORS: tuple[DiscoveredExecutor, ...] = (
    DiscoveredExecutor(
        name="claude-code",
        provider_type="claude-code",
        default_model="claude-sonnet-4-20250514",
        probe=lambda: _claude_code_available(),
        auth_probe=lambda: _claude_code_auth(),
    ),
    DiscoveredExecutor(
        name="codex",
        provider_type="codex",
        default_model="gpt-5.4",
        probe=lambda: _codex_available(),
        auth_probe=lambda: _codex_auth(),
    ),
    DiscoveredExecutor(
        name="opencode",
        provider_type="opencode",
        default_model="claude-sonnet-4-20250514",
        probe=lambda: _opencode_available(),
        auth_probe=lambda: _opencode_auth(),
    ),
    DiscoveredExecutor(
        name="aiscan",
        provider_type="aiscan",
        default_model="",
        probe=lambda: _aiscan_available(),
        auth_probe=lambda: "ok",
    ),
)

CLI_EXECUTOR_NAMES: frozenset[str] = frozenset(ex.name for ex in _CLI_EXECUTORS)


def discover_cli_executors() -> list[DiscoveryResult]:
    """Return CLI executors whose prerequisites are present on this system."""
    found: list[DiscoveryResult] = []
    for ex in _CLI_EXECUTORS:
        try:
            if ex.probe():
                auth = "unknown"
                try:
                    auth = ex.auth_probe()
                except Exception:
                    log.debug("Auth probe failed for %s", ex.name, exc_info=True)
                result = DiscoveryResult(executor=ex, auth_status=auth)
                if auth == "ok" and ex.name == "codex":
                    key = _codex_api_key()
                    if key:
                        result.api_key = key
                    result.base_url = _codex_base_url()
                    result.model = _codex_model()
                found.append(result)
        except Exception:
            log.debug("Probe failed for %s", ex.name, exc_info=True)
    return found


def _auto_provider_key(executor_name: str) -> str:
    return f"_auto_{executor_name}"


def _alias_executor_name(name: str) -> str:
    return f"{name}-current"


def _provider_matches_discovery(provider: object, result: DiscoveryResult) -> bool:
    provider_type = getattr(provider, "provider", "")
    model = getattr(provider, "model", "")
    base_url = getattr(provider, "base_url", "")
    if provider_type != result.provider_type:
        return False
    if result.default_model and model != result.default_model:
        return False
    if result.base_url and base_url != result.base_url:
        return False
    return True


def _already_registered_executor(config: AideConfig, result: DiscoveryResult) -> str:
    for name in (result.name, _alias_executor_name(result.name)):
        executor = config.executors.get(name)
        if executor is None:
            continue
        provider = config.providers.get(executor.provider)
        if provider is not None and _provider_matches_discovery(provider, result):
            return name
    return ""


def _discovered_executor_name(
    config: AideConfig,
    result: DiscoveryResult,
    *,
    register_aliases: bool,
) -> str:
    registered = _already_registered_executor(config, result)
    if registered:
        return ""
    if result.name not in config.executors:
        return result.name
    if not register_aliases:
        log.debug("Skipping auto-discovery for %s: already configured", result.name)
        return ""
    alias = _alias_executor_name(result.name)
    if alias in config.executors:
        log.debug("Skipping auto-discovery alias for %s: %s already configured", result.name, alias)
        return ""
    return alias


def enrich_config_with_discovered_executors(
    config: AideConfig,
    *,
    register_aliases: bool = False,
) -> list[str]:
    """Inject auto-discovered CLI executors into *config* (mutates in place).

    Skips any executor whose name already exists in ``config.executors``
    (explicit user config always wins).  When ``register_aliases`` is true,
    discovered tools whose canonical name is already user-configured are added
    under a stable ``*-current`` alias instead.
    """
    from intent_config.manager import ExecutorConfig, ProviderConfig

    registered: list[str] = []
    for result in discover_cli_executors():
        executor_name = _discovered_executor_name(
            config,
            result,
            register_aliases=register_aliases,
        )
        if not executor_name:
            continue

        provider_key = _auto_provider_key(executor_name)
        if provider_key not in config.providers:
            provider = ProviderConfig(
                provider=result.provider_type,
                model=result.default_model,
            )
            if result.api_key:
                provider.api_key = result.api_key
            if result.base_url:
                provider.base_url = result.base_url
            config.providers[provider_key] = provider

        config.executors[executor_name] = ExecutorConfig(provider=provider_key)
        registered.append(executor_name)
        log.debug("Auto-discovered executor: %s (provider=%s, auth=%s)",
                  executor_name, provider_key, result.auth_status)
    return registered
