"""Manages MTP tools lifecycle for a single workspace."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from collections.abc import Callable
from typing import TYPE_CHECKING

from intent_config.paths import AIDE_WORKSPACE_DIRNAME
from intent_claw.models.runtime import RequestContext
from intent_claw.tools import WorkspaceContext
from intent_core.models.types import ToolFilter, ToolPolicy

if TYPE_CHECKING:
    from mtp.infra.models import InfraManager
    from mtp.infra.registry import Registry
    from mtp.runtime import Instance
    from intent_config import AideConfig
    from intent_core.runtime.event import EventBus
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.scheduler import SessionScheduler
    from intent_claw.workspace.manager import WorkspaceManager

log = logging.getLogger(__name__)


class WorkspaceToolManager:
    """Manages MTP tools lifecycle for a single workspace.

    Encapsulates:
    - Loading workspace infra.yaml into the global MTP registry
    - Building a filtered registry per workspace config
    - Creating an MTP Instance with workspace builtin functions
    - Context-manager activation of registry/instance/workspace vars
    """

    def __init__(
        self,
        workspace: Path,
        config: AideConfig,
        workspace_manager: WorkspaceManager | None = None,
        config_root: Path | None = None,
        cron_scheduler: CronScheduler | None = None,
        event_bus: EventBus | None = None,
        scheduler: SessionScheduler | None = None,
        workspace_name: str = "",
    ) -> None:
        self._workspace = workspace
        self._workspace_name = workspace_name
        self._config = config
        self._config_root = config_root or workspace
        self._workspace_manager = workspace_manager
        self._cron_scheduler = cron_scheduler or (
            workspace_manager.cron_scheduler if workspace_manager else None
        )
        self._event_bus = event_bus
        self._scheduler = scheduler

        # 1. Create an isolated registry to avoid global ~/.mtp/infra.yaml pollution.
        self._base_registry = self._create_isolated_registry()

        # 2. Load every builtin tool resource once. Workspace visibility is the
        #    namespace/toolset filter below; resource directory names stay internal.
        default_resource_names = self._default_tool_resource_names()
        all_resource_names = self._all_builtin_tool_resource_names()
        default_locations = set(self._registry_tool_locations(self._base_registry))
        for name in all_resource_names:
            diff = self._load_tool_resource_with_tracking(name)
            if name in default_resource_names:
                default_locations.update(diff)

        self._default_toolsets = self._toolsets_from_locations(default_locations)
        self._workspace_toolsets = self._read_workspace_toolsets(self._config_root)

        # 4. Load workspace-local custom tools (.aide/tools/*/infra.yaml).
        workspace_local_locations = self._load_workspace_local_tools(
            self._config_root,
            self._base_registry,
        )
        self._workspace_local_toolsets = self._toolsets_from_locations(workspace_local_locations)
        self._enabled_toolsets = (
            set(self._default_toolsets)
            | set(self._workspace_toolsets)
            | set(self._workspace_local_toolsets)
        )
        self._workspace_optional_toolsets = set(self._workspace_toolsets) - set(self._default_toolsets)

        # 4b. Bind config section ownership from tool infra.yaml declarations.
        self.bind_config_ownership(all_resource_names, self._base_registry)

        # 5. Build filtered registry
        self._registry = self._build_filtered_registry(
            config,
            self._base_registry,
            self._enabled_toolsets,
        )

        self._instance = self._build_instance(workspace, self._registry)

        self._active_toolsets = self._registry_toolsets(self._registry)

    @property
    def registry(self) -> Registry:
        return self._registry

    @property
    def instance(self) -> Instance:
        return self._instance

    @property
    def workspace_toolsets(self) -> set[tuple[str, str]]:
        """Workspace-enabled MTP toolsets as (namespace, toolset)."""
        return set(self._workspace_toolsets)

    def tool_policy_for_tools(self, toolset_keys: list[str] | None) -> ToolPolicy:
        """Return the task-level tool visibility policy.

        Empty task tools keep the workspace default surface, with optional
        workspace toolsets hidden until requested. A non-empty task tool list
        is an explicit whitelist of ``namespace/toolset`` keys.
        """
        if not toolset_keys:
            return self._default_tool_policy()

        allowed_toolsets = {
            parsed
            for key in toolset_keys
            if (parsed := self.parse_toolset_key(key)) is not None
        }
        if not allowed_toolsets:
            return self._default_tool_policy()
        hidden_toolsets = self._active_toolsets - allowed_toolsets

        return ToolPolicy(
            hidden_builtins=self._hidden_builtin_names(hidden_toolsets),
            hidden_tools=self._tool_filter_for_toolsets(self._registry, hidden_toolsets),
        )

    def _default_tool_policy(self) -> ToolPolicy:
        """Default task policy: hide workspace-added toolsets unless requested."""
        hidden_toolsets = self._workspace_optional_toolsets & self._active_toolsets
        if not hidden_toolsets:
            return ToolPolicy()
        return ToolPolicy(
            hidden_builtins=self._hidden_builtin_names(hidden_toolsets),
            hidden_tools=self._tool_filter_for_toolsets(self._registry, hidden_toolsets),
        )

    def _hidden_builtin_names(self, hidden_toolsets: set[tuple[str, str]]) -> set[str]:
        hidden = self._tool_names_for_toolsets(self._registry, hidden_toolsets)
        visible_toolsets = self._active_toolsets - hidden_toolsets
        visible = self._tool_names_for_toolsets(self._registry, visible_toolsets)
        return hidden - visible

    @staticmethod
    def _client_host(host: str) -> str:
        """Return a client-connectable host for a server bind host."""
        value = (host or "").strip()
        if value in {"", "0.0.0.0", "::", "[::]"}:
            return "127.0.0.1"
        if ":" in value and not (value.startswith("[") and value.endswith("]")):
            return f"[{value}]"
        return value

    def _ioa_tool_vars(self) -> dict[str, object]:
        """Build IOA dynamic variables from workspace runtime state."""
        result: dict[str, object] = {}
        configured_url = str(self._config.claw.ioa.base_url or "").strip().rstrip("/")
        if configured_url:
            result["ioa_base_url"] = configured_url
        access_key = str(self._config.claw.ioa.access_key or "").strip()
        if access_key:
            result["ioa_access_key"] = access_key
        token = str(self._config.claw.ioa.token or "").strip()
        if token:
            result["ioa_token"] = token

        runtime = None
        if self._workspace_manager is not None:
            get_runtime_state = getattr(self._workspace_manager, "get_runtime_state", None)
            if callable(get_runtime_state) and self._workspace_name:
                runtime = get_runtime_state(self._workspace_name)
            else:
                runtime = self._workspace_manager.runtime_state
        if runtime is not None and str(getattr(runtime, "mode", "")) == "ioa" and runtime.port:
            host = self._client_host(runtime.host)
            result["ioa_base_url"] = f"http://{host}:{runtime.port}"
        return result

    def _tool_var_providers(self) -> list[Callable[[], dict[str, object]]]:
        """Return context-var providers for workspace tools."""
        return [self._ioa_tool_vars]

    def _tool_vars(self) -> dict[str, object]:
        """Build dynamic variables injected into workspace tools."""
        vars: dict[str, object] = {}
        for provider in self._tool_var_providers():
            provided = provider()
            if isinstance(provided, dict):
                vars.update(provided)
        return vars

    def instance_for_registry(
        self,
        *,
        instance: Instance | None = None,
        registry: Registry | None = None,
    ) -> Instance:
        """Return an Instance whose builtins match the given registry view.

        The default workspace instance is created from the base workspace
        registry. Registry-scoped MCP servers may expose a different filtered
        registry (for example craft-only additions). Those servers must use an
        Instance whose python_exec builtins were registered from the same
        registry, otherwise python_exec can miss tools that the server exposes.
        """
        source = instance or self._instance
        active_registry = registry or self._registry
        if source is self._instance and active_registry is self._registry:
            return self._instance
        return self._scoped_instance(source, registry=active_registry)

    def set_scheduler(self, scheduler: SessionScheduler) -> None:
        """Late-bind task scheduler (resolves chicken-and-egg dependency)."""
        self._scheduler = scheduler

    def set_event_bus(self, event_bus: EventBus | None) -> None:
        """Late-bind the active event bus used by tool context."""
        self._event_bus = event_bus

    @contextmanager
    def activate(
        self,
        *,
        instance: Instance | None = None,
        registry: Registry | None = None,
        request_context: RequestContext | None = None,
        tool_policy: ToolPolicy | None = None,
    ):
        """Context manager: activate this workspace's tool context.

        Sets context-local registry, MTP instance, and workspace vars.
        Yields the filtered registry for the caller to use.
        """
        from mtp.runtime import set_instance, reset_instance
        from mtp.runtime import set_exec_cwd, reset_exec_cwd
        from mtp.infra import set_context_registry, reset_context_registry

        project_root = (
            self._config_root.parent
            if self._config_root.name == AIDE_WORKSPACE_DIRNAME
            else None
        )
        effective_tool_policy = tool_policy or ToolPolicy()
        ctx = WorkspaceContext(
            workspace=self._workspace,
            project_root=project_root,
            workspace_name=self._workspace_name,
            workspace_manager=self._workspace_manager,
            cron_scheduler=self._cron_scheduler,
            event_bus=self._event_bus,
            task_scheduler=self._scheduler,
            vars=self._tool_vars(),
            request=request_context or RequestContext(),
            tool_policy=effective_tool_policy,
        )
        active_instance = instance or self._instance
        active_registry = registry or self._registry
        if effective_tool_policy.hidden_tools:
            from intent_core.runtime import tool_registrar

            active_registry = tool_registrar.registry_without_tools(
                active_registry,
                effective_tool_policy.hidden_tools,
            ) or active_registry
        if active_registry is not self._registry or effective_tool_policy.hidden_builtins:
            active_instance = self.instance_for_registry(
                instance=active_instance,
                registry=active_registry,
            )
            for name in effective_tool_policy.hidden_builtins:
                active_instance.builtins.pop(name, None)
                active_instance._user_ns.pop(name, None)
        ws_token = ctx.apply()
        mtp_token = set_instance(active_instance)
        exec_cwd = project_root or self._workspace
        previous_exec_cwd = active_instance._exec_cwd_override
        previous_context_registry = active_instance._context_registry
        previous_blocked_tool_names = active_instance._blocked_tool_names
        active_instance._context_registry = active_registry
        active_instance._blocked_tool_names = set(effective_tool_policy.hidden_builtins)
        active_instance.set_exec_cwd_override(exec_cwd)
        cwd_token = set_exec_cwd(exec_cwd)
        reg_token = set_context_registry(active_registry)
        ns_list = active_registry.list_namespaces()
        log.info(
            "activate: context registry set (%d ns: %s)",
            len(ns_list), ", ".join(sorted(ns_list)),
        )
        try:
            yield active_registry
        finally:
            reset_context_registry(reg_token)
            reset_exec_cwd(cwd_token)
            active_instance.set_exec_cwd_override(previous_exec_cwd)
            active_instance._context_registry = previous_context_registry
            active_instance._blocked_tool_names = previous_blocked_tool_names
            reset_instance(mtp_token)
            WorkspaceContext.restore(ws_token)

    def registry_for_template(self, template: str | None = None) -> Registry:
        """Return the registry visible to a pattern template.

        Tools are now controlled by workspace tools.yaml, not template name.
        """
        return self._registry

    @staticmethod
    def _create_isolated_registry() -> "Registry":
        """Start from a clone of the aide canonical builtin registry (mtp namespace)."""
        from intent_core.runtime.builtin_registry import clone_builtin_registry
        return clone_builtin_registry()

    @staticmethod
    def _default_tool_resource_names() -> list[str]:
        """Read builtin tool resource directories enabled for every workspace."""
        import yaml as _yaml
        from intent_claw.paths import builtin_resource_dir

        builtin_yaml = builtin_resource_dir("tools") / "_builtin.yaml"
        if not builtin_yaml.exists():
            return []
        data = _yaml.safe_load(builtin_yaml.read_text(encoding="utf-8")) or {}
        raw = data.get("builtin", [])
        return [str(item).strip() for item in raw if str(item).strip()] if isinstance(raw, list) else []

    @staticmethod
    def _all_builtin_tool_resource_names() -> list[str]:
        """Return every builtin tool resource directory that has an infra.yaml."""
        from intent_claw.paths import builtin_resource_dir

        tools_dir = builtin_resource_dir("tools")
        if not tools_dir.is_dir():
            return []
        return [
            path.name
            for path in sorted(tools_dir.iterdir())
            if path.is_dir() and (path / "infra.yaml").exists()
        ]

    @staticmethod
    def format_toolset_key(namespace: str, toolset: str) -> str:
        ns = namespace.strip()
        ts = toolset.strip()
        if not ns or not ts:
            raise ValueError("namespace and toolset must be non-empty")
        return f"{ns}/{ts}"

    @staticmethod
    def parse_toolset_key(value: str) -> tuple[str, str] | None:
        raw = str(value or "").strip()
        if "/" not in raw:
            return None
        namespace, toolset = raw.split("/", 1)
        namespace = namespace.strip()
        toolset = toolset.strip()
        if not namespace or not toolset:
            return None
        return namespace, toolset

    @classmethod
    def _read_workspace_toolsets(cls, config_root: Path) -> set[tuple[str, str]]:
        """Read workspace-enabled MTP toolsets as (namespace, toolset)."""
        import yaml as _yaml

        tools_file = config_root / "tools.yaml"
        if not tools_file.exists():
            return set()
        data = _yaml.safe_load(tools_file.read_text(encoding="utf-8")) or {}
        raw_toolsets = data.get("toolsets", [])
        if not isinstance(raw_toolsets, list):
            return set()

        result: set[tuple[str, str]] = set()
        for item in raw_toolsets:
            parsed = cls.parse_toolset_key(item) if isinstance(item, str) else None
            if parsed is not None:
                result.add(parsed)
        return result

    @classmethod
    def default_toolsets(cls) -> set[tuple[str, str]]:
        """Return namespace/toolset pairs enabled by default."""
        registry = WorkspaceToolManager._create_isolated_registry()
        locations = set(cls._registry_tool_locations(registry))
        for name in cls._default_tool_resource_names():
            before = cls._registry_tool_locations(registry)
            try:
                cls._load_tool_resources(registry, [name])
            except Exception:
                log.debug("Failed to inspect default tool resource: %s", name, exc_info=True)
                continue
            locations.update(cls._registry_tool_locations(registry) - before)
        return cls._toolsets_from_locations(locations)

    @classmethod
    def available_toolsets(cls) -> set[tuple[str, str]]:
        """Return all builtin namespace/toolset pairs available to workspaces."""
        registry = cls._create_isolated_registry()
        cls._load_tool_resources(registry, cls._all_builtin_tool_resource_names())
        return cls._registry_toolsets(registry)

    @classmethod
    def toolset_exists(cls, namespace: str, toolset: str) -> bool:
        parsed = cls.parse_toolset_key(cls.format_toolset_key(namespace, toolset))
        return parsed in cls.available_toolsets() if parsed is not None else False

    @classmethod
    def describe_available_tools(cls) -> list[dict[str, str]]:
        """Describe all builtin tools, including toolsets not enabled in a workspace."""
        registry = cls._create_isolated_registry()
        cls._load_tool_resources(registry, cls._all_builtin_tool_resource_names())
        cls.bind_config_ownership(cls._all_builtin_tool_resource_names(), registry)
        return registry.describe_tools()

    @staticmethod
    def _load_tool_resources(registry: "Registry", names: list[str]) -> None:
        """Load builtin tool resource directories from resources/tools/{name}/."""
        from mtp.infra import set_context_registry, reset_context_registry
        from intent_claw.paths import builtin_resource_dir
        from mtp.infra.models import load_infra as _load_infra
        from mtp.core.loader import load_all

        tools_dir = builtin_resource_dir("tools")
        token = set_context_registry(registry)
        try:
            for name in names:
                tool_dir = tools_dir / name
                infra_yaml = tool_dir / "infra.yaml"
                if not infra_yaml.exists():
                    log.warning("Tool resource '%s' not found: %s", name, tool_dir)
                    continue
                infra = _load_infra(infra_yaml)
                for entry in infra.python:
                    p = Path(entry.path)
                    if not p.is_absolute():
                        entry.path = str((tool_dir / p).resolve())
                load_all(infra, registry=registry, base=tool_dir, include_dynamic=False)
        finally:
            reset_context_registry(token)
        log.info(
            "Loaded tool resources: %s (%d namespaces)",
            ", ".join(names),
            len(registry.list_namespaces()),
        )

    def _load_tool_resource_with_tracking(
        self,
        name: str,
    ) -> set[tuple[str, str, str]]:
        before = self._registry_tool_locations(self._base_registry)
        self._load_tool_resources(self._base_registry, [name])
        after = self._registry_tool_locations(self._base_registry)
        return after - before

    @staticmethod
    def _load_workspace_local_tools(config_root: Path, registry: "Registry") -> set[tuple[str, str, str]]:
        """Load user-defined tools from workspace .aide/tools/*/infra.yaml."""
        from mtp.infra import set_context_registry, reset_context_registry
        from mtp.infra.models import load_infra as _load_infra
        from mtp.core.loader import load_all

        locations: set[tuple[str, str, str]] = set()
        ws_tools_dir = config_root / "tools"
        if not ws_tools_dir.is_dir():
            return locations
        token = set_context_registry(registry)
        try:
            for tool_dir in sorted(ws_tools_dir.iterdir()):
                if not tool_dir.is_dir():
                    continue
                infra_yaml = tool_dir / "infra.yaml"
                if not infra_yaml.exists():
                    continue
                before = WorkspaceToolManager._registry_tool_locations(registry)
                infra = _load_infra(infra_yaml)
                for entry in infra.python:
                    p = Path(entry.path)
                    if not p.is_absolute():
                        entry.path = str((tool_dir / p).resolve())
                load_all(infra, registry=registry, base=tool_dir, include_dynamic=False)
                after = WorkspaceToolManager._registry_tool_locations(registry)
                locations.update(after - before)
                log.info("Loaded workspace tool: %s", tool_dir.name)
        finally:
            reset_context_registry(token)
        return locations

    @staticmethod
    def bind_config_ownership(
        resource_names: list[str] | None = None,
        registry: "Registry | None" = None,
    ) -> None:
        """Bind config section ownership from tool resource infra.yaml declarations.

        Reads config_sections from each infra item and binds those sections to
        the registry toolset loaded by that item.
        """
        from intent_claw.paths import builtin_resource_dir
        from mtp.infra.models import load_infra as _load_infra
        from intent_config import ConfigOwner, config_manager

        tools_dir = builtin_resource_dir("tools")
        if resource_names is None:
            resource_names = [
                p.name for p in sorted(tools_dir.iterdir())
                if p.is_dir() and (p / "infra.yaml").exists()
            ]

        for resource_name in resource_names:
            infra_yaml = tools_dir / resource_name / "infra.yaml"
            if not infra_yaml.exists():
                continue
            try:
                infra = _load_infra(infra_yaml)
            except Exception:
                log.warning("Failed to load infra for config ownership: %s", infra_yaml, exc_info=True)
                continue
            for entry in infra.infras:
                for section_name in entry.config_sections:
                    spec = config_manager.get_section_spec(section_name)
                    if spec is None:
                        log.warning(
                            "Tool resource '%s' claims config section '%s' which does not exist",
                            resource_name,
                            section_name,
                        )
                        continue
                    ns, ts = WorkspaceToolManager._resolve_toolset_owner(
                        registry,
                        resource_name,
                        entry.name,
                    )
                    spec.owner = ConfigOwner(namespace=ns, toolset=ts)

    @staticmethod
    def _resolve_toolset_owner(
        registry: "Registry | None",
        resource_name: str,
        infra_name: str,
    ) -> tuple[str, str]:
        """Find the namespace and toolset name for an infra item."""
        if registry is not None:
            for ns_name in registry.list_namespaces():
                ns = registry.get_namespace(ns_name)
                if ns is not None and infra_name in ns.toolsets:
                    return ns_name, infra_name
        fallback = infra_name or resource_name
        return fallback, fallback

    @staticmethod
    def _registry_tool_locations(registry: "Registry") -> set[tuple[str, str, str]]:
        """Return concrete tool locations as (namespace, toolset, tool)."""
        locations: set[tuple[str, str, str]] = set()
        for ns_name in registry.list_namespaces():
            namespace = registry.get_namespace(ns_name)
            if namespace is None:
                continue
            for ts_name, toolset in namespace.toolsets.items():
                for tool_name in toolset.tools:
                    locations.add((ns_name, ts_name, tool_name))
        return locations

    @staticmethod
    def _toolsets_from_locations(locations: set[tuple[str, str, str]]) -> set[tuple[str, str]]:
        """Return namespace/toolset pairs from concrete tool locations."""
        return {
            (namespace, toolset)
            for namespace, toolset, _ in locations
            if toolset
        }

    @staticmethod
    def _registry_toolsets(registry: "Registry") -> set[tuple[str, str]]:
        toolsets: set[tuple[str, str]] = set()
        for ns_name in registry.list_namespaces():
            namespace = registry.get_namespace(ns_name)
            if namespace is None:
                continue
            for ts_name in namespace.toolsets:
                toolsets.add((ns_name, ts_name))
        return toolsets

    @staticmethod
    def _tool_filter_for_toolsets(
        registry: "Registry",
        toolsets: set[tuple[str, str]],
    ) -> ToolFilter:
        result: ToolFilter = {}
        for ns_name, ts_name in sorted(toolsets):
            namespace = registry.get_namespace(ns_name)
            if namespace is None:
                continue
            if ts_name not in namespace.toolsets:
                continue
            ns_rule = result.get(ns_name)
            if ns_rule is True:
                continue
            if not isinstance(ns_rule, dict):
                ns_rule = {}
                result[ns_name] = ns_rule
            ns_rule[ts_name] = True
        return result

    @staticmethod
    def _tool_names_for_toolsets(
        registry: "Registry",
        toolsets: set[tuple[str, str]],
    ) -> set[str]:
        names: set[str] = set()
        for ns_name, ts_name in toolsets:
            namespace = registry.get_namespace(ns_name)
            if namespace is None:
                continue
            toolset = namespace.toolsets.get(ts_name)
            if toolset is not None:
                names.update(toolset.tools)
        return names

    @staticmethod
    def _build_filtered_registry(
        config: AideConfig,
        base_registry: Registry,
        enabled_toolsets: set[tuple[str, str]],
    ) -> Registry:
        """Build a filtered registry based on workspace tool config."""
        from intent_core.runtime import tool_registrar

        tool_namespaces = config.claw.tool_namespaces
        registry = base_registry.filter(namespaces=tool_namespaces) if tool_namespaces else base_registry
        selected = WorkspaceToolManager._tool_filter_for_toolsets(registry, enabled_toolsets)
        return tool_registrar.filtered_registry(registry, selected) or registry

    def _build_instance(self, workspace: Path, registry: Registry) -> Instance:
        """Create an MTP Instance with workspace builtin functions."""
        from mtp.runtime import Instance

        instance = Instance(heap={})
        self._register_instance_tools(instance, registry)
        return instance

    @staticmethod
    def _register_instance_tools(instance: Instance, registry: Registry) -> None:
        """Register all registry-visible namespaces into an Instance."""
        from mtp.infra import reset_context_registry, set_context_registry

        token = set_context_registry(registry)
        try:
            # Use all registered namespaces (discovered dynamically, no hardcoded list)
            for ns_name in registry.list_namespaces():
                instance.use(ns_name)
            if registry.get_namespace("mtp") is not None:
                instance.use("mtp")
        finally:
            reset_context_registry(token)

    @classmethod
    def _scoped_instance(
        cls,
        source: Instance,
        *,
        registry: Registry,
    ) -> Instance:
        """Clone runtime state while rebinding tool builtins to ``registry``."""
        from mtp.runtime import Instance
        from intent_core.runtime import tool_registrar

        instance = Instance(
            heap=source.heap,
            notebook_path=source.notebook_path,
            exec_hook=source.exec_hook,
            description=source.description,
            tool_result_limit=source.tool_result_limit,
            session_id=source.session_id,
            notebook_mode=source.notebook_mode,
            serialize_exec=source.serialize_exec,
        )
        instance._shell = source._shell
        instance._notebook = source._notebook
        instance._locks = source._locks
        instance._exec_lock = source._exec_lock
        instance._held_locks = set(source._held_locks)
        instance.set_exec_cwd_override(source._exec_cwd_override)
        instance._context_registry = source._context_registry
        instance._blocked_tool_names = set(source._blocked_tool_names)
        instance._user_ns = dict(source._user_ns)

        # Drop any tool symbols copied from the source instance before
        # re-registering the target registry's tool view.
        stale_symbols = set(source.builtins.keys())
        stale_symbols.update(tool_registrar.tool_symbol_names(registry))
        for name in stale_symbols:
            instance._user_ns.pop(name, None)
        instance.builtins = {}
        cls._register_instance_tools(instance, registry)
        return instance
