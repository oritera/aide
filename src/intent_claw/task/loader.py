"""TASK.md file parser — loads task definitions from workspace directories."""

from __future__ import annotations

import logging
from pathlib import Path

from intent_claw.lib.markdown import parse_frontmatter as _parse_frontmatter
from intent_claw.lib.markdown import strip_frontmatter as _strip_frontmatter
from intent_claw.models.execution import ExecutorSpec
from intent_claw.models.task import TaskCreate
from intent_claw.models.checkpoint import EvaluateMode, normalize_evaluate_mode
from intent_claw.task.resource_refs import (
    canonicalize_task_evaluate_config,
    normalize_task_resource_list,
)
from intent_core.models.types import RuntimeMap

log = logging.getLogger(__name__)

TASK_FILENAME = "TASK.md"


def _as_string(meta: RuntimeMap, key: str, default: str = "") -> str:
    value = meta.get(key, default)
    if value is None:
        return default
    return value if isinstance(value, str) else str(value)


def _as_bool(meta: RuntimeMap, key: str, default: bool) -> bool:
    value = meta.get(key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
    return default


def _as_int(meta: RuntimeMap, key: str, default: int = 0) -> int:
    value = meta.get(key, default)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def _as_string_list(meta: RuntimeMap, key: str) -> list[str]:
    """Parse a YAML list of strings."""
    value = meta.get(key)
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    return []


def _as_node_context(meta: RuntimeMap, key: str) -> dict[str, list[str]]:
    value = meta.get(key)
    if not isinstance(value, dict):
        return {}

    bindings: dict[str, list[str]] = {}
    for node_id, raw_prompts in value.items():
        if not isinstance(node_id, str):
            continue
        if isinstance(raw_prompts, str):
            prompts = [raw_prompts]
        elif isinstance(raw_prompts, list):
            prompts = [str(item).strip() for item in raw_prompts if str(item).strip()]
        else:
            continue
        if prompts:
            bindings[node_id] = prompts
    return bindings


def _as_resource_list_map(meta: RuntimeMap, key: str) -> dict[str, list[str]]:
    value = meta.get(key)
    if not isinstance(value, dict):
        return {}

    result: dict[str, list[str]] = {}
    for map_key, map_value in value.items():
        if not isinstance(map_key, str):
            continue
        refs = normalize_task_resource_list(map_value)
        if refs:
            result[map_key] = refs
    return result


def _parse_node_evaluate_modes(value: object) -> dict[str, EvaluateMode]:
    """Parse raw YAML dict into typed node evaluate modes (input boundary)."""
    if not isinstance(value, dict):
        return {}
    return {
        str(k).strip(): normalize_evaluate_mode(v)
        for k, v in value.items()
        if isinstance(k, str) and str(k).strip()
    }


def _parse_node_evaluate_resources(value: object) -> dict[str, list[str]]:
    """Parse raw YAML dict into typed node evaluate resources (input boundary)."""
    if not isinstance(value, dict):
        return {}
    result: dict[str, list[str]] = {}
    for k, v in value.items():
        if not isinstance(k, str):
            continue
        refs = normalize_task_resource_list(v)
        if refs:
            result[k.strip()] = refs
    return result


def parse_task_file(path: Path) -> TaskCreate:
    """Parse a TASK.md file into a TaskCreate.

    Frontmatter: task metadata (name, description, session_mode, etc.).
    Body: TASK.md正文。
    """
    raw = path.read_text(encoding="utf-8")
    meta = _parse_frontmatter(raw)
    body = _strip_frontmatter(raw)
    evaluate_config = canonicalize_task_evaluate_config(
        default_evaluate_mode=normalize_evaluate_mode(meta.get("default_evaluate_mode")),
        default_evaluate_resources=normalize_task_resource_list(meta.get("default_evaluate_resources")),
        node_evaluate_modes=_parse_node_evaluate_modes(meta.get("node_evaluate_modes")),
        node_evaluate_resources=_parse_node_evaluate_resources(meta.get("node_evaluate_resources")),
    )

    return TaskCreate(
        name=_as_string(meta, "name", path.parent.name),
        description=_as_string(meta, "description"),
        task_md=body,
        session_mode=_as_string(meta, "session_mode", "new") or "new",
        session_id_override=_as_string(meta, "session_id_override"),
        executor=ExecutorSpec.model_validate(meta.get("executor")),
        pattern=_as_string(meta, "pattern", "ralphloop") or "ralphloop",
        max_steps=_as_int(meta, "max_steps", 0),
        context_mode=_as_string(meta, "context_mode", "continuous") or "continuous",
        node_context=_as_node_context(meta, "node_context"),
        tools=_as_string_list(meta, "tools"),
        default_evaluate_mode=evaluate_config.default_evaluate_mode,
        default_evaluate_resources=evaluate_config.default_evaluate_resources,
        node_evaluate_modes=evaluate_config.node_evaluate_modes,
        node_evaluate_resources=evaluate_config.node_evaluate_resources,
        publish_outbound=_as_bool(meta, "publish_outbound", True),
        cron_expr=_as_string(meta, "cron_expr"),
        enabled=_as_bool(meta, "enabled", True),
    )


class TaskLoader:
    """Discover and parse TASK.md files from workspace tasks/ directory."""

    def __init__(self, config_root: Path) -> None:
        self._tasks_dir = config_root / "tasks"
        self._entries: dict[str, tuple[TaskCreate, str]] = {}  # name → (data, task_dir)

    def discover(self) -> None:
        """Scan tasks/ directory for TASK.md files."""
        self._entries.clear()
        if not self._tasks_dir.exists():
            return
        for d in sorted(self._tasks_dir.iterdir()):
            if not d.is_dir():
                continue
            task_file = d / TASK_FILENAME
            if not task_file.exists():
                continue
            try:
                data = parse_task_file(task_file)
                self._entries[data.name] = (data, str(d))
            except Exception:
                log.warning("Failed to parse %s", task_file, exc_info=True)

    def get(self, name: str) -> tuple[TaskCreate, str] | None:
        return self._entries.get(name)

    def items(self) -> dict[str, tuple[TaskCreate, str]]:
        return dict(self._entries)
