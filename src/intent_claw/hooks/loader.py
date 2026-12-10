"""Load hook entries from workspace/hooks.yaml."""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from intent_claw.models.hooks import HookEntry, HookEvent
from intent_claw.hooks.dispatcher import HookDispatcher

log = logging.getLogger(__name__)


def load_hooks(workspace: Path) -> HookDispatcher:
    """Load hooks.yaml and return a populated HookDispatcher.

    Only Python-registered hooks are supported now. YAML hooks are
    parsed for backward compatibility but shell command entries are
    ignored (``command`` field is no longer supported).
    """
    registry = HookDispatcher()
    hooks_file = workspace / "hooks.yaml"
    if not hooks_file.exists():
        return registry

    try:
        data = yaml.safe_load(hooks_file.read_text(encoding="utf-8")) or {}
    except Exception as e:
        log.warning("Failed to parse hooks.yaml: %s", e)
        return registry

    for item in data.get("hooks", []):
        try:
            if "command" in item:
                log.warning(
                    "Skipping hook '%s': shell command hooks are no longer supported",
                    item.get("name", "?"),
                )
                continue
            entry = HookEntry(
                name=item["name"],
                events=[HookEvent(e) for e in item["events"]],
            )
            registry.register(entry)
            log.info("Registered hook: %s", entry.name)
        except Exception as e:
            log.warning("Skipping invalid hook entry: %s", e)

    return registry
