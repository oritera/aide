"""WorkspaceChannelService — channel config CRUD and runtime lifecycle."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from intent_claw.models.types import JsonObject

if TYPE_CHECKING:
    from intent_claw.channels.base import BaseChannel
    from intent_claw.ingress.channel_manager import ChannelManager
    from intent_claw.workspace.store import WorkspaceStore

log = logging.getLogger(__name__)
DEFAULT_HANDOFF_CHANNEL_NAME = "handoff"


def _load_json_objects(payload: str) -> list[JsonObject]:
    from intent_claw.lib.codec import load_objects
    return load_objects(payload)


class WorkspaceChannelService:
    """Manages workspace-scoped channel configuration and runtime lifecycle.

    Channels are stored as JSON arrays in WorkspaceRecord.channels.
    Runtime lifecycle delegates to ChannelManager for start/stop/restart.
    """

    def __init__(
        self,
        workspace_store: "WorkspaceStore",
        channel_manager: "ChannelManager | None",
        instances: dict,
    ) -> None:
        self._store = workspace_store
        self._channel_manager = channel_manager
        self._instances = instances

    def set_channel_manager(self, cm: "ChannelManager") -> None:
        self._channel_manager = cm

    # ── Configuration CRUD ─────────────────────────────────────────────

    def list_configs(self, workspace: str) -> list[JsonObject]:
        record = self._store.get(workspace)
        if record is None:
            raise ValueError(f"Workspace '{workspace}' not found")
        return _load_json_objects(record.channels)

    def get_config(self, workspace: str, channel_name: str) -> JsonObject | None:
        for config in self.list_configs(workspace):
            if self.logical_name(config) == channel_name:
                return dict(config)
        return None

    def put_config(
        self,
        workspace: str,
        channel_name: str,
        config: JsonObject,
    ) -> JsonObject:
        record = self._store.get(workspace)
        if record is None:
            raise ValueError(f"Workspace '{workspace}' not found")

        saved = dict(config)
        saved["name"] = channel_name

        current = _load_json_objects(record.channels)
        updated: list[JsonObject] = []
        replaced = False
        for entry in current:
            if self.logical_name(entry) == channel_name:
                if not replaced:
                    updated.append(saved)
                    replaced = True
                continue
            updated.append(entry)
        if not replaced:
            updated.append(saved)

        record.channels = json.dumps(updated)
        self._store.save(record)
        return saved

    def delete_config(self, workspace: str, channel_name: str) -> bool:
        record = self._store.get(workspace)
        if record is None:
            raise ValueError(f"Workspace '{workspace}' not found")

        current = _load_json_objects(record.channels)
        updated = [
            entry
            for entry in current
            if self.logical_name(entry) != channel_name
        ]
        if len(updated) == len(current):
            return False

        record.channels = json.dumps(updated)
        self._store.save(record)
        return True

    def ensure_handoff_config(self, workspace: str) -> JsonObject:
        existing = self.get_config(workspace, DEFAULT_HANDOFF_CHANNEL_NAME)
        if existing is not None:
            return existing

        from intent_claw.channels.config import HandoffConfig

        config = HandoffConfig(
            name=DEFAULT_HANDOFF_CHANNEL_NAME,
        ).model_dump(mode="json")
        return self.put_config(workspace, DEFAULT_HANDOFF_CHANNEL_NAME, config)

    # ── Runtime lifecycle ──────────────────────────────────────────────

    def is_running(self, workspace: str, channel_name: str) -> bool:
        if self._channel_manager is None:
            return False
        runtime_name = self.runtime_name(workspace, channel_name)
        return self._channel_manager.is_running(runtime_name)

    async def apply(self, workspace: str, channel_name: str) -> bool:
        """Start or restart a channel. Returns True if started."""
        if self._channel_manager is None or workspace not in self._instances:
            return False

        config_dict = self.get_config(workspace, channel_name)
        runtime_name = self.runtime_name(workspace, channel_name)
        if not config_dict or not bool(config_dict.get("enabled", True)):
            await self.stop(workspace, channel_name)
            return False

        channel = self._instantiate_channel(workspace, channel_name)
        instance = self._instances[workspace]
        if self._channel_manager.get(runtime_name) is not None:
            await self._channel_manager.restart_channel(runtime_name, channel)
        else:
            self._channel_manager.add(runtime_name, channel)
            await self._channel_manager.start_channel(runtime_name)
        if runtime_name not in instance.channel_names:
            instance.channel_names.append(runtime_name)
        return True

    async def stop(self, workspace: str, channel_name: str) -> bool:
        """Stop a running channel. Returns True if was running."""
        if self._channel_manager is None:
            return False

        runtime_name = self.runtime_name(workspace, channel_name)
        instance = self._instances.get(workspace)
        existing = self._channel_manager.get(runtime_name)
        if existing is None and instance is None:
            return False

        if existing is not None:
            await self._channel_manager.stop_channel(runtime_name)
            self._channel_manager.remove(runtime_name)

        if instance is not None and runtime_name in instance.channel_names:
            instance.channel_names.remove(runtime_name)
        return existing is not None

    async def restart(self, workspace: str, channel_name: str) -> bool:
        """Restart a channel. Returns True if restarted."""
        if workspace not in self._instances:
            return False
        if self.get_config(workspace, channel_name) is None:
            return False
        return await self.apply(workspace, channel_name)

    async def start_all_for_workspace(self, name: str, record, instance) -> None:
        """Start all channels defined in a workspace record."""
        if self._channel_manager is None:
            return
        channel_dicts = json.loads(record.channels) if record.channels else []
        if not channel_dicts or not isinstance(channel_dicts, list):
            return

        for ch_dict in channel_dicts:
            if not isinstance(ch_dict, dict) or not ch_dict.get("type"):
                continue
            try:
                original_name = self.logical_name(ch_dict)
                rt_name = self.runtime_name(name, original_name)
                if self._channel_manager.is_running(rt_name):
                    if rt_name not in instance.channel_names:
                        instance.channel_names.append(rt_name)
                    continue
                started = await self.apply(name, original_name)
                if started:
                    log.info("Started workspace channel: ws=%s channel=%s", name, rt_name)
            except Exception as exc:
                log.warning("Failed to start workspace channel %s: %s", ch_dict.get("type"), exc)

    async def stop_all_for_workspace(self, name: str) -> None:
        """Stop and remove all channels owned by a workspace."""
        if self._channel_manager is None:
            return
        instance = self._instances.get(name)
        if instance is None:
            return
        for ch_name in instance.channel_names:
            try:
                await self._channel_manager.stop_channel(ch_name)
                self._channel_manager.remove(ch_name)
                log.info("Stopped workspace channel: ws=%s channel=%s", name, ch_name)
            except Exception as exc:
                log.debug("Error stopping workspace channel %s: %s", ch_name, exc)
        instance.channel_names.clear()

    # ── Helpers ────────────────────────────────────────────────────────

    def _instantiate_channel(self, workspace: str, channel_name: str) -> "BaseChannel":
        config_dict = self.get_config(workspace, channel_name)
        if config_dict is None:
            raise ValueError(
                f"Workspace channel '{channel_name}' not found in workspace '{workspace}'",
            )

        from intent_claw.channels.config import create_channel, parse_channel_config

        rt_name = self.runtime_name(workspace, channel_name)
        runtime_config = {**config_dict, "name": rt_name}
        config = parse_channel_config(runtime_config)
        channel = create_channel(config)
        channel.set_owner_workspace(workspace)
        return channel

    @staticmethod
    def logical_name(config: JsonObject) -> str:
        """Extract logical channel name from config dict."""
        return str(config.get("name") or config.get("type") or "").strip()

    @staticmethod
    def runtime_name(workspace: str, channel_name: str) -> str:
        """Create runtime identifier for a channel."""
        return f"{workspace}:{channel_name}"
