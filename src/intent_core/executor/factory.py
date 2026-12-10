"""Shared executor factory helpers.

These helpers centralize how config-driven executor selections are resolved
into concrete executor instances across the CLI, runtime, and task overrides.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from intent_config import AideConfig, ProviderConfig

from .base import Executor

if TYPE_CHECKING:
    from intent_core.runtime.event import EventBus


class ResolvedExecutorConfig(BaseModel):
    """Concrete provider selection plus final executor overrides."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = "default"
    provider: ProviderConfig
    reasoning_effort: str = ""


def resolve_provider_config(
    config: AideConfig,
    provider_name: str | None = None,
) -> ProviderConfig:
    """Resolve a named provider into an isolated ProviderConfig copy."""
    name = (provider_name or "default").strip() or "default"
    provider = config.providers.get(name)
    if provider is None:
        available = sorted(config.providers.keys())
        raise ValueError(
            f"Unknown provider {name!r}. Available providers: {', '.join(available)}"
        )
    return provider.model_copy(deep=True)


def resolve_executor_config(
    config: AideConfig,
    executor_name: str | None = None,
    *,
    model: str | None = None,
) -> ResolvedExecutorConfig:
    """Resolve an executor selection into a concrete provider + overrides.

    Selection order:
    - empty / ``default`` -> ``providers.default``
    - configured name in ``executors`` -> ``executors.<name>`` references a
      provider from ``providers.<provider_name>``
    - named provider in ``providers`` -> direct provider selection
    """
    name = (executor_name or "").strip()
    if not name or name == "default":
        provider = resolve_provider_config(config, "default")
        resolved_name = "default"
        resolved_reasoning = ""
    else:
        configured = config.executors.get(name)
        if configured is not None:
            provider = resolve_provider_config(config, configured.provider)
            if configured.model:
                provider.model = configured.model
            resolved_reasoning = configured.reasoning_effort
            resolved_name = name
        elif name in config.providers:
            provider = resolve_provider_config(config, name)
            resolved_name = name
            resolved_reasoning = ""
        else:
            from intent_core.executor.discovery import CLI_EXECUTOR_NAMES

            if name in CLI_EXECUTOR_NAMES:
                raise ValueError(
                    f"Executor {name!r} is a known CLI tool but was not "
                    f"found on this system. Ensure the tool is installed "
                    f"and in your PATH, or define it explicitly in config."
                )
            executors = ["default", *sorted(config.executors.keys())]
            providers = sorted(provider_name for provider_name in config.providers.keys() if provider_name != "default")
            detail = f"Available executors: {', '.join(executors)}"
            if providers:
                detail += f"; direct providers: {', '.join(providers)}"
            raise ValueError(
                f"Unknown executor {name!r}. {detail}"
            )

    if model:
        provider.model = model
    return ResolvedExecutorConfig(
        name=resolved_name,
        provider=provider,
        reasoning_effort=resolved_reasoning,
    )


def create_executor_from_provider(
    provider: ProviderConfig,
    *,
    reasoning_effort: str | None = None,
    event_bus: EventBus | None = None,
    infra_paths: list[Path] | None = None,
    workspace: Path | None = None,
    mcp_url: str | None = None,
) -> Executor:
    """Instantiate a concrete executor for a provider config."""
    provider_name = provider.provider.strip().lower()

    if provider_name == "claude-code":
        from intent_core.executor.claude_code import ClaudeCodeExecutor

        if provider.model:
            executor = ClaudeCodeExecutor(model=provider.model, event_bus=event_bus)
        else:
            executor = ClaudeCodeExecutor(event_bus=event_bus)
    elif provider_name == "codex":
        from intent_core.executor.codex import CodexExecutor

        executor = CodexExecutor(
            model=provider.model or None,
            api_key=provider.api_key or None,
            base_url=provider.base_url or None,
            reasoning_effort=reasoning_effort,
            event_bus=event_bus,
        )
    elif provider_name == "aiscan":
        from intent_core.executor.aiscan import AiscanExecutor

        if reasoning_effort:
            raise ValueError("aiscan executor does not support reasoning_effort")
        executor = AiscanExecutor(
            model=provider.model or None,
            api_key=provider.api_key or None,
            base_url=provider.base_url or None,
            event_bus=event_bus,
        )
    elif provider_name == "opencode":
        from intent_core.executor.opencode import OpenCodeExecutor

        if provider.model and provider.base_url:
            executor = OpenCodeExecutor(
                model_id=provider.model,
                provider_id="opencode",
                event_bus=event_bus,
                base_url=provider.base_url,
            )
        elif provider.model:
            executor = OpenCodeExecutor(
                model_id=provider.model,
                provider_id="opencode",
                event_bus=event_bus,
            )
        elif provider.base_url:
            executor = OpenCodeExecutor(
                provider_id="opencode",
                event_bus=event_bus,
                base_url=provider.base_url,
            )
        else:
            executor = OpenCodeExecutor(
                provider_id="opencode",
                event_bus=event_bus,
            )
    else:
        from intent_core.executor.pydantic import PydanticExecutor

        executor = PydanticExecutor(model=provider.create_model(), event_bus=event_bus)

    executor.bind_runtime(
        infra_paths=infra_paths,
        workspace=workspace,
        mcp_url=mcp_url,
    )
    return executor


def create_executor_from_config(
    config: AideConfig,
    executor_name: str | None = None,
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
    event_bus: EventBus | None = None,
    infra_paths: list[Path] | None = None,
    workspace: Path | None = None,
    mcp_url: str | None = None,
) -> Executor:
    """Resolve a config-driven selection and instantiate its executor."""
    resolved = resolve_executor_config(config, executor_name, model=model)
    return create_executor_from_provider(
        resolved.provider,
        reasoning_effort=reasoning_effort or resolved.reasoning_effort or None,
        event_bus=event_bus,
        infra_paths=infra_paths,
        workspace=workspace,
        mcp_url=mcp_url,
    )
