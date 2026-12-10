"""Internal ingress package — channel/connector lifecycle and routing."""

from intent_claw.models.ingress import SourceConfig

__all__ = [
    "ChannelManager",
    "ConnectorManager",
    "ExecutionGateway",
    "SourceConfig",
]


def __getattr__(name: str):
    if name == "ExecutionGateway":
        from intent_claw.ingress.gateway import ExecutionGateway
        return ExecutionGateway
    if name == "ChannelManager":
        from intent_claw.ingress.channel_manager import ChannelManager
        return ChannelManager
    if name == "ConnectorManager":
        from intent_claw.connector.manager import ConnectorManager
        return ConnectorManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
