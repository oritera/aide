"""Channel configuration models — all inherit from SourceConfig."""

from __future__ import annotations

from typing import Literal, Union

from intent_claw.models.ingress import SourceConfig
from intent_claw.models.types import JsonObject


class TelegramConfig(SourceConfig):
    type: Literal["telegram"] = "telegram"
    token: str = ""
    proxy: str | None = None
    webhook_secret: str | None = None


class FeishuConfig(SourceConfig):
    type: Literal["feishu"] = "feishu"
    app_id: str = ""
    app_secret: str = ""
    encrypt_key: str = ""
    verification_token: str = ""


class DingTalkConfig(SourceConfig):
    type: Literal["dingtalk"] = "dingtalk"
    client_id: str = ""
    client_secret: str = ""


class GitHubConfig(SourceConfig):
    type: Literal["github"] = "github"
    token: str = ""
    webhook_secret: str = ""
    repo: str = ""  # Optional default owner/repo for outbound routing


class ApiConfig(SourceConfig):
    type: Literal["api"] = "api"


class HandoffConfig(SourceConfig):
    type: Literal["handoff"] = "handoff"
    node_name: str = ""
    poll_interval: float = 5.0
    cursor: str = ""
    cursor_space_id: str = ""


ChannelConfig = Union[TelegramConfig, FeishuConfig, DingTalkConfig, GitHubConfig, ApiConfig, HandoffConfig]

_CHANNEL_CONFIG_REGISTRY: dict[str, type[SourceConfig]] = {
    "telegram": TelegramConfig,
    "feishu": FeishuConfig,
    "dingtalk": DingTalkConfig,
    "github": GitHubConfig,
    "api": ApiConfig,
    "handoff": HandoffConfig,
}

# Unified registry: maps channel type → (config_cls, module_path, class_name)
_CHANNEL_FACTORY_REGISTRY: dict[str, tuple[type[SourceConfig], str, str]] = {
    "telegram": (TelegramConfig, "intent_claw.channels.telegram", "TelegramChannel"),
    "feishu": (FeishuConfig, "intent_claw.channels.feishu", "FeishuChannel"),
    "dingtalk": (DingTalkConfig, "intent_claw.channels.dingtalk", "DingTalkChannel"),
    "github": (GitHubConfig, "intent_claw.channels.github", "GitHubChannel"),
    "api": (ApiConfig, "intent_claw.channels.api", "ApiChannel"),
    "handoff": (HandoffConfig, "intent_claw.channels.handoff", "HandoffChannel"),
}


def parse_channel_config(data: JsonObject) -> ChannelConfig:
    """Parse a raw dict into the appropriate ChannelConfig subclass.

    Raises ``ValueError`` if the ``type`` field is missing or unrecognised.
    """
    payload = dict(data)
    ch_type = str(payload.get("type", ""))
    payload.setdefault("name", ch_type)
    entry = _CHANNEL_FACTORY_REGISTRY.get(ch_type)
    if entry is None:
        raise ValueError(f"Unknown channel type: {ch_type}")
    config_cls = entry[0]
    return config_cls(**payload)  # type: ignore[return-value]


def list_channel_types() -> list[str]:
    """Return the registered channel type names."""
    return sorted(_CHANNEL_FACTORY_REGISTRY)


def get_channel_config_class(channel_type: str) -> type[SourceConfig]:
    """Return the config model class for a channel type."""
    entry = _CHANNEL_FACTORY_REGISTRY.get(channel_type)
    if entry is None:
        raise ValueError(f"Unknown channel type: {channel_type}")
    return entry[0]


def create_channel(config: ChannelConfig) -> "BaseChannel":
    """Factory function: create a channel from config via registry lookup."""
    from importlib import import_module

    entry = _CHANNEL_FACTORY_REGISTRY.get(config.type)
    if entry is None:
        raise ValueError(f"Unknown channel type: {config.type}")
    _, module_path, class_name = entry
    module = import_module(module_path)
    channel_cls = getattr(module, class_name)
    # ApiChannel takes no config arg
    if config.type == "api":
        return channel_cls()
    return channel_cls(config)
