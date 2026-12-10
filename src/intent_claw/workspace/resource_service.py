"""ResourceService — global resource CRUD, templates, and catalog."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from intent_claw.models.api import ResourceContentResponse
from intent_claw.models.types import JsonObject
from intent_claw.models.workspace import (
    Catalog,
    ResourceType,
    WorkspaceTemplateBody,
    WorkspaceTemplateDefinition,
)

if TYPE_CHECKING:
    from intent_claw.models.db.global_.workspace import ResourceRecord
    from intent_claw.workspace.store import ResourceStore, WorkspaceStore
    from mtp.infra.models import InfraManager

log = logging.getLogger(__name__)

_TEMPLATE_RESOURCE_TYPE = "template"

_INDEX_METADATA_KEYS = {
    "always", "bound_workspace", "consumer", "cron_expr", "enabled",
    "kind", "publish_outbound", "requirements", "scope", "session_mode",
    "tags", "template",
}


class ResourceService:
    """Manages global resource CRUD for all resource types + templates.

    Resource types: skills, patterns, connectors, tasks, prompts, memories.
    Each type has list/get/put/delete operations following a uniform pattern.
    Templates are a special resource type with YAML definitions.
    """

    def __init__(
        self,
        resource_root: Path,
        builtin_resource_root: Path,
        resource_store: "ResourceStore",
        workspace_store: "WorkspaceStore",
    ) -> None:
        self._resource_root = resource_root
        self._builtin_resource_root = builtin_resource_root
        self._resource_store = resource_store
        self._workspace_store = workspace_store

    @property
    def resource_root(self) -> Path:
        return self._resource_root

    # ── Generic resource CRUD ──────────────────────────────────────────

    def list_resources(self, resource_type: ResourceType) -> list["ResourceRecord"]:
        """List all resources of given type (discovered from filesystem + store + builtins)."""
        from intent_claw.models.db.global_.workspace import ResourceRecord

        records = self._discover_global_resource_records(resource_type)
        if resource_type is ResourceType.SKILL:
            seen = {r.name for r in records}
            for name, path in self._builtin_skill_items().items():
                if name in seen:
                    continue
                content = path.read_text(encoding="utf-8")
                metadata = _extract_markdown_frontmatter(content)
                records.append(ResourceRecord(
                    id=f"builtin:skill:{name}",
                    type="skill",
                    name=name,
                    description=str(metadata.get("description", "")),
                    metadata_json=json.dumps({"builtin": True}),
                ))
        elif resource_type is ResourceType.PATTERN:
            seen = {r.name for r in records}
            for name, path in self._builtin_pattern_items().items():
                if name in seen:
                    continue
                records.append(ResourceRecord(
                    id=f"builtin:pattern:{name}",
                    type="pattern",
                    name=name,
                    description="",
                    metadata_json=json.dumps({"builtin": True}),
                ))
        return records

    def get_resource(self, resource_type: ResourceType, name: str) -> ResourceContentResponse | None:
        """Get a single resource by type and name."""
        result = self._get_discovered_global_resource(resource_type, name)
        if result is None:
            builtin = self._get_builtin_resource(resource_type, name)
            return builtin
        return result[1]

    def put_resource(
        self,
        resource_type: ResourceType,
        name: str,
        content: str,
        *,
        description: str = "",
        metadata: JsonObject | None = None,
    ) -> None:
        """Create or update a global resource."""
        from intent_claw.models.db.global_.workspace import ResourceRecord

        root = self._resource_root / resource_type.field_name
        root.mkdir(parents=True, exist_ok=True)

        if resource_type in {ResourceType.SKILL, ResourceType.TASK}:
            resource_dir = root / name
            resource_dir.mkdir(parents=True, exist_ok=True)
            filename = "SKILL.md" if resource_type is ResourceType.SKILL else "TASK.md"
            (resource_dir / filename).write_text(content, encoding="utf-8")
        elif resource_type is ResourceType.PATTERN:
            (root / f"{name}.yaml").write_text(content, encoding="utf-8")
        elif resource_type is ResourceType.CONNECTOR:
            (root / f"{name}.py").write_text(content, encoding="utf-8")
        else:
            (root / f"{name}.md").write_text(content, encoding="utf-8")

        meta = metadata or {}
        if description:
            meta["description"] = description
        record = ResourceRecord(
            id=f"{resource_type.value}:{name}",
            type=resource_type.value,
            name=name,
            description=description,
            metadata_json=json.dumps(meta, sort_keys=True),
        )
        self._resource_store.save(record)

    def delete_resource(self, resource_type: ResourceType, name: str) -> bool:
        """Delete a global resource from filesystem and store."""
        root = self._resource_root / resource_type.field_name
        removed = False

        if resource_type in {ResourceType.SKILL, ResourceType.TASK}:
            resource_dir = root / name
            if resource_dir.is_dir():
                import shutil
                shutil.rmtree(resource_dir)
                removed = True
        elif resource_type is ResourceType.PATTERN:
            for ext in (".yaml", ".yml"):
                path = root / f"{name}{ext}"
                if path.exists():
                    path.unlink()
                    removed = True
        elif resource_type is ResourceType.CONNECTOR:
            path = root / f"{name}.py"
            if path.exists():
                path.unlink()
                removed = True
        else:
            path = root / f"{name}.md"
            if path.exists():
                path.unlink()
                removed = True

        self._resource_store.delete(f"{resource_type.value}:{name}")
        return removed

    # ── Template CRUD ──────────────────────────────────────────────────

    def put_template(
        self,
        name: str,
        definition: WorkspaceTemplateBody | WorkspaceTemplateDefinition | JsonObject,
        *,
        force: bool = True,
    ) -> None:
        template_name = self._validate_template_name(name)
        existing = self.get_template(template_name)
        if existing is not None and not force:
            return

        if isinstance(definition, WorkspaceTemplateDefinition):
            if definition.name != template_name:
                raise ValueError(
                    f"Template body name '{definition.name}' does not match '{template_name}'",
                )
            template = definition
        elif isinstance(definition, WorkspaceTemplateBody):
            template = WorkspaceTemplateDefinition(
                name=template_name,
                **definition.model_dump(mode="python"),
            )
        else:
            template = WorkspaceTemplateDefinition(
                name=template_name,
                **WorkspaceTemplateBody.model_validate(definition).model_dump(mode="python"),
            )

        self._write_template_definition(template)
        self._index_template_definition(template)

    def get_template(self, name: str) -> WorkspaceTemplateDefinition | None:
        path = self._template_path(name)
        if not path.exists():
            builtin_path = self._builtin_resource_root / "templates" / f"{self._validate_template_name(name)}.yaml"
            if builtin_path.exists():
                path = builtin_path
            else:
                self._template_registry().delete(self._validate_template_name(name))
                return None
        template = self._load_template_definition(path)
        self._index_template_definition(template)
        return template

    def list_templates(self) -> list[WorkspaceTemplateDefinition]:
        templates: list[WorkspaceTemplateDefinition] = []
        seen: set[str] = set()
        for path in sorted(self._template_dir().glob("*.yaml")):
            template = self._load_template_definition(path)
            self._index_template_definition(template)
            templates.append(template)
            seen.add(template.name)
        builtin_dir = self._builtin_resource_root / "templates"
        if builtin_dir.is_dir():
            for path in sorted(builtin_dir.glob("*.yaml")):
                if path.stem not in seen:
                    template = self._load_template_definition(path)
                    self._index_template_definition(template)
                    templates.append(template)
                    seen.add(template.name)
        for record in self._resource_store.list_by_type(_TEMPLATE_RESOURCE_TYPE):
            if record.name not in seen:
                self._resource_store.delete(f"{_TEMPLATE_RESOURCE_TYPE}:{record.name}")
        return templates

    def delete_template(self, name: str) -> bool:
        template_name = self._validate_template_name(name)
        workspace_names = sorted(
            record.name
            for record in self._workspace_store.list_all()
            if record.template == template_name
        )
        if workspace_names:
            joined = ", ".join(workspace_names)
            raise ValueError(
                f"Template '{template_name}' is still used by workspaces: {joined}",
            )
        path = self._template_path(template_name)
        removed = False
        if path.exists():
            path.unlink()
            removed = True
        return self._template_registry().delete(template_name) or removed

    def require_template(self, name: str) -> WorkspaceTemplateDefinition:
        template = self.get_template(name)
        if template is None:
            raise ValueError(f"Template '{name}' not found")
        return template

    # ── Workspace-scoped pattern lookup ───────────────────────────────

    def get_workspace_pattern(
        self,
        config_root: Path,
        pattern_name: str,
    ) -> ResourceContentResponse | None:
        from intent_claw.patterns.loader import PatternLoader

        loader = PatternLoader(config_root)
        loader.discover()
        pattern = loader.get(pattern_name)
        if pattern is None:
            return None

        workspace_pattern_path = config_root / "patterns"
        builtin = workspace_pattern_path not in pattern.path.parents
        return ResourceContentResponse(
            name=pattern.name,
            description=pattern.description,
            metadata={"builtin": builtin},
            content=pattern.path.read_text("utf-8"),
        )

    # ── Template validation ───────────────────────────────────────────

    def validate_template_resources(self, template: WorkspaceTemplateDefinition) -> None:
        for resource_type in ResourceType:
            resource_key = resource_type.field_name
            available = self._editable_resource_names(resource_type)
            available |= self._builtin_resource_names(resource_type)
            selected = getattr(template.resources, resource_key)
            missing = [name for name in selected if name not in available]
            if missing:
                missing_names = ", ".join(missing)
                raise ValueError(
                    f"Template '{template.name}' references unknown {resource_key}: {missing_names}",
                )

    def _editable_resource_names(self, resource_type: ResourceType) -> set[str]:
        return {name for name, _ in self._iter_global_resource_paths(resource_type)}

    def _builtin_resource_names(self, resource_type: ResourceType) -> set[str]:
        root = self._builtin_resource_root
        if resource_type is ResourceType.PATTERN:
            names: set[str] = set()
            for ext in (".yaml", ".yml"):
                for path in (root / "patterns").glob(f"*{ext}"):
                    names.add(path.stem)
            return names
        if resource_type is ResourceType.SKILL:
            return {p.parent.name for p in (root / "skills").glob("*/SKILL.md")}
        if resource_type is ResourceType.TASK:
            return {p.parent.name for p in (root / "tasks").glob("*/TASK.md")}
        if resource_type is ResourceType.PROMPT:
            return {p.stem for p in (root / "prompts").glob("*.md")}
        if resource_type is ResourceType.MEMORY:
            return {p.stem for p in (root / "memories").glob("*.md")}
        if resource_type is ResourceType.CONNECTOR:
            return {p.stem for p in (root / "connectors").glob("*.py") if p.stem != "__init__"}
        return set()

    # ── Catalog ────────────────────────────────────────────────────────

    def get_catalog(self) -> Catalog:
        from intent_claw.workspace.catalog import build_catalog
        for rt in ResourceType:
            self._discover_global_resource_records(rt)
        return build_catalog(self._resource_store)

    # ── Internal: discovery & indexing ─────────────────────────────────

    def _iter_global_resource_paths(self, resource_type: ResourceType) -> list[tuple[str, Path]]:
        root = self._resource_root
        if resource_type is ResourceType.SKILL:
            return sorted(
                ((path.parent.name, path) for path in (root / "skills").glob("*/SKILL.md")),
                key=lambda item: item[0],
            )
        if resource_type is ResourceType.PATTERN:
            seen: dict[str, Path] = {}
            for ext in (".yaml", ".yml"):
                for path in sorted((root / "patterns").glob(f"*{ext}")):
                    seen.setdefault(path.stem, path)
            return sorted(seen.items(), key=lambda item: item[0])
        if resource_type is ResourceType.CONNECTOR:
            return sorted(
                ((path.stem, path) for path in (root / "connectors").glob("*.py") if path.stem != "__init__"),
                key=lambda item: item[0],
            )
        if resource_type is ResourceType.TASK:
            return sorted(
                ((path.parent.name, path) for path in (root / "tasks").glob("*/TASK.md")),
                key=lambda item: item[0],
            )
        if resource_type is ResourceType.PROMPT:
            return sorted(
                ((path.stem, path) for path in (root / "prompts").glob("*.md")),
                key=lambda item: item[0],
            )
        if resource_type is ResourceType.MEMORY:
            return sorted(
                ((path.stem, path) for path in (root / "memories").glob("*.md")),
                key=lambda item: item[0],
            )
        return []

    def _inspect_global_resource_path(
        self, resource_type: ResourceType, name: str, path: Path,
    ) -> tuple[str, JsonObject, str]:
        content = path.read_text(encoding="utf-8")
        metadata: JsonObject = {}
        description = ""

        if resource_type in {ResourceType.SKILL, ResourceType.TASK, ResourceType.PROMPT, ResourceType.MEMORY}:
            metadata = _extract_markdown_frontmatter(content)
            raw_description = metadata.get("description")
            if isinstance(raw_description, str):
                description = raw_description.strip()
            if not description and resource_type in {ResourceType.PROMPT, ResourceType.MEMORY}:
                description = _first_markdown_heading(content)
        elif resource_type is ResourceType.PATTERN:
            try:
                payload = yaml.safe_load(content)
            except Exception:
                payload = None
            if isinstance(payload, dict):
                raw_description = payload.get("description")
                if isinstance(raw_description, str):
                    description = raw_description.strip()
                metadata = {k: v for k, v in payload.items() if k in _INDEX_METADATA_KEYS}
        elif resource_type is ResourceType.CONNECTOR:
            description = _first_python_docstring(content)

        filtered_metadata = {k: v for k, v in metadata.items() if k in _INDEX_METADATA_KEYS}
        filtered_metadata.pop("name", None)
        return content, filtered_metadata, description

    def _discover_global_resource_records(self, resource_type: ResourceType) -> list["ResourceRecord"]:
        from intent_claw.models.db.global_.workspace import ResourceRecord

        indexed = {
            record.name: record
            for record in self._resource_store.list_by_type(resource_type.value)
        }
        discovered: list[ResourceRecord] = []
        seen_names: set[str] = set()

        for name, path in self._iter_global_resource_paths(resource_type):
            seen_names.add(name)
            existing = indexed.get(name)
            existing_metadata = (
                _load_json_object(existing.metadata_json) if existing is not None else {}
            )
            _, parsed_metadata, parsed_description = self._inspect_global_resource_path(resource_type, name, path)
            metadata = dict(existing_metadata)
            metadata.update(parsed_metadata)
            existing_description = existing.description if existing is not None else ""
            description = (
                existing_description or parsed_description
                if resource_type == "connector"
                else parsed_description or existing_description
            )
            metadata_json = json.dumps(metadata, sort_keys=True)
            record = ResourceRecord(
                id=f"{resource_type.value}:{name}",
                type=resource_type.value,
                name=name,
                description=description,
                metadata_json=metadata_json,
            )
            if (
                existing is None
                or existing.description != description
                or existing.metadata_json != metadata_json
            ):
                self._resource_store.save(record)
            discovered.append(record)

        for name in set(indexed) - seen_names:
            self._resource_store.delete(f"{resource_type.value}:{name}")

        return discovered

    def _get_discovered_global_resource(
        self, resource_type: ResourceType, name: str,
    ) -> tuple["ResourceRecord", ResourceContentResponse] | None:
        from intent_claw.models.db.global_.workspace import ResourceRecord

        path = dict(self._iter_global_resource_paths(resource_type)).get(name)
        if path is None:
            self._resource_store.delete(f"{resource_type.value}:{name}")
            return None

        existing = self._resource_store.get(f"{resource_type.value}:{name}")
        content, parsed_metadata, parsed_description = self._inspect_global_resource_path(resource_type, name, path)
        existing_metadata = _load_json_object(existing.metadata_json) if existing is not None else {}
        metadata = dict(existing_metadata)
        metadata.update(parsed_metadata)
        existing_description = existing.description if existing is not None else ""
        description = (
            existing_description or parsed_description
            if resource_type is ResourceType.CONNECTOR
            else parsed_description or existing_description
        )
        metadata_json = json.dumps(metadata, sort_keys=True)
        record = ResourceRecord(
            id=f"{resource_type.value}:{name}",
            type=resource_type.value,
            name=name,
            description=description,
            metadata_json=metadata_json,
        )
        if (
            existing is None
            or existing.description != description
            or existing.metadata_json != metadata_json
        ):
            self._resource_store.save(record)

        response_metadata = dict(metadata)
        response_metadata["path"] = str(path)
        return record, ResourceContentResponse(
            name=name,
            description=description,
            metadata=response_metadata,
            content=content,
        )

    def _get_builtin_resource(self, resource_type: ResourceType, name: str) -> ResourceContentResponse | None:
        """Fallback: check builtin resources (skills/patterns shipped with package)."""
        if resource_type is ResourceType.SKILL:
            items = self._builtin_skill_items()
            if name in items:
                path = items[name]
                content = path.read_text(encoding="utf-8")
                metadata = _extract_markdown_frontmatter(content)
                return ResourceContentResponse(
                    name=name,
                    description=str(metadata.get("description", "")),
                    metadata=metadata,
                    content=content,
                )
        elif resource_type is ResourceType.PATTERN:
            items = self._builtin_pattern_items()
            if name in items:
                path = items[name]
                content = path.read_text(encoding="utf-8")
                return ResourceContentResponse(
                    name=name, description="", metadata={}, content=content,
                )
        return None

    def _builtin_skill_items(self) -> dict[str, Path]:
        from intent_claw.skills.loader import SkillsLoader
        loader = SkillsLoader(self._builtin_resource_root / "skills")
        return {name: info.path for name, info in loader.items.items()}

    def _builtin_pattern_items(self) -> dict[str, Path]:
        from intent_claw.patterns.loader import PatternLoader
        loader = PatternLoader(self._builtin_resource_root / "patterns")
        return {name: info.path for name, info in loader.items.items()}

    # ── Internal: template helpers ─────────────────────────────────────

    def _template_dir(self) -> Path:
        path = self._resource_root / "templates"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _template_path(self, name: str) -> Path:
        return self._template_dir() / f"{self._validate_template_name(name)}.yaml"

    def _template_registry(self):
        from intent_claw.workspace.store import ResourceStore
        return self._resource_store.typed(_TEMPLATE_RESOURCE_TYPE)

    def _load_template_definition(self, path: Path) -> WorkspaceTemplateDefinition:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid template file: {path}")
        if "name" not in raw:
            raw["name"] = path.stem
        return WorkspaceTemplateDefinition.model_validate(raw)

    def _write_template_definition(self, template: WorkspaceTemplateDefinition) -> None:
        path = self._template_path(template.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.dump(template.model_dump(mode="python", exclude_none=True), default_flow_style=False),
            encoding="utf-8",
        )

    def _index_template_definition(self, template: WorkspaceTemplateDefinition) -> None:
        from intent_claw.models.db.global_.workspace import ResourceRecord
        record = ResourceRecord(
            id=f"{_TEMPLATE_RESOURCE_TYPE}:{template.name}",
            type=_TEMPLATE_RESOURCE_TYPE,
            name=template.name,
            description=template.description or "",
            metadata_json=json.dumps({"template": True}, sort_keys=True),
        )
        self._resource_store.save(record)

    @staticmethod
    def _validate_template_name(name: str) -> str:
        cleaned = name.strip().lower()
        if not cleaned or not re.match(r"^[a-z0-9][a-z0-9_-]*$", cleaned):
            raise ValueError(f"Invalid template name: '{name}'. Use lowercase alphanumeric with hyphens/underscores.")
        return cleaned


# ── Module-level helpers ───────────────────────────────────────────────


def _extract_markdown_frontmatter(content: str) -> JsonObject:
    from intent_claw.lib.markdown import parse_frontmatter
    return parse_frontmatter(content)


def _first_markdown_heading(content: str) -> str:
    from intent_claw.lib.markdown import first_heading
    return first_heading(content)


def _first_python_docstring(content: str) -> str:
    match = re.match(r"^\s*(?:\"\"\"|''')([\s\S]*?)(?:\"\"\"|''')", content)
    if match is None:
        return ""
    for line in match.group(1).splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _load_json_object(payload: str) -> JsonObject:
    if not payload:
        return {}
    try:
        result = json.loads(payload)
        return result if isinstance(result, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}
