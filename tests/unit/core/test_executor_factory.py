from __future__ import annotations

import pytest

from intent_config import AideConfig, ExecutorConfig, ProviderConfig
from intent_core.executor.codex import CodexExecutor
from intent_core.executor.aiscan import AiscanExecutor
from intent_core.executor.factory import (
    create_executor_from_config,
    create_executor_from_provider,
    resolve_executor_config,
)
from intent_core.executor.pydantic import PydanticExecutor


def test_resolve_named_executor_from_config():
    config = AideConfig(
        providers={
            "default": ProviderConfig(provider="openai", model="gpt-5.4"),
            "research-backend": ProviderConfig(provider="codex", model="o3"),
        },
        executors={
            "research": ExecutorConfig(provider="research-backend"),
        },
    )

    resolved = resolve_executor_config(config, "research")

    assert resolved.provider.provider == "codex"
    assert resolved.provider.model == "o3"


def test_resolve_provider_selection_uses_requested_model():
    config = AideConfig(
        providers={
            "default": ProviderConfig(provider="openai", model="gpt-5.4"),
            "codex": ProviderConfig(
                provider="codex",
                model="gpt-5.4",
                api_key="test-key",
                base_url="https://example.com/v1",
            ),
        }
    )

    resolved = resolve_executor_config(config, "codex", model="o3")

    assert resolved.provider.provider == "codex"
    assert resolved.provider.model == "o3"
    assert resolved.provider.api_key == "test-key"
    assert resolved.provider.base_url == "https://example.com/v1"


def test_create_executor_from_config_builds_codex_executor():
    config = AideConfig(
        providers={
            "default": ProviderConfig(provider="openai", model="gpt-5.4"),
            "codex-backend": ProviderConfig(provider="codex", model="gpt-5.4"),
        },
        executors={
            "codex": ExecutorConfig(
                provider="codex-backend",
                reasoning_effort="medium",
            ),
        },
    )

    executor = create_executor_from_config(
        config,
        "codex",
        model="o3",
        reasoning_effort="xhigh",
    )

    assert isinstance(executor, CodexExecutor)
    assert executor.model_name == "o3"
    assert executor.reasoning_effort == "xhigh"


def test_create_executor_from_config_builds_aiscan_executor():
    config = AideConfig(
        providers={
            "default": ProviderConfig(provider="openai", model="gpt-5.4"),
            "aiscan-backend": ProviderConfig(
                provider="aiscan",
                model="deepseek-chat",
                api_key="test-key",
                base_url="https://api.example/v1",
            ),
        },
        executors={"aiscan": ExecutorConfig(provider="aiscan-backend")},
    )

    executor = create_executor_from_config(config, "aiscan")

    assert isinstance(executor, AiscanExecutor)
    assert executor.model_name == "deepseek-chat"


def test_aiscan_rejects_reasoning_effort() -> None:
    provider = ProviderConfig(provider="aiscan", model="deepseek-chat")

    with pytest.raises(ValueError, match="does not support reasoning_effort"):
        create_executor_from_provider(provider, reasoning_effort="high")


def test_create_executor_from_config_builds_pydantic_executor():
    config = AideConfig(
        providers={
            "default": ProviderConfig(
                provider="openai",
                model="gpt-5.4",
                api_key="test-key",
                base_url="https://example.com/v1",
            ),
        }
    )

    executor = create_executor_from_config(config)

    assert isinstance(executor, PydanticExecutor)


def test_unknown_executor_raises_value_error():
    config = AideConfig(
        providers={
            "default": ProviderConfig(provider="openai", model="gpt-5.4"),
        },
    )

    with pytest.raises(ValueError, match="Unknown executor"):
        resolve_executor_config(config, "missing")
