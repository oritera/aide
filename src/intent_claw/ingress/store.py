"""Channel store — typed accessors for channel and connector resources."""

from __future__ import annotations

from intent_claw.models.types import JsonObject
from intent_claw.workspace.store import ResourceRecord, ResourceStore, TypedResourceAccessor


class ChannelStore:
    """Typed accessors for channel and connector resources in global DB."""

    def __init__(self) -> None:
        store = ResourceStore()
        self._channels: TypedResourceAccessor = store.typed("channel")
        self._connectors: TypedResourceAccessor = store.typed("connector")

    def save_channel(self, name: str, config_dict: JsonObject) -> None:
        self._channels.save(name, config_dict)

    def get_channel(self, name: str) -> JsonObject | None:
        return self._channels.get(name)

    def list_channels(self) -> list[ResourceRecord]:
        return self._channels.list_all()

    def delete_channel(self, name: str) -> bool:
        return self._channels.delete(name)

    def save_connector_config(self, name: str, config_dict: JsonObject) -> None:
        self._connectors.save(name, config_dict)

    def get_connector_config(self, name: str) -> JsonObject | None:
        return self._connectors.get(name)

    def list_connector_configs(self) -> list[ResourceRecord]:
        return self._connectors.list_all()

    def delete_connector_config(self, name: str) -> bool:
        return self._connectors.delete(name)

# Backward-compat alias
IngressStore = ChannelStore
