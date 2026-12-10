"""Pattern loader — discovers builtin + user global + workspace patterns.

Discovery order (later overrides earlier):
1. Builtin (package resources/patterns/) — read-only, shipped with aide
2. User global (~/.aide/resources/patterns/) — user-installed globally
3. Workspace ({workspace}/.aide/patterns/) — workspace-specific
"""

import logging
from pathlib import Path

import yaml

from intent_claw.models.execution import PatternDefaultEvaluateConfig
from intent_claw.paths import builtin_resource_dir
from intent_claw.models.workspace import PatternEntry
from intent_claw.task.resource_refs import (
    DEFAULT_EVALUATE_MODE,
    normalize_evaluate_mode,
    normalize_task_resource_list,
)
from intent_config import ConfigManager

log = logging.getLogger(__name__)


class PatternLoader:
    def __init__(self, workspace: Path) -> None:
        self.patterns_dir = workspace / "patterns"
        self._default_patterns_dir = builtin_resource_dir("patterns")
        # Get user global patterns directory from ~/.aide/resources/patterns
        cm = ConfigManager()
        user_data_root = Path(cm.config.claw.data_root).expanduser()
        self._user_global_patterns_dir = user_data_root / "resources" / "patterns"
        self.patterns: dict[str, PatternEntry] = {}

    @staticmethod
    def _parse_default_evaluate(meta: dict[str, object]) -> PatternDefaultEvaluateConfig:
        raw_default = meta.get("default_evaluate")
        if isinstance(raw_default, dict):
            return PatternDefaultEvaluateConfig.model_validate(raw_default)

        return PatternDefaultEvaluateConfig(
            mode=normalize_evaluate_mode(
                meta.get("default_evaluate_mode"),
                default=DEFAULT_EVALUATE_MODE,
            ),
            resources=normalize_task_resource_list(
                meta.get("default_evaluate_resources"),
            ),
        )

    def discover(self) -> None:
        self.patterns.clear()
        # Load defaults first (builtin), then user global, then workspace overrides
        for pattern_dir in [
            self._default_patterns_dir,
            self._user_global_patterns_dir,
            self.patterns_dir
        ]:
            if not pattern_dir.exists():
                continue
            for f in sorted(pattern_dir.iterdir()):
                if f.suffix not in (".yaml", ".yml"):
                    continue
                try:
                    meta = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
                except (yaml.YAMLError, OSError) as e:
                    log.warning("Skipping pattern file %s: %s", f.name, e)
                    continue
                if not isinstance(meta, dict):
                    continue
                name = meta.get("name", f.stem)
                self.patterns[name] = PatternEntry(
                    name=name,
                    description=meta.get("description", ""),
                    path=f,
                    default_evaluate=self._parse_default_evaluate(meta),
                )

    def list_patterns(self) -> list[PatternEntry]:
        return list(self.patterns.values())

    def get(self, name: str) -> PatternEntry | None:
        return self.patterns.get(name)

    def items(self) -> dict[str, PatternEntry]:
        return self.patterns

    def get_summary_xml(self) -> str:
        return "\n".join(
            f'<pattern name="{p.name}" description="{p.description}"/>'
            for p in self.patterns.values()
        )
