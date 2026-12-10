import intent_config.manager as intent_config_manager
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel

from intent_core.config.manager import ProviderConfig


def test_create_model_respects_explicit_openai_provider_for_claude_models():
    config = ProviderConfig(
        provider="openai",
        model="claude-sonnet-4-6",
        api_key="test-key",
        base_url="https://example.com/v1",
    )

    model = config.create_model()

    assert isinstance(model, OpenAIChatModel)


def test_create_model_disables_proxy_env_for_openai_sdk(monkeypatch):
    captured: dict[str, object] = {}

    def fake_async_openai(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(intent_config_manager, "AsyncOpenAI", fake_async_openai)

    config = ProviderConfig(
        provider="openai",
        model="gpt-5.4",
        api_key="test-key",
        base_url="https://example.com/v1",
    )

    model = config.create_model()

    assert isinstance(model, OpenAIChatModel)
    http_client = captured["http_client"]
    assert getattr(http_client, "_trust_env") is False
    assert str(getattr(http_client, "timeout")) == (
        "Timeout(connect=30.0, read=120.0, write=60.0, pool=30.0)"
    )


def test_create_model_uses_prompted_structured_output_for_deepseek():
    config = ProviderConfig(
        provider="openai",
        model="deepseek-v4-pro",
        api_key="test-key",
        base_url="https://api.deepseek.com",
    )

    model = config.create_model()

    assert isinstance(model, OpenAIChatModel)
    assert model.profile.default_structured_output_mode == "prompted"
    assert model.profile.openai_chat_thinking_field == "reasoning_content"
    assert model.profile.openai_chat_send_back_thinking_parts == "field"
    assert model.profile.openai_supports_tool_choice_required is False


def test_create_model_uses_anthropic_when_provider_is_explicit():
    config = ProviderConfig(
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key="test-key",
        base_url="https://example.com",
    )

    model = config.create_model()

    assert isinstance(model, AnthropicModel)


def test_create_model_disables_proxy_env_for_anthropic_sdk(monkeypatch):
    captured: dict[str, object] = {}

    def fake_async_anthropic(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("anthropic.AsyncAnthropic", fake_async_anthropic)

    config = ProviderConfig(
        provider="anthropic",
        model="claude-sonnet-4-6",
        api_key="test-key",
        base_url="https://example.com",
    )

    model = config.create_model()

    assert isinstance(model, AnthropicModel)
    http_client = captured["http_client"]
    assert getattr(http_client, "_trust_env") is False
    assert str(getattr(http_client, "timeout")) == (
        "Timeout(connect=30.0, read=120.0, write=60.0, pool=30.0)"
    )


def test_resolved_provider_keeps_auto_inference_for_providerless_configs():
    config = ProviderConfig(provider="auto", model="claude-sonnet-4-6")

    assert config.resolved_provider() == "anthropic"
