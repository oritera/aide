"""
配置管理器

负责加载、验证和管理 Aide 全局配置
"""

from __future__ import annotations

import httpx
import logging
import socket
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
from typing import Generic, TypeGuard, TypeVar
import yaml
from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator
from openai import AsyncOpenAI
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.openai import OpenAIProvider
from intent_core.models.types import JsonObject
from intent_config.paths import (
    AIDE_CONFIG_FILENAME,
    AIDE_DEFAULT_DATA_ROOT,
    AIDE_DEFAULT_WORKSPACE_ROOT,
    AIDE_HOME_DIR,
    AIDE_WORKSPACE_DIRNAME,
)

log = logging.getLogger(__name__)

# Per-phase timeouts chosen to detect dead LLM connections in bounded time:
# - connect: 30s (public LLM endpoints can take longer than local proxy paths
#                 to finish DNS/TCP/TLS in restricted networks)
# - read:   120s (any single streaming chunk must arrive within this; if the
#                 upstream or intermediate proxy silently half-closes, ReadTimeout
#                 fires here and the SDK's retry logic kicks in instead of hanging
#                 on aiter_raw() indefinitely)
# - write:   60s (large prompts upload in seconds under normal conditions)
# - pool:    30s (waiting to get a connection from the pool)
LLM_CONNECT_TIMEOUT_SECONDS = 30.0
LLM_READ_TIMEOUT_SECONDS = 120.0
LLM_WRITE_TIMEOUT_SECONDS = 60.0
LLM_POOL_TIMEOUT_SECONDS = 30.0
LLM_HTTP_TIMEOUT = httpx.Timeout(
    LLM_READ_TIMEOUT_SECONDS,
    connect=LLM_CONNECT_TIMEOUT_SECONDS,
    read=LLM_READ_TIMEOUT_SECONDS,
    write=LLM_WRITE_TIMEOUT_SECONDS,
    pool=LLM_POOL_TIMEOUT_SECONDS,
)


def _keepalive_socket_options() -> list[tuple[int, int, int]]:
    # Enable TCP keepalive so the kernel probes silently half-closed connections
    # instead of relying purely on application-level read timeouts. This is the
    # belt-and-suspenders companion to LLM_READ_TIMEOUT_SECONDS: the read timeout
    # fires for "no bytes in N seconds"; keepalive fires for "TCP ACKs stop
    # coming back". Together they keep the LLM call from hanging on a zombie
    # socket through an intermediate proxy.
    options: list[tuple[int, int, int]] = [
        (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
    ]
    return options


def _sdk_http_client(*, timeout: httpx.Timeout | float) -> httpx.AsyncClient:
    """Create SDK HTTP clients without inheriting host proxy env vars."""
    transport = httpx.AsyncHTTPTransport(
        retries=0,
        socket_options=_keepalive_socket_options(),
    )
    return httpx.AsyncClient(
        timeout=timeout,
        trust_env=False,
        transport=transport,
    )


class ProviderConfig(BaseModel):
    """通用 Provider 配置"""

    provider: str = "openai"
    model: str = "gpt-5.1-all"
    api_key: str = ""
    base_url: str = ""
    max_retries: int = 10

    def resolved_provider(self) -> str:
        provider = self.provider.strip().lower()
        if provider in {"", "auto"}:
            return "anthropic" if self.model.startswith("claude") else "openai"
        if provider in {"anthropic", "claude"}:
            return "anthropic"
        return provider

    def create_model(self) -> Model:
        provider = self.resolved_provider()
        http_client = _sdk_http_client(timeout=LLM_HTTP_TIMEOUT)
        if provider == "anthropic":
            from anthropic import AsyncAnthropic
            from pydantic_ai.models.anthropic import AnthropicModel
            from pydantic_ai.providers.anthropic import AnthropicProvider

            client = AsyncAnthropic(
                api_key=self.api_key or None,
                base_url=self.base_url or None,
                timeout=LLM_HTTP_TIMEOUT,
                max_retries=self.max_retries,
                http_client=http_client,
            )
            return AnthropicModel(
                model_name=self.model,
                provider=AnthropicProvider(anthropic_client=client),
            )
        if provider == "openai":
            client = AsyncOpenAI(
                api_key=self.api_key or None,
                base_url=self.base_url or None,
                timeout=LLM_HTTP_TIMEOUT,
                max_retries=self.max_retries,
                default_headers={"User-Agent": "codex/1.0"},
                http_client=http_client,
            )
            openai_provider = OpenAIProvider(openai_client=client)
            return OpenAIChatModel(
                model_name=self.model,
                provider=openai_provider,
                profile=self._openai_model_profile(
                    openai_provider.model_profile(self.model)
                ),
            )
        raise ValueError(f"Unsupported provider: {self.provider}")

    def _openai_model_profile(
        self, base_profile: object | None
    ) -> OpenAIModelProfile | None:
        if not self._requires_prompted_structured_output():
            return None
        return OpenAIModelProfile(
            default_structured_output_mode="prompted",
            openai_chat_thinking_field="reasoning_content",
            openai_chat_send_back_thinking_parts="field",
            openai_supports_tool_choice_required=False,
        ).update(base_profile)

    def _requires_prompted_structured_output(self) -> bool:
        model = self.model.strip().lower()
        base_url = self.base_url.strip().lower()
        return "deepseek" in model or "deepseek" in base_url


class ExecutorConfig(BaseModel):
    """Named executor entry that references a provider and optional overrides."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str = ""
    reasoning_effort: str = ""


class ProviderMapConfig(RootModel[dict[str, ProviderConfig]]):
    pass


class ExecutorMapConfig(RootModel[dict[str, ExecutorConfig]]):
    pass


class MemoryConfig(BaseModel):
    min_relevance: float = 0.3
    max_recall_entries: int = 10


class SandboxConfig(BaseModel):
    """Container sandbox configuration."""

    enabled: bool = False
    image: str = "m.daocloud.io/docker.io/library/python:3.12-slim"
    workspace_mount: str = "rw"
    mtp_port: int = 8100
    packages: list[str] = Field(default_factory=list)
    container_prefix: str = "apg-sandbox"
    network_disabled: bool = False
    global_data_root: str = ""
    setup_commands: list[str] = Field(default_factory=list)
    python_bin: str = "python"
    pip_install_prefix: str = "pip install --no-cache-dir"


class GatewayConfig(BaseModel):
    """Gateway server configuration."""

    host: str = "0.0.0.0"
    port: int = 8000


class RegistryConfig(BaseModel):
    """Skill registry configuration."""

    clawhub_url: str = ""
    clawhub_token: str = ""
    git_repo: str = ""


class PromptDumpConfig(BaseModel):
    """Prompt dump debug configuration."""

    dir: str = ""
    run_label: str = "run"


class TaskPoolConfig(BaseModel):
    """Workspace task pool configuration."""

    max_concurrent: int = 5


class IOAConfig(BaseModel):
    """Internet-of-Agent transport configuration."""

    base_url: str = "http://127.0.0.1:19100"
    auto_start: bool = True
    command: str = "ioa"
    startup_timeout: float = 10.0
    access_key: str = ""
    token: str = ""
    listen: bool = False
    listen_interval: float = 3.0


class ClawConfig(BaseModel):
    """Grouped claw subsystem configuration."""

    data_root: str = AIDE_DEFAULT_DATA_ROOT
    workspace: str = AIDE_DEFAULT_WORKSPACE_ROOT
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    memory_window: int = 50
    max_history: int = 40
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    tool_namespaces: list[str] | None = None
    gateway: GatewayConfig = Field(default_factory=GatewayConfig)
    task_pool: TaskPoolConfig = Field(default_factory=TaskPoolConfig)
    ioa: IOAConfig = Field(default_factory=IOAConfig)
    channels: list[JsonObject] = Field(default_factory=list)
    registry: RegistryConfig = Field(default_factory=RegistryConfig)
    prompt_dump: PromptDumpConfig = Field(default_factory=PromptDumpConfig)
    integrations: dict[str, JsonObject] = Field(default_factory=dict)
    github: bool = True
    cli_tools: list[str] = Field(
        default_factory=list,
        description="CLI binary names to discover in workspace venvs and add to PATH.",
    )
    auto_discover_executors: bool = True


_EXECUTOR_FORBIDDEN_FIELDS = frozenset(
    {
        "api_key",
        "base_url",
        "max_retries",
    }
)


def set_dotted_value(
    target: dict[str, object],
    dotted_path: str,
    value: object,
) -> None:
    """Set a value in a nested dict, creating intermediate dicts as needed."""
    parts = [part for part in dotted_path.split(".") if part]
    if not parts:
        raise ValueError("dotted_path must not be empty")

    cursor = target
    for part in parts[:-1]:
        current = cursor.get(part)
        if _is_object_dict(current):
            cursor = current
            continue
        next_level: dict[str, object] = {}
        cursor[part] = next_level
        cursor = next_level
    cursor[parts[-1]] = value


def _is_object_dict(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _default_providers() -> dict[str, ProviderConfig]:
    return {"default": ProviderConfig()}


class AideConfig(BaseModel):
    """Aide 全局配置"""

    model_config = ConfigDict(extra="forbid")

    providers: dict[str, ProviderConfig] = Field(default_factory=_default_providers)
    executors: dict[str, ExecutorConfig] = Field(default_factory=dict)
    claw: ClawConfig = Field(default_factory=ClawConfig)

    @model_validator(mode="before")
    @classmethod
    def _reject_legacy_shape(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        if "provider" in data:
            raise ValueError(
                "Top-level 'provider' is no longer supported. "
                "Define providers.default instead."
            )
        executors = data.get("executors")
        if isinstance(executors, dict):
            for executor_name, raw_executor in executors.items():
                if not isinstance(raw_executor, dict):
                    continue
                forbidden = sorted(
                    key for key in _EXECUTOR_FORBIDDEN_FIELDS if key in raw_executor
                )
                if forbidden:
                    raise ValueError(
                        "Executor "
                        f"{executor_name!r} may not define {', '.join(forbidden)}. "
                        "Move connection settings into providers.<name> and let "
                        f"executors.{executor_name}.provider reference that provider."
                    )
        return data

    @model_validator(mode="after")
    def _validate_provider_refs(self) -> "AideConfig":
        if "default" not in self.providers:
            raise ValueError("Config must define providers.default.")
        for executor_name, executor in self.executors.items():
            provider_name = executor.provider.strip()
            if not provider_name:
                raise ValueError(
                    f"Executor {executor_name!r} must set a non-empty provider reference."
                )
            if provider_name not in self.providers:
                raise ValueError(
                    f"Executor {executor_name!r} references unknown provider "
                    f"{provider_name!r}. Define providers.{provider_name} first."
                )
        return self


_ENV_OVERRIDES: dict[str, str] = {
    # Provider
    "AIDE_PROVIDER": "providers.default.provider",
    "AIDE_MODEL": "providers.default.model",
    "AIDE_API_KEY": "providers.default.api_key",
    "AIDE_BASE_URL": "providers.default.base_url",
    "AIDE_MAX_RETRIES": "providers.default.max_retries",
    # Registry
    "CLAWHUB_URL": "claw.registry.clawhub_url",
    "CLAWHUB_TOKEN": "claw.registry.clawhub_token",
    "SKILL_REGISTRY_GIT": "claw.registry.git_repo",
    # Debug / observability
    "AIDE_PROMPT_DUMP_DIR": "claw.prompt_dump.dir",
    "AIDE_PROMPT_DUMP_RUN_LABEL": "claw.prompt_dump.run_label",
    "AIDE_TASK_POOL_MAX_CONCURRENT": "claw.task_pool.max_concurrent",
    # Executor discovery
    "AIDE_AUTO_DISCOVER_EXECUTORS": "claw.auto_discover_executors",
    # Docker deployment
    "AIDE_DATA_ROOT": "claw.data_root",
    "AIDE_SANDBOX_ENABLED": "claw.sandbox.enabled",
}

# Fields that must be coerced from string env values to their target type.
_ENV_BOOL_FIELDS: set[str] = {"claw.sandbox.enabled", "claw.auto_discover_executors"}
_ENV_INT_FIELDS: set[str] = {
    "providers.default.max_retries",
    "claw.task_pool.max_concurrent",
}


def _is_placeholder_secret(value: str) -> bool:
    """Ignore common placeholder secrets from inherited shell environments."""
    normalized = value.strip().lower()
    if not normalized:
        return False
    if normalized in {
        "your-api-key",
        "your-api-key-here",
        "you-api-key-here",
        "your-openai-api-key",
        "your-openai-api-key-here",
        "replace-me",
        "changeme",
    }:
        return True
    return (
        normalized.startswith("your-")
        and normalized.endswith("-here")
        and "api-key" in normalized
    )


def _apply_env_overrides(config: AideConfig) -> None:
    """Apply environment variable overrides to the loaded config.

    Mapping / host apps should write their canonical config to aide.yaml and
    use this single env layer for last-mile startup overrides.
    """
    for env_key, config_path in _ENV_OVERRIDES.items():
        value = os.environ.get(env_key)
        if not value:
            continue
        if env_key == "AIDE_API_KEY" and _is_placeholder_secret(value):
            continue
        # Coerce string env values to the target field type.
        coerced: object = value
        if config_path in _ENV_BOOL_FIELDS:
            coerced = value.strip().lower() not in ("0", "false", "no", "off", "")
        elif config_path in _ENV_INT_FIELDS:
            try:
                coerced = int(value)
            except ValueError:
                continue
        parts = config_path.split(".")
        obj: object = config
        for part in parts[:-1]:
            obj = obj[part] if isinstance(obj, dict) else getattr(obj, part)
        if isinstance(obj, dict):
            obj[parts[-1]] = coerced
        else:
            setattr(obj, parts[-1], coerced)


def _mask(value: str) -> str:
    if not value or len(value) <= 8:
        return "****" if value else ""
    return value[:3] + "****" + value[-4:]


def _is_masked_secret(value: object) -> bool:
    return isinstance(value, str) and "****" in value


def _should_skip_sensitive_patch_value(value: object) -> bool:
    return not value or _is_masked_secret(value)


def _clean_sensitive_patch_value(
    value: object,
    sensitive_keys: frozenset[str],
) -> object:
    if isinstance(value, dict):
        return {
            key: _clean_sensitive_patch_value(item, sensitive_keys)
            for key, item in value.items()
            if not (key in sensitive_keys and _should_skip_sensitive_patch_value(item))
        }
    if isinstance(value, list):
        return [_clean_sensitive_patch_value(item, sensitive_keys) for item in value]
    return value


def _mask_sensitive_values(value: object, sensitive_keys: frozenset[str]) -> object:
    if isinstance(value, dict):
        return {
            key: (
                _mask(item)
                if key in sensitive_keys and isinstance(item, str) and item
                else _mask_sensitive_values(item, sensitive_keys)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_mask_sensitive_values(item, sensitive_keys) for item in value]
    return value


def _apply_partial(section: BaseModel, patch: BaseModel) -> None:
    for key, value in patch.model_dump(exclude_none=True).items():
        setattr(section, key, value)


class ConfigPatchModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProviderPatch(ConfigPatchModel):
    provider: str | None = None
    model: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    max_retries: int | None = None


class ExecutorPatch(ConfigPatchModel):
    provider: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None


class ProviderMapPatch(RootModel[dict[str, ProviderPatch]]):
    pass


class ExecutorMapPatch(RootModel[dict[str, ExecutorPatch]]):
    pass


class ClawPatch(ConfigPatchModel):
    data_root: str | None = None
    workspace: str | None = None
    memory_window: int | None = None
    max_history: int | None = None
    tool_namespaces: list[str] | None = None
    channels: list[JsonObject] | None = None
    integrations: dict[str, JsonObject] | None = None
    github: bool | None = None
    cli_tools: list[str] | None = None
    auto_discover_executors: bool | None = None


class SandboxPatch(ConfigPatchModel):
    enabled: bool | None = None
    image: str | None = None
    workspace_mount: str | None = None
    mtp_port: int | None = None
    packages: list[str] | None = None
    container_prefix: str | None = None
    network_disabled: bool | None = None
    global_data_root: str | None = None


class GatewayPatch(ConfigPatchModel):
    host: str | None = None
    port: int | None = None


class RegistryPatch(ConfigPatchModel):
    clawhub_url: str | None = None
    clawhub_token: str | None = None
    git_repo: str | None = None


class PromptDumpPatch(ConfigPatchModel):
    dir: str | None = None
    run_label: str | None = None


class TaskPoolPatch(ConfigPatchModel):
    max_concurrent: int | None = None


class IOAPatch(ConfigPatchModel):
    base_url: str | None = None
    auto_start: bool | None = None
    command: str | None = None
    startup_timeout: float | None = None
    access_key: str | None = None
    token: str | None = None


class MemoryPatch(ConfigPatchModel):
    min_relevance: float | None = None
    max_recall_entries: int | None = None


SectionModelT = TypeVar("SectionModelT", bound=BaseModel)
PatchModelT = TypeVar("PatchModelT", bound=BaseModel)


class ConfigOwner(BaseModel):
    """Which MTP toolset owns this config section."""

    namespace: str
    toolset: str


class ConfigSectionSpec(Generic[SectionModelT, PatchModelT]):
    def __init__(
        self,
        *,
        path: str,
        read: Callable[[AideConfig], SectionModelT],
        apply: Callable[[AideConfig, PatchModelT], None],
        patch_model: type[PatchModelT],
        sensitive_keys: frozenset[str] = frozenset(),
        owner: ConfigOwner | None = None,
    ) -> None:
        self.path = path
        self.read = read
        self.apply = apply
        self.patch_model = patch_model
        self.sensitive_keys = sensitive_keys
        self.owner = owner


def _providers_section(config: AideConfig) -> ProviderMapConfig:
    return ProviderMapConfig(config.providers)


def _executors_section(config: AideConfig) -> ExecutorMapConfig:
    return ExecutorMapConfig(config.executors)


def _claw_section(config: AideConfig) -> ClawConfig:
    return config.claw


def _sandbox_section(config: AideConfig) -> SandboxConfig:
    return config.claw.sandbox


def _gateway_section(config: AideConfig) -> GatewayConfig:
    return config.claw.gateway


def _registry_section(config: AideConfig) -> RegistryConfig:
    return config.claw.registry


def _prompt_dump_section(config: AideConfig) -> PromptDumpConfig:
    return config.claw.prompt_dump


def _task_pool_section(config: AideConfig) -> TaskPoolConfig:
    return config.claw.task_pool


def _ioa_section(config: AideConfig) -> IOAConfig:
    return config.claw.ioa


def _memory_section(config: AideConfig) -> MemoryConfig:
    return config.claw.memory


def _apply_providers_patch(config: AideConfig, patch: ProviderMapPatch) -> None:
    for provider_name, provider_patch in patch.root.items():
        name = provider_name.strip()
        if not name:
            raise ValueError("Provider name must not be empty.")
        updates = provider_patch.model_dump(exclude_none=True)
        if _is_masked_secret(updates.get("api_key")):
            updates.pop("api_key", None)
        current = config.providers.get(name, ProviderConfig())
        config.providers[name] = ProviderConfig.model_validate(
            {
                **current.model_dump(mode="python"),
                **updates,
            }
        )


def _apply_executors_patch(config: AideConfig, patch: ExecutorMapPatch) -> None:
    for executor_name, executor_patch in patch.root.items():
        name = executor_name.strip()
        if not name:
            raise ValueError("Executor name must not be empty.")
        updates = executor_patch.model_dump(exclude_none=True)
        current = config.executors.get(name)
        if current is None:
            if not updates.get("provider"):
                raise ValueError(f"New executor {name!r} must define provider.")
            config.executors[name] = ExecutorConfig.model_validate(updates)
        else:
            config.executors[name] = ExecutorConfig.model_validate(
                {
                    **current.model_dump(mode="python"),
                    **updates,
                }
            )


def _apply_claw_patch(config: AideConfig, patch: ClawPatch) -> None:
    _apply_partial(config.claw, patch)


def _apply_sandbox_patch(config: AideConfig, patch: SandboxPatch) -> None:
    _apply_partial(config.claw.sandbox, patch)


def _apply_gateway_patch(config: AideConfig, patch: GatewayPatch) -> None:
    _apply_partial(config.claw.gateway, patch)


def _apply_registry_patch(config: AideConfig, patch: RegistryPatch) -> None:
    _apply_partial(config.claw.registry, patch)


def _apply_prompt_dump_patch(config: AideConfig, patch: PromptDumpPatch) -> None:
    _apply_partial(config.claw.prompt_dump, patch)


def _apply_task_pool_patch(config: AideConfig, patch: TaskPoolPatch) -> None:
    _apply_partial(config.claw.task_pool, patch)


def _apply_ioa_patch(config: AideConfig, patch: IOAPatch) -> None:
    _apply_partial(config.claw.ioa, patch)


def _apply_memory_patch(config: AideConfig, patch: MemoryPatch) -> None:
    _apply_partial(config.claw.memory, patch)


_ACTIVE_RUNTIME_CONFIG: ContextVar[AideConfig | None] = ContextVar(
    "intent_config_active_runtime_config",
    default=None,
)


_BUILTIN_SECTION_SPECS: dict[str, ConfigSectionSpec[BaseModel, BaseModel]] = {
    "executors": ConfigSectionSpec(
        path="executors",
        read=_executors_section,
        apply=_apply_executors_patch,
        patch_model=ExecutorMapPatch,
    ),
    "providers": ConfigSectionSpec(
        path="providers",
        read=_providers_section,
        apply=_apply_providers_patch,
        patch_model=ProviderMapPatch,
        sensitive_keys=frozenset({"api_key"}),
    ),
    "claw": ConfigSectionSpec(
        path="claw",
        read=_claw_section,
        apply=_apply_claw_patch,
        patch_model=ClawPatch,
    ),
    "sandbox": ConfigSectionSpec(
        path="claw.sandbox",
        read=_sandbox_section,
        apply=_apply_sandbox_patch,
        patch_model=SandboxPatch,
    ),
    "gateway": ConfigSectionSpec(
        path="claw.gateway",
        read=_gateway_section,
        apply=_apply_gateway_patch,
        patch_model=GatewayPatch,
    ),
    "registry": ConfigSectionSpec(
        path="claw.registry",
        read=_registry_section,
        apply=_apply_registry_patch,
        patch_model=RegistryPatch,
        sensitive_keys=frozenset({"clawhub_token"}),
    ),
    "prompt_dump": ConfigSectionSpec(
        path="claw.prompt_dump",
        read=_prompt_dump_section,
        apply=_apply_prompt_dump_patch,
        patch_model=PromptDumpPatch,
    ),
    "task_pool": ConfigSectionSpec(
        path="claw.task_pool",
        read=_task_pool_section,
        apply=_apply_task_pool_patch,
        patch_model=TaskPoolPatch,
    ),
    "ioa": ConfigSectionSpec(
        path="claw.ioa",
        read=_ioa_section,
        apply=_apply_ioa_patch,
        patch_model=IOAPatch,
        sensitive_keys=frozenset({"access_key", "token"}),
    ),
    "memory": ConfigSectionSpec(
        path="claw.memory",
        read=_memory_section,
        apply=_apply_memory_patch,
        patch_model=MemoryPatch,
    ),
}


def get_builtin_section_spec(
    name: str,
) -> ConfigSectionSpec[BaseModel, BaseModel] | None:
    """Return the shared built-in section spec without touching singleton state."""
    return _BUILTIN_SECTION_SPECS.get(name)


def read_config_group(
    config: AideConfig,
    name: str,
    *,
    mask_secrets: bool = False,
) -> dict[str, object] | None:
    """Read a config group from an explicit config object."""
    spec = get_builtin_section_spec(name)
    if spec is None:
        return None
    data = spec.read(config).model_dump(mode="python")
    if not mask_secrets:
        return data
    return _mask_sensitive_values(data, spec.sensitive_keys)  # type: ignore[return-value]


def patch_config_group(
    config: AideConfig,
    name: str,
    updates: dict[str, object],
) -> tuple[AideConfig, dict[str, object]]:
    """Apply one shared section patch to an explicit config object."""
    spec = get_builtin_section_spec(name)
    if spec is None:
        raise ValueError(f"Unknown config group: {name}")

    cleaned: dict[str, object] = {}
    for key, value in updates.items():
        if key in spec.sensitive_keys:
            if _should_skip_sensitive_patch_value(value):
                continue
        cleaned[key] = _clean_sensitive_patch_value(value, spec.sensitive_keys)

    if not cleaned:
        return config, cleaned

    patch = spec.patch_model.model_validate(cleaned)
    new_config = config.model_copy(deep=True)
    spec.apply(new_config, patch)
    new_config = AideConfig.model_validate(new_config.model_dump(mode="python"))
    return new_config, cleaned


class ConfigManager:
    """配置管理器"""

    _instance: ConfigManager | None = None
    _config: AideConfig | None = None
    _config_path: Path | None = None
    _model: Model | None = None

    def __new__(cls):
        """单例模式"""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        """初始化配置管理器"""
        if not hasattr(self, "_section_specs"):
            self._section_specs: dict[str, ConfigSectionSpec[BaseModel, BaseModel]] = (
                dict(_BUILTIN_SECTION_SPECS)
            )
        if self._config is None:
            self._config = self.load_config()

    @staticmethod
    def find_config_file() -> Path | None:
        """Find aide.yaml with git-like workspace-aware discovery.

        Search order:
        0. AIDE_CONFIG_FILE env var (explicit override, used by spawned workers)
        1. CWD/aide.yaml
        2. CWD/.aide/aide.yaml
        3. Workspace-local: walk up from CWD to find .aide/,
           then check {workspace_root}/aide.yaml and
           {workspace_root}/.aide/aide.yaml
        4. ~/.aide/aide.yaml
        """
        env_override = os.environ.get("AIDE_CONFIG_FILE")
        if env_override:
            p = Path(env_override).expanduser().resolve()
            if p.exists():
                return p

        search_paths: list[Path] = [
            Path.cwd() / AIDE_CONFIG_FILENAME,
            Path.cwd() / AIDE_WORKSPACE_DIRNAME / AIDE_CONFIG_FILENAME,
        ]

        # Walk up from CWD to find workspace-local .aide/ (like git finds .git/).
        # The global ~/.aide directory is not a workspace marker.
        global_config_dirs = {
            AIDE_HOME_DIR.expanduser().resolve(),
            (Path.home() / AIDE_WORKSPACE_DIRNAME).resolve(),
        }
        current = Path.cwd().resolve()
        for _ in range(50):
            workspace_dir = current / AIDE_WORKSPACE_DIRNAME
            if (
                workspace_dir.is_dir()
                and workspace_dir.resolve() not in global_config_dirs
            ):
                search_paths.append(current / AIDE_CONFIG_FILENAME)
                search_paths.append(workspace_dir / AIDE_CONFIG_FILENAME)
                break
            parent = current.parent
            if parent == current:
                break
            current = parent

        search_paths.append(AIDE_HOME_DIR / AIDE_CONFIG_FILENAME)

        for path in search_paths:
            if path.exists():
                return path

        return None

    def _persist_discovered_executor_entries(
        self,
        config: AideConfig,
        registered: list[str],
        *,
        config_path: Path | None,
    ) -> None:
        """Persist only newly auto-discovered executor/provider entries."""
        if not registered:
            return

        target_path = config_path or (AIDE_HOME_DIR / AIDE_CONFIG_FILENAME)
        target_path = target_path.expanduser().resolve()
        if not target_path.exists():
            self.save_config(config, config_path=target_path, allow_missing=True)
            return

        with open(target_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        if not isinstance(raw, dict):
            raw = {}

        providers = raw.get("providers")
        if not isinstance(providers, dict):
            providers = {}
            raw["providers"] = providers

        executors = raw.get("executors")
        if not isinstance(executors, dict):
            executors = {}
            raw["executors"] = executors

        for name in registered:
            executor = config.executors.get(name)
            if executor is None:
                continue
            provider = config.providers.get(executor.provider)
            if provider is not None:
                providers[executor.provider] = provider.model_dump(mode="python")
            executors[name] = executor.model_dump(mode="python")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        with open(target_path, "w", encoding="utf-8") as f:
            yaml.dump(
                raw, f, default_flow_style=False, allow_unicode=True, sort_keys=False
            )
        self._config_path = target_path

    def load_config(self, config_path: Path | None = None) -> AideConfig:
        """
        加载配置文件

        Args:
            config_path: 配置文件路径，如果为None则自动查找

        Returns:
            Aide 配置对象
        """
        if config_path is None:
            config_path = self.find_config_file()
        elif config_path.exists():
            config_path = config_path.resolve()

        if config_path is None or not config_path.exists():
            # 使用默认配置
            config = AideConfig()
            self._config_path = None
        else:
            # 从文件加载
            with open(config_path, "r", encoding="utf-8") as f:
                config_dict = yaml.safe_load(f) or {}

            # 验证并创建配置对象
            config = AideConfig(**config_dict)
            self._config_path = config_path

        _apply_env_overrides(config)

        if config.claw.auto_discover_executors:
            from intent_core.executor.discovery import (
                enrich_config_with_discovered_executors,
            )

            registered = enrich_config_with_discovered_executors(
                config,
                register_aliases=True,
            )
            if registered:
                try:
                    self._persist_discovered_executor_entries(
                        config,
                        registered,
                        config_path=config_path,
                    )
                except Exception:
                    log.warning(
                        "Failed to persist auto-discovered executors: %s",
                        ", ".join(registered),
                        exc_info=True,
                    )

        return config

    @property
    def config(self) -> AideConfig:
        """获取配置对象"""
        override = _ACTIVE_RUNTIME_CONFIG.get()
        if override is not None:
            return override
        if self._config is None:
            self._config = self.load_config()
        return self._config

    @property
    def default_config(self) -> AideConfig:
        """Return the process-global config without scoped runtime overrides."""
        if self._config is None:
            self._config = self.load_config()
        return self._config

    @property
    def config_path(self) -> Path | None:
        return self._config_path

    @property
    def model(self) -> Model:
        """
        获取 AI Model 实例

        Returns:
            Model 实例（抽象类型）
        """
        if _ACTIVE_RUNTIME_CONFIG.get() is not None:
            return self.config.providers["default"].create_model()
        if self._model is None:
            self._model = self.config.providers["default"].create_model()
        return self._model

    def reload(self, config_path: Path | None = None) -> AideConfig:
        """
        重新加载配置

        Args:
            config_path: 配置文件路径

        Returns:
            新的配置对象
        """
        self._config = self.load_config(config_path)
        self._model = None  # 清除缓存的 model 实例
        return self._config

    def set_runtime_config(
        self,
        config: AideConfig,
        *,
        config_path: Path | None = None,
    ) -> AideConfig:
        """Replace the live config without reloading from disk.

        The host application may build AideConfig programmatically from its
        own settings, so API surfaces that read via ``config_manager`` must be
        synchronized with the runtime config to avoid stale / inconsistent responses.
        """
        self._config = config
        if config_path is not None:
            self._config_path = config_path.expanduser().resolve()
        self._model = None
        return self._config

    def get_runtime_config(self) -> AideConfig | None:
        """Return the scoped runtime override if one is active."""
        return _ACTIVE_RUNTIME_CONFIG.get()

    @contextmanager
    def runtime_config_scope(self, config: AideConfig) -> Iterator[AideConfig]:
        """Temporarily override the active config for the current context."""
        token = _ACTIVE_RUNTIME_CONFIG.set(config)
        try:
            yield config
        finally:
            _ACTIVE_RUNTIME_CONFIG.reset(token)

    def list_sections(self) -> list[str]:
        return sorted(self._section_specs.keys())

    def register_section(
        self,
        name: str,
        spec: ConfigSectionSpec[BaseModel, BaseModel],
    ) -> None:
        self._section_specs[name] = spec

    def get_section_spec(
        self, name: str
    ) -> ConfigSectionSpec[BaseModel, BaseModel] | None:
        return self._section_specs.get(name)

    def read_group(
        self, name: str, *, mask_secrets: bool = False
    ) -> dict[str, object] | None:
        custom_spec = self.get_section_spec(name)
        builtin_spec = get_builtin_section_spec(name)
        if custom_spec is builtin_spec:
            return read_config_group(self.config, name, mask_secrets=mask_secrets)
        if custom_spec is None:
            return None
        data = custom_spec.read(self.config).model_dump(mode="python")
        if not mask_secrets:
            return data
        for key in custom_spec.sensitive_keys:
            value = data.get(key)
            if isinstance(value, str) and value:
                data[key] = _mask(value)
        return data

    def patch_group(
        self,
        name: str,
        updates: dict[str, object],
        *,
        persist: bool = True,
        allow_missing_file: bool = True,
    ) -> AideConfig:
        spec = self.get_section_spec(name)
        if spec is None:
            raise ValueError(f"Unknown config group: {name}")
        builtin_spec = get_builtin_section_spec(name)
        if spec is builtin_spec:
            new_config, cleaned = patch_config_group(self.default_config, name, updates)
        else:
            cleaned: dict[str, object] = {}
            for key, value in updates.items():
                if key in spec.sensitive_keys:
                    if _should_skip_sensitive_patch_value(value):
                        continue
                cleaned[key] = _clean_sensitive_patch_value(
                    value,
                    spec.sensitive_keys,
                )

            if not cleaned:
                return self.default_config

            patch = spec.patch_model.model_validate(cleaned)
            new_config = self.default_config.model_copy(deep=True)
            spec.apply(new_config, patch)
            new_config = AideConfig.model_validate(new_config.model_dump(mode="python"))

        if not cleaned:
            return self.default_config
        if persist:
            config_file = self._config_path or self.find_config_file()
            if config_file is not None:
                if spec.path in {"executors", "providers"}:
                    persisted_config = self.save_config(new_config)
                    self.set_runtime_config(persisted_config)
                    return persisted_config
                persisted_config = self.save(spec.path, cleaned)
                self.set_runtime_config(persisted_config)
                return persisted_config
            if not allow_missing_file:
                raise ValueError(f"No {AIDE_CONFIG_FILENAME} found")
        self.set_runtime_config(new_config)
        return new_config

    def save_config(
        self,
        config: AideConfig,
        *,
        config_path: Path | None = None,
        allow_missing: bool = False,
    ) -> AideConfig:
        target_path = config_path or self._config_path or self.find_config_file()
        if target_path is None:
            if allow_missing:
                return config
            raise ValueError(f"No {AIDE_CONFIG_FILENAME} found")

        target_path = target_path.resolve()
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with open(target_path, "w", encoding="utf-8") as f:
            yaml.dump(
                config.model_dump(mode="python"),
                f,
                default_flow_style=False,
                allow_unicode=True,
                sort_keys=False,
            )
        self._config_path = target_path
        return config

    def save(self, dotted_path: str, updates: dict[str, object]) -> AideConfig:
        """Merge *updates* into a nested section of aide.yaml and reload.

        Args:
            dotted_path: Dot-separated path to the target section
                         (e.g. ``"providers"``, ``"claw.sandbox"``).
            updates: Field-name → value pairs to merge into that section.

        Returns:
            The reloaded AideConfig.

        Raises:
            ValueError: If no aide.yaml is found on disk.
        """
        config_file = self._config_path or self.find_config_file()
        if config_file is None:
            raise ValueError(f"No {AIDE_CONFIG_FILENAME} found")

        config_file = config_file.resolve()

        with open(config_file, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

        # Navigate / create the nested dict
        target = raw
        for part in dotted_path.split("."):
            if part not in target or not isinstance(target[part], dict):
                target[part] = {}
            target = target[part]

        target.update(updates)

        with open(config_file, "w", encoding="utf-8") as f:
            yaml.dump(
                raw, f, default_flow_style=False, allow_unicode=True, sort_keys=False
            )

        self._config_path = config_file
        return self.reload(config_file)

    def get(self, key: str, default: object = None) -> object:
        """
        获取配置值（支持点号路径）

        Args:
            key: 配置键，支持点号分隔的路径，如 "provider.api_key"
            default: 默认值

        Returns:
            配置值
        """
        parts = key.split(".")
        value = self.config

        for part in parts:
            try:
                if isinstance(value, dict):
                    value = value[part]
                else:
                    value = getattr(value, part)
            except (AttributeError, KeyError):
                return default

        return value

    def create_example_config(self, output_path: Path) -> None:
        """
        创建示例配置文件

        Args:
            output_path: 输出路径
        """
        template = """\
# aide.yaml — primary configuration source for Aide.
# Environment variables (e.g. AIDE_API_KEY, CLAWHUB_URL) override
# the corresponding values here when set.  See .env.example for the
# full list of supported override variables.

providers:
  default:
    provider: openai
    model: gpt-5.1-all
    api_key: ""
    base_url: ""

executors:
  # codex:
  #   provider: default
  #   model: gpt-5.4
  #   reasoning_effort: high

claw:
  data_root: ~/.aide
  workspace: ~/.aide/workspace
  memory:
    min_relevance: 0.3
    max_recall_entries: 10
  memory_window: 50
  max_history: 40
  sandbox:
    enabled: false
    image: m.daocloud.io/docker.io/library/python:3.12-slim
    workspace_mount: rw
    mtp_port: 8100
    packages: []
    container_prefix: apg-sandbox
    network_disabled: false
    global_data_root: ""
  tool_namespaces: []

  gateway:
    host: "0.0.0.0"
    port: 8000

  task_pool:
    max_concurrent: 5

  ioa:
    base_url: http://127.0.0.1:19100
    auto_start: true
    command: ioa
    startup_timeout: 10
    access_key: ""
    token: ""

  channels: []
  # channels:
  #   - type: telegram
  #     name: telegram
  #     token: ""
  #   - type: dingtalk
  #     name: dingtalk
  #     client_id: ""
  #     client_secret: ""
  #   - type: feishu
  #     name: feishu
  #     app_id: ""
  #     app_secret: ""
  #     encrypt_key: ""
  #     verification_token: ""
  #   - type: github
  #     name: github
  #     token: ""
  #     webhook_secret: ""
  #     repo: ""

  registry:
    clawhub_url: ""
    clawhub_token: ""
    git_repo: ""

  prompt_dump:
    dir: ""
    run_label: run

  integrations: {}
"""
        output_path.write_text(template, encoding="utf-8")


# 全局配置管理器实例
config_manager = ConfigManager()


@contextmanager
def runtime_config_scope(config: AideConfig) -> Iterator[AideConfig]:
    with config_manager.runtime_config_scope(config) as active_config:
        yield active_config


def get_runtime_config() -> AideConfig | None:
    return config_manager.get_runtime_config()
