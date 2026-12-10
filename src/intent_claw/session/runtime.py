"""Session-scoped runtime instance management."""

from __future__ import annotations

import logging

from intent_claw.models.execution import PatternExecutionSpec
from intent_claw.session.manager import SessionManager
from intent_core.runtime.instance_port import RuntimeInstance
from mtp.infra.registry import Registry
from mtp.runtime import ExecHook

log = logging.getLogger(__name__)


class SessionRuntimeManager:
    """Resolve and cache runtime instances for workspace sessions."""

    def __init__(
        self,
        sessions: SessionManager,
        *,
        registry: Registry | None = None,
        sandbox_base_url: str | None = None,
        exec_hook: ExecHook | None = None,
    ) -> None:
        self._sessions = sessions
        self._registry = registry
        if sandbox_base_url:
            log.warning(
                "Ignoring legacy session sandbox base URL; sandbox execution "
                "is worker-level only.",
            )
        self._exec_hook = exec_hook
        self._local_instances: dict[str, RuntimeInstance] = {}

    def resolve(
        self,
        session_id: str,
        *,
        execution: PatternExecutionSpec | None = None,
    ) -> RuntimeInstance:
        self._resolve_location(execution)
        if execution is not None and execution.instance_scope == "request":
            return self._build_local_instance(session_id, execution=execution)

        cache = self._local_instances
        instance = cache.get(session_id)
        if instance is None:
            instance = self._build_local_instance(session_id, execution=execution)
            cache[session_id] = instance

        self._configure_instance(instance, session_id, execution=execution)
        return instance

    async def close_session(self, session_id: str) -> None:
        instance = self._local_instances.pop(session_id, None)
        if instance is not None:
            await instance.aclose()

    async def close_all(self) -> None:
        for session_id in list(self._local_instances):
            await self.close_session(session_id)

    def _resolve_location(self, execution: PatternExecutionSpec | None) -> str:
        requested = execution.runtime_location if execution is not None else "auto"
        if requested == "auto":
            return "local"
        if requested == "sandbox":
            raise RuntimeError(
                "runtime_location='sandbox' is no longer supported for "
                "individual task/pattern execution; run `aide worker --sandbox`.",
            )
        if requested == "local":
            return "local"
        raise RuntimeError(f"Unsupported runtime_location={requested!r}")

    def _build_local_instance(
        self,
        session_id: str,
        *,
        execution: PatternExecutionSpec | None,
    ) -> RuntimeInstance:
        from mtp.infra import reset_context_registry, set_context_registry
        from mtp.runtime import Instance

        instance = Instance(heap={})
        token = set_context_registry(self._registry) if self._registry is not None else None
        try:
            if self._registry is not None:
                for namespace in self._registry.list_namespaces():
                    try:
                        instance.use(namespace)
                    except Exception:
                        log.debug("Failed to register namespace %s on session runtime", namespace, exc_info=True)
        finally:
            if token is not None:
                reset_context_registry(token)

        if self._exec_hook is not None and instance.exec_hook is None:
            instance.exec_hook = self._exec_hook
        self._configure_instance(instance, session_id, execution=execution)
        return instance

    def _configure_instance(
        self,
        instance: RuntimeInstance,
        session_id: str,
        *,
        execution: PatternExecutionSpec | None,
    ) -> None:
        notebook_mode = execution.notebook_mode if execution is not None else "session"
        concurrency_mode = execution.concurrency_mode if execution is not None else "serialized"

        instance.notebook_mode = notebook_mode
        if notebook_mode == "off":
            instance.set_notebook_path(None)
        else:
            instance.set_notebook_path(str(self._sessions.notebook_path(session_id)))

        instance.serialize_exec = concurrency_mode != "parallel"
        instance.session_id = session_id
