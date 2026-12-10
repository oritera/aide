"""Workspace binding — (channel, session_id) → workspace routing."""

from __future__ import annotations

from typing import TYPE_CHECKING

from intent_claw.models.ingress import ChannelBinding
from intent_claw.workspace.store import WorkspaceRecord

if TYPE_CHECKING:
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.workspace.store import WorkspaceStore


def load(record: WorkspaceRecord, parse_json_objects) -> list[ChannelBinding]:
    """Parse bindings from a workspace record."""
    return [ChannelBinding(**item) for item in parse_json_objects(record.bindings)]


def save(
    store: "WorkspaceStore",
    records: dict[str, WorkspaceRecord],
    parsed: dict[str, list[ChannelBinding]],
    changed: set[str],
    serialize_fn,
) -> None:
    """Persist updated bindings for changed workspaces."""
    for name in changed:
        record = records[name]
        record.bindings = serialize_fn(parsed[name])
        store.save(record)


def refresh_gateway(
    gateway: "ExecutionGateway | None",
    store: "WorkspaceStore",
    workspaces: set[str],
    load_fn,
) -> None:
    """Re-register bindings in the gateway for changed workspaces."""
    if gateway is None:
        return
    for name in workspaces:
        gateway.unregister_bindings(name)
        record = store.get(name)
        if record is None:
            continue
        bindings = load_fn(record)
        if bindings:
            gateway.register_bindings(name, bindings)
