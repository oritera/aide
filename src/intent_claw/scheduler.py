"""SessionScheduler — workspace-level execution engine with session serialization."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import TYPE_CHECKING

from intent_claw.models.execution import ExecutionRequest, ExecutorSpec, PatternExecutionSpec
from intent_claw.models.subagent import (
    ContextInheritance,
    DelegationContext,
    SubagentNotify,
    SubagentSpec,
    _current_delegation,
)

if TYPE_CHECKING:
    from intent_core.models.agent import AgentResponse
    from intent_claw.agent.loop import AgentLoop
    from intent_claw.models.task import TaskRecord
    from intent_claw.workspace.manager import WorkspaceManager

log = logging.getLogger(__name__)

_current_execution_scope_id: ContextVar[str | None] = ContextVar(
    "claw_workspace_execution_scope_id",
    default=None,
)


class QueueTimeoutError(TimeoutError):
    """Raised when a request cannot acquire the session lock in time."""


@dataclass(slots=True)
class _DeferredInput:
    request: ExecutionRequest
    queue_timeout: float | None
    execution_timeout: float | None
    result_future: asyncio.Future | None = None
    as_chat: bool = False


class _SpawnEntry:
    __slots__ = (
        "session_id",
        "asyncio_task",
        "description",
        "timeout",
        "status",
        "result",
        "spec",
        "parent_session_id",
        "parent_channel",
        "parent_task_id",
    )

    def __init__(
        self,
        session_id: str,
        asyncio_task: asyncio.Task,
        spec: SubagentSpec,
        *,
        parent_session_id: str = "",
        parent_channel: str = "",
        parent_task_id: str = "",
        description: str = "",
        timeout: float | None = None,
    ) -> None:
        self.session_id = session_id
        self.asyncio_task = asyncio_task
        self.description = description
        self.timeout = timeout
        self.status = "running"
        self.result: str | None = None
        self.spec = spec
        self.parent_session_id = parent_session_id
        self.parent_channel = parent_channel
        self.parent_task_id = parent_task_id


class SessionScheduler:
    """Workspace-local entrypoint that forces per-session serialization."""

    def __init__(
        self,
        name: str,
        agent_loop: "AgentLoop",
        workspace_manager: "WorkspaceManager",
    ) -> None:
        self._name = name
        self._agent_loop = agent_loop
        self._workspace_manager = workspace_manager
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main_task: asyncio.Task | None = None
        self._shutdown_signal: asyncio.Event | None = None
        self._tasks: dict[str, _SpawnEntry] = {}
        self._background: set[asyncio.Task] = set()
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._active_execution_scopes: set[str] = set()
        self._scope_owner_tasks: dict[str, asyncio.Task[object] | None] = {}
        self._deferred_inputs: dict[str, list[_DeferredInput]] = {}

    @property
    def agent_loop(self) -> "AgentLoop":
        return self._agent_loop

    @property
    def main_task(self) -> asyncio.Task | None:
        return self._main_task

    @property
    def bound_loop(self) -> asyncio.AbstractEventLoop | None:
        return self._loop

    def ensure_current_loop(self) -> None:
        self._ensure_loop()

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
            return loop
        if self._loop is loop:
            return loop
        if self._can_rebind_loop():
            self._session_locks.clear()
            self._loop = loop
            return loop
        raise RuntimeError(
            "SessionScheduler is bound to a different event loop; "
            "call shutdown() before reusing it."
        )

    def _can_rebind_loop(self) -> bool:
        if self._main_task is not None:
            return False
        if self._tasks:
            return False
        # Drop completed background tasks so idle executors can migrate to a
        # fresh event loop between tool invocations.
        self._background = {task for task in self._background if not task.done()}
        if self._background:
            return False
        # Session locks are loop-bound, but they can be recreated after a clean
        # handoff when no work is in flight.
        self._session_locks.clear()
        if self._active_execution_scopes:
            return False
        if self._deferred_inputs:
            return False
        return True

    def _get_session_lock(self, session_id: str) -> asyncio.Lock:
        self._ensure_loop()
        if session_id not in self._session_locks:
            self._session_locks[session_id] = asyncio.Lock()
        return self._session_locks[session_id]

    async def submit(
        self,
        request: ExecutionRequest,
        *,
        wait: bool = True,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
    ) -> "AgentResponse | None":
        """The single workspace execution entrypoint.  Returns AgentResponse."""
        self._ensure_loop()
        if not wait:
            task = asyncio.create_task(
                self._submit_inner(
                    request,
                    queue_timeout=queue_timeout,
                    execution_timeout=execution_timeout,
                ),
                name=f"submit:{self._name}:{request.channel}:{request.session_id}",
            )
            self._background.add(task)
            task.add_done_callback(self._on_background_done)
            return None
        return await self._submit_inner(
            request,
            queue_timeout=queue_timeout,
            execution_timeout=execution_timeout,
        )

    async def _submit_chat(
        self,
        request: ExecutionRequest,
        *,
        wait: bool = False,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
    ) -> "AgentResponse | None":
        """Run a plain chat turn in an existing session without task pattern routing."""
        self._ensure_loop()
        if not wait:
            task = asyncio.create_task(
                self._submit_chat_inner(
                    request,
                    queue_timeout=queue_timeout,
                    execution_timeout=execution_timeout,
                ),
                name=f"chat:{self._name}:{request.channel}:{request.session_id}",
            )
            self._background.add(task)
            task.add_done_callback(self._on_background_done)
            return None
        return await self._submit_chat_inner(
            request,
            queue_timeout=queue_timeout,
            execution_timeout=execution_timeout,
        )

    async def _submit_chat_inner(
        self,
        request: ExecutionRequest,
        *,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
    ) -> "AgentResponse":
        if request.resume_from_session:
            request.session_id = request.resume_from_session
        request.workspace_name = request.workspace_name or self._name
        if not request.trigger:
            request.trigger = request.source

        lock = self._get_session_lock(request.session_id)
        acquired = False
        scope_id = ""
        token: Token[str | None] | None = None
        deferred_inputs: list[_DeferredInput] = []
        try:
            if queue_timeout is None:
                await lock.acquire()
            else:
                await asyncio.wait_for(lock.acquire(), timeout=queue_timeout)
            acquired = True
        except asyncio.TimeoutError as exc:
            raise QueueTimeoutError(
                f"Timed out waiting for session lock {request.session_id}"
            ) from exc

        try:
            scope_id, token = self._enter_execution_scope()
            coro = self._agent_loop.handle_chat(request)
            if execution_timeout is not None:
                return await asyncio.wait_for(coro, timeout=execution_timeout)
            return await coro
        finally:
            if token is not None:
                deferred_inputs = self._close_execution_scope(scope_id, token)
            if acquired:
                lock.release()
            self._release_deferred_inputs(deferred_inputs)

    async def _submit_inner(
        self,
        request: ExecutionRequest,
        *,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
    ) -> "AgentResponse":
        from intent_core.models.agent import AgentResponse

        resolved = self._resolve_tasks(request)

        if len(resolved) == 1:
            return await self._execute_one(
                resolved[0], queue_timeout=queue_timeout,
                execution_timeout=execution_timeout,
            )

        # Fan-out: multiple tasks matched — execute in parallel
        results = await asyncio.gather(
            *(self._execute_one(pair, queue_timeout=queue_timeout,
                                execution_timeout=execution_timeout)
              for pair in resolved),
            return_exceptions=True,
        )
        # Return first successful result
        for r in results:
            if isinstance(r, AgentResponse):
                return r
        # All failed — re-raise first exception
        for r in results:
            if isinstance(r, BaseException):
                raise r
        return AgentResponse()

    async def _execute_one(
        self,
        request_task_pair: tuple[ExecutionRequest, "TaskRecord"],
        *,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
    ) -> "AgentResponse":
        """Execute a single resolved request with session locking.

        Applies task config and acquires lock before execution to prevent race conditions.
        """
        from intent_claw.session.identity import resolve_task_session_id

        request, task = request_task_pair

        pre_resolved_session_id = request.resolved_task_session_id.strip()

        if request.resume_from_session:
            request.session_id = request.resume_from_session or request.session_id
        elif pre_resolved_session_id:
            request.session_id = pre_resolved_session_id
        elif request.session_id:
            request.session_id = str(request.session_id)
        else:
            request.session_id = resolve_task_session_id(
                task,
            )

        # Acquire session lock before applying task config
        lock = self._get_session_lock(request.session_id)
        acquired = False
        deferred_inputs: list[_DeferredInput] = []
        scope_id = ""
        token: Token[str | None] | None = None
        execution_started = False
        try:
            if queue_timeout is None:
                await lock.acquire()
            else:
                await asyncio.wait_for(lock.acquire(), timeout=queue_timeout)
            acquired = True
        except asyncio.TimeoutError as exc:
            raise QueueTimeoutError(
                f"Timed out waiting for session lock {request.session_id}"
            ) from exc

        try:
            # Apply task config after acquiring lock
            self._apply_task(request, task)
            execution_started = True
            scope_id, token = self._enter_execution_scope()
            coro = self._agent_loop.handle(request)
            if execution_timeout is not None:
                result = await asyncio.wait_for(coro, timeout=execution_timeout)
            else:
                result = await coro
        except BaseException as exc:
            if execution_started:
                self._record_task_run(
                    task.id,
                    success=False,
                    error=self._error_message_from_exception(exc),
                )
            raise
        else:
            if execution_started:
                if not self._result_is_suspended(result):
                    error = self._error_message_from_result(result)
                    self._record_task_run(task.id, success=error is None, error=error)
            return result
        finally:
            if token is not None:
                deferred_inputs = self._close_execution_scope(scope_id, token)
            if acquired:
                lock.release()
            self._release_deferred_inputs(deferred_inputs)

    def _resolve_tasks(self, request: ExecutionRequest) -> list[tuple[ExecutionRequest, "TaskRecord"]]:
        """Resolve request to one or more (request, task) pairs.

        Returns pairs instead of modified requests so that session_id can be computed
        and locks acquired before applying task config.
        """
        from intent_claw.route.router import TaskRouter
        from intent_claw.session.identity import DEFAULT_TASK_NAME, resolve_task_session_id
        from intent_claw.task.store import TaskStore

        store = TaskStore()

        # Path 1: Explicit task_id
        if request.task_id:
            task = store.get(request.task_id)
            if task is None or not task.enabled:
                raise ValueError(f"Task {request.task_id!r} is not available")
            return [(request, task)]

        # Path 2: Route rules
        router = TaskRouter(self._name)
        task_ids = router.resolve(request)
        if task_ids:
            results: list[tuple[ExecutionRequest, "TaskRecord"]] = []
            for tid in task_ids:
                task = store.get(tid)
                if task and task.enabled:
                    r = request.model_copy(deep=True)
                    if request.session_id and not r.resolved_task_session_id and len(task_ids) > 1:
                        r.resolved_task_session_id = resolve_task_session_id(
                            task,
                            ingress_session_id=request.session_id,
                        )
                    results.append((r, task))
            if results:
                return results

        # Path 3: Default task
        default = store.get_by_name(self._name, DEFAULT_TASK_NAME)
        if default is None or not default.enabled:
            raise ValueError(
                f"No task resolved for workspace {self._name!r}; "
                f"define an explicit task, a matching route rule, or an enabled {DEFAULT_TASK_NAME!r} task"
            )
        return [(request, default)]

    def _apply_task(self, request: ExecutionRequest, task: "TaskRecord") -> None:
        """Inject the unified task execution spec into a request.

        Note: session_id is typically set in _execute_one before this is called,
        but we keep a fallback for safety.
        """
        project_id = str(request.metadata.get("project_id") or "")
        if not project_id and self._name.startswith("project-"):
            project_id = self._name.removeprefix("project-")
        if project_id:
            request.metadata["project_id"] = project_id

        request.execution = self._execution_spec_for_request(request.execution, task)
        request.task_id = task.id
        if not request.executor.is_explicit():
            task_executor = task.executor_spec
            if task_executor.is_explicit():
                request.executor = task_executor
            elif request.parent_executor.is_explicit():
                request.executor = request.parent_executor

        request.task_name = task.name
        request.task_pattern = task.pattern
        request.workspace_name = self._name
        if not request.trigger:
            request.trigger = request.source

        if request.ingress_kind != "internal":
            request.publish_outbound = request.publish_outbound or task.publish_outbound

    @staticmethod
    def _execution_spec_for_request(
        request_execution: PatternExecutionSpec | None,
        task: "TaskRecord",
    ) -> PatternExecutionSpec:
        task_execution = task.to_execution_spec()
        if request_execution is None:
            return task_execution
        updates: dict[str, object] = {}
        if request_execution.runtime_location != "auto":
            updates["runtime_location"] = request_execution.runtime_location
        if request_execution.skills:
            updates["skills"] = list(dict.fromkeys(request_execution.skills))
        return task_execution.model_copy(update=updates)

    @staticmethod
    def _error_message_from_result(result: "AgentResponse") -> str | None:
        error = result.error
        if error:
            return error.strip()
        return None

    @staticmethod
    def _result_is_suspended(result: "AgentResponse") -> bool:
        return result.status == "suspended"

    @staticmethod
    def _error_message_from_exception(exc: BaseException) -> str:
        message = str(exc).strip()
        return message or exc.__class__.__name__

    def _record_task_run(
        self,
        task_id: str,
        *,
        success: bool,
        error: str | None = None,
    ) -> None:
        from intent_claw.task.store import TaskStore

        try:
            TaskStore().update_last_run(task_id, success=success, error=error)
        except Exception:
            log.exception("Failed to update run status for task %s", task_id)

    def start_loop(self) -> asyncio.Task:
        self._ensure_loop()
        if self._main_task is not None and not self._main_task.done():
            return self._main_task
        self._shutdown_signal = asyncio.Event()
        self._main_task = asyncio.create_task(
            self._run_lifecycle(),
            name=f"ws-loop:{self._name}",
        )
        return self._main_task

    async def _run_lifecycle(self) -> None:
        try:
            if self._shutdown_signal is None:
                return
            await self._shutdown_signal.wait()
        except asyncio.CancelledError:
            pass

    async def submit_input(
        self,
        request: ExecutionRequest,
        *,
        wait: bool = False,
        queue_timeout: float | None = None,
        execution_timeout: float | None = None,
        publish_event: bool = True,
    ) -> "AgentResponse | None":
        """Submit a new session input turn through the executor ingress boundary."""
        if publish_event:
            self._publish_inbound_event(request)
        as_chat = request.interaction_mode == "chat"
        scope_id = _current_execution_scope_id.get()
        if scope_id and scope_id in self._active_execution_scopes:
            return await self._defer_input(
                scope_id,
                request,
                wait=wait,
                queue_timeout=queue_timeout,
                execution_timeout=execution_timeout,
                as_chat=as_chat,
            )
        if as_chat:
            return await self._submit_chat(
                request,
                wait=wait,
                queue_timeout=queue_timeout,
                execution_timeout=execution_timeout,
            )
        return await self.submit(
            request,
            wait=wait,
            queue_timeout=queue_timeout,
            execution_timeout=execution_timeout,
        )

    def _enter_execution_scope(self) -> tuple[str, Token[str | None]]:
        self._ensure_loop()
        scope_id = uuid.uuid4().hex
        self._active_execution_scopes.add(scope_id)
        self._scope_owner_tasks[scope_id] = asyncio.current_task()
        return scope_id, _current_execution_scope_id.set(scope_id)

    def _close_execution_scope(
        self,
        scope_id: str,
        token: Token[str | None],
    ) -> list[_DeferredInput]:
        _current_execution_scope_id.reset(token)
        self._active_execution_scopes.discard(scope_id)
        self._scope_owner_tasks.pop(scope_id, None)
        return self._deferred_inputs.pop(scope_id, [])

    async def _defer_input(
        self,
        scope_id: str,
        request: ExecutionRequest,
        *,
        wait: bool,
        queue_timeout: float | None,
        execution_timeout: float | None,
        as_chat: bool = False,
    ) -> "AgentResponse | None":
        future: asyncio.Future | None = None
        if wait:
            owner_task = self._scope_owner_tasks.get(scope_id)
            if owner_task is asyncio.current_task():
                raise RuntimeError(
                    "submit_input(wait=True) cannot block the active execution scope; "
                    "submit with wait=False or await from another task"
                )
            future = self._ensure_loop().create_future()
        entry = _DeferredInput(
            request=request,
            queue_timeout=queue_timeout,
            execution_timeout=execution_timeout,
            result_future=future,
            as_chat=as_chat,
        )
        self._deferred_inputs.setdefault(scope_id, []).append(entry)
        if future is None:
            return None
        return await asyncio.shield(future)

    def _release_deferred_inputs(self, deferred_inputs: list[_DeferredInput]) -> None:
        for deferred in deferred_inputs:
            task = asyncio.create_task(
                self._dispatch_deferred_input(deferred),
                name=f"submit-input:{self._name}:{deferred.request.channel}:{deferred.request.session_id}",
            )
            self._background.add(task)
            task.add_done_callback(self._on_background_done)

    async def _dispatch_deferred_input(self, deferred: _DeferredInput) -> None:
        try:
            if deferred.as_chat:
                result = await self._submit_chat(
                    deferred.request,
                    wait=True,
                    queue_timeout=deferred.queue_timeout,
                    execution_timeout=deferred.execution_timeout,
                )
            else:
                result = await self.submit(
                    deferred.request,
                    wait=True,
                    queue_timeout=deferred.queue_timeout,
                    execution_timeout=deferred.execution_timeout,
                )
        except BaseException as exc:
            if deferred.result_future is not None and not deferred.result_future.done():
                deferred.result_future.set_exception(exc)
                return
            raise
        if deferred.result_future is not None and not deferred.result_future.done():
            deferred.result_future.set_result(result)

    def _publish_inbound_event(self, request: ExecutionRequest) -> None:
        bus = self._agent_loop.event_bus
        if bus is None:
            return

        from intent_core.models.event import ClawInboundEvent, EventRequestContext

        metadata = dict(request.metadata)
        sender_id = str(metadata.pop("sender_id", "user") or "user")
        raw_media = metadata.pop("media", [])
        media = [str(item) for item in raw_media] if isinstance(raw_media, list) else []
        event = ClawInboundEvent(
            channel=request.channel,
            sender_id=sender_id,
            session_id=request.session_id,
            content=request.content,
            media=media,
            metadata=metadata,
        )
        event.bind_request_context(EventRequestContext(
            channel=request.channel,
            session_id=request.session_id,
            task_id=request.task_id,
            trigger=request.trigger,
            workspace_name=request.workspace_name,
            task_name=request.task_name,
            task_pattern=request.task_pattern,
            metadata=metadata,
            publish_outbound=request.publish_outbound,
        ))
        bus.publish(event, detached=True)

    def _on_background_done(self, task: asyncio.Task) -> None:
        self._background.discard(task)
        if not task.cancelled() and task.exception():
            log.error("Background task failed for workspace '%s': %s", self._name, task.exception())

    # ── Subagent spawning ─────────────────────────────────────────────

    def _check_delegation_allowed(self) -> None:
        """Raise if the current request forbids delegation."""
        from intent_claw.tools.context import get_allow_delegation

        if not get_allow_delegation():
            raise RuntimeError(
                "Delegation is not allowed on this turn (e.g. notification turn). "
                "Process the result and return."
            )

    async def spawn(
        self,
        prompt: str = "",
        *,
        spec: SubagentSpec | None = None,
        description: str = "",
        timeout: float | None = None,
    ) -> str:
        """Spawn a sub-agent. Returns child session_id.

        Safe to call from any event loop — when the caller is on a different
        loop (e.g. MTP's background loop during python_exec), the work is
        transparently dispatched to the SessionScheduler's bound loop.
        """
        self._check_delegation_allowed()
        if spec is None:
            spec = SubagentSpec(
                prompt=prompt,
                description=description,
                timeout=timeout,
            )
        elif not spec.prompt and prompt:
            spec = spec.model_copy(update={"prompt": prompt})

        if self._is_cross_loop():
            return await self._run_on_bound_loop(self.spawn, spec=spec)

        self._ensure_loop()

        child_session_id = uuid.uuid4().hex
        desc = spec.description or spec.prompt[:60]
        parent_session_id, parent_channel, parent_task_id = self._get_parent_context()

        asyncio_task = asyncio.ensure_future(
            self._run_spawn(spec, child_session_id, parent_session_id=parent_session_id)
        )

        self._tasks[child_session_id] = _SpawnEntry(
            child_session_id,
            asyncio_task,
            spec,
            parent_session_id=parent_session_id,
            parent_channel=parent_channel,
            parent_task_id=parent_task_id,
            description=desc,
            timeout=spec.timeout,
        )

        log.info(
            "Started child session %s for workspace %s: %s",
            child_session_id,
            self._name,
            desc,
        )
        return child_session_id

    async def _run_on_bound_loop(self, coro_factory, *args, **kwargs):
        """Run a coroutine on the WE's bound loop from a foreign loop.

        Used when python_exec (MTP bg loop) calls scheduler methods that
        must execute on the WE's main loop (Loop A) where asyncio objects live.
        """
        import concurrent.futures

        assert self._loop is not None
        future: concurrent.futures.Future = concurrent.futures.Future()

        async def _do() -> None:
            try:
                result = await coro_factory(*args, **kwargs)
                future.set_result(result)
            except Exception as exc:
                future.set_exception(exc)

        self._loop.call_soon_threadsafe(asyncio.ensure_future, _do())
        while not future.done():
            await asyncio.sleep(0.05)
        return future.result()

    def _is_cross_loop(self) -> bool:
        """Return True if the current running loop differs from the bound loop."""
        if self._loop is None:
            return False
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            return False
        return current is not self._loop

    def peek(self, session_id: str, *, consume: bool = False) -> tuple[str, str | None]:
        entry = self._tasks.get(session_id)
        if entry is None:
            return ("unknown", None)
        if entry.status == "running":
            return ("running", None)
        return (entry.status, entry.result)

    def poll(self, session_id: str) -> tuple[str, str | None]:
        return self.peek(session_id, consume=True)

    def snapshot(self, session_id: str):
        """Return the current stable snapshot for a child session."""
        from intent_claw.models.subagent import SubagentSnapshot

        entry = self._tasks.get(session_id)
        if entry is None:
            return SubagentSnapshot(
                session_id=session_id,
                status="unknown",
                error=f"Unknown sub-agent session: {session_id}",
            )

        result = entry.result or ""
        error = result if entry.status in {"failed", "timed_out", "cancelled"} else ""
        return SubagentSnapshot(
            session_id=entry.session_id,
            parent_session_id=entry.parent_session_id,
            status=entry.status,
            description=entry.description,
            result=result if entry.status == "completed" else "",
            error=error,
        )

    async def wait_for_snapshot(self, session_id: str, *, timeout: float | None = None):
        """Wait for a child session to settle, then return its stable snapshot."""
        if self._is_cross_loop():
            return await self._run_on_bound_loop(
                self.wait_for_snapshot, session_id, timeout=timeout,
            )

        entry = self._tasks.get(session_id)
        if entry is None:
            return self.snapshot(session_id)

        try:
            if timeout is not None:
                await asyncio.wait_for(asyncio.shield(entry.asyncio_task), timeout=timeout)
            else:
                await asyncio.shield(entry.asyncio_task)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass

        return self.snapshot(session_id)

    def cancel(self, session_id: str) -> bool:
        entry = self._tasks.get(session_id)
        if entry is None or entry.asyncio_task.done():
            return False
        entry.asyncio_task.cancel()
        return True

    def list_spawned(self):
        """List all tracked child sessions as stable snapshots."""
        return [self.snapshot(e.session_id) for e in self._tasks.values()]

    async def _run_spawn(
        self,
        spec: SubagentSpec,
        child_session_id: str,
        *,
        parent_session_id: str,
    ) -> None:
        """Execute a subagent in the same workspace."""
        entry = self._tasks.get(child_session_id)
        t0 = time.monotonic()

        delegation = self._build_delegation_context(spec)
        delegation_token = _current_delegation.set(delegation)

        self._publish_subagent_event(
            "spawned",
            child_session_id,
            parent_session_id=parent_session_id,
            spec=spec,
        )

        status = "completed"
        result_text = ""
        error_text = ""
        agent_result: AgentResponse | None = None
        reraise: BaseException | None = None

        try:
            agent_result = await self._run_child(spec, child_session_id, parent_session_id)
            result_text = agent_result.to_markdown()
        except asyncio.TimeoutError:
            status = "timed_out"
            result_text = f"Sub-agent session timed out after {spec.timeout}s"
        except asyncio.CancelledError as exc:
            status = "cancelled"
            result_text = f"Sub-agent session cancelled: {child_session_id}"
            reraise = exc
        except Exception as exc:
            status = "failed"
            result_text = f"Sub-agent session error: {exc}"
            error_text = str(exc)
        finally:
            _current_delegation.reset(delegation_token)

        # Update entry state
        if entry is not None:
            entry.status = status
            entry.result = result_text

        # Publish result event + notification
        self._publish_subagent_event(
            "result",
            child_session_id,
            parent_session_id=parent_session_id,
            status=status,
            agent_result=agent_result,
            error=error_text,
            elapsed=time.monotonic() - t0,
        )
        await self._submit_subagent_notification(child_session_id)

        if reraise is not None:
            raise reraise

    async def _run_child(
        self,
        spec: SubagentSpec,
        child_session_id: str,
        parent_session_id: str,
    ) -> "AgentResponse":
        """Run child agent in the same workspace with its own execution scope."""
        sub_loop = self._workspace_manager.create_sub_agent_loop(
            self._agent_loop.workspace,
            config_root=self._agent_loop.config_root,
            scheduler=self,
        )
        scope_id, token = self._enter_execution_scope()
        deferred_inputs: list[_DeferredInput] = []
        try:
            request = self._build_child_request(spec, child_session_id, parent_session_id)
            resolved = self._resolve_tasks(request)
            req, task = resolved[0]
            self._apply_task(req, task)

            self._publish_subagent_event(
                "status",
                child_session_id,
                parent_session_id=parent_session_id,
                status="running",
            )

            coro = sub_loop.handle(req)
            if spec.timeout is not None:
                return await asyncio.wait_for(coro, timeout=spec.timeout)
            return await coro
        finally:
            try:
                await sub_loop.cleanup()
            except Exception as e:
                log.debug("Sub-loop cleanup failed for child session %s: %s", child_session_id, e)
            deferred_inputs = self._close_execution_scope(scope_id, token)
            self._release_deferred_inputs(deferred_inputs)

    def _build_child_request(
        self,
        spec: SubagentSpec,
        child_session_id: str,
        parent_session_id: str,
    ) -> ExecutionRequest:
        """Build the ExecutionRequest for a child agent."""
        metadata: dict[str, object] = {
            "parent_workspace": self._name,
        }
        if spec.role:
            metadata["subagent_role"] = spec.role

        request = ExecutionRequest(
            source="subagent",
            ingress_kind="internal",
            channel="subagent",
            session_id=child_session_id,
            content=spec.prompt,
            executor=ExecutorSpec.inherit(),
            parent_executor=self._parent_executor(),
            trigger="subagent",
            parent_session_id=parent_session_id,
            metadata=metadata,
        )

        # Resolve role → task_id if provided
        if spec.task_id:
            request.task_id = spec.task_id
        elif spec.role:
            from intent_claw.task.store import TaskStore
            task_record = TaskStore().get_by_name(self._name, spec.role)
            if task_record is not None:
                request.task_id = task_record.id

        return request

    def _parent_executor(self) -> ExecutorSpec:
        from intent_claw.tools.context import get_executor

        executor = get_executor()
        if executor is None:
            return ExecutorSpec.inherit()
        return executor

    def _get_parent_context(self) -> tuple[str, str, str]:
        """Extract (session_id, channel, task_id) from the current tool context."""
        from intent_claw.tools.context import get_channel, get_session_id, get_task_id

        return (get_session_id() or "", get_channel() or "", get_task_id())

    def _build_delegation_context(self, spec: SubagentSpec) -> DelegationContext:
        """Build DelegationContext based on context_inheritance mode."""
        if spec.context_inheritance == ContextInheritance.NONE:
            return DelegationContext()

        # SUMMARY mode: inline brief from spec fields
        parts: list[str] = []
        if spec.description:
            parts.append(f"Task: {spec.description}")
        if spec.role:
            parts.append(f"Role: {spec.role}")
        if spec.timeout:
            parts.append(f"Timeout: {spec.timeout}s")
        return DelegationContext(delegation_brief="\n".join(parts) if parts else None)

    def _publish_subagent_event(
        self,
        kind: str,
        child_session_id: str,
        *,
        parent_session_id: str = "",
        spec: SubagentSpec | None = None,
        status: str = "",
        agent_result: "AgentResponse | None" = None,
        error: str = "",
        elapsed: float = 0.0,
    ) -> None:
        """Publish subagent lifecycle event to parent session."""
        bus = self._agent_loop.event_bus
        if bus is None:
            return

        if kind == "spawned" and spec is not None:
            from intent_core.models.event import SubagentSpawnedEvent
            bus.publish(SubagentSpawnedEvent(
                session_id=child_session_id,
                parent_session_id=parent_session_id,
                role=spec.role,
                description=spec.description,
                spec_json=spec.model_dump_json(),
            ))
        elif kind == "status":
            from intent_core.models.event import SubagentStatusEvent
            bus.publish(SubagentStatusEvent(
                session_id=child_session_id,
                parent_session_id=parent_session_id,
                status=status,
            ))
        elif kind == "result":
            from intent_core.models.event import SubagentResultEvent
            bus.publish(SubagentResultEvent(
                session_id=child_session_id,
                parent_session_id=parent_session_id,
                status=status,
                summary=(agent_result.summary or "") if agent_result else "",
                message=((agent_result.message or "")[:2000]) if agent_result else "",
                error=error or ((agent_result.error or "") if agent_result else ""),
                elapsed_seconds=elapsed,
            ))

    async def _submit_subagent_notification(self, child_session_id: str) -> None:
        """Route a terminal child snapshot back into the parent as a new input turn."""
        entry = self._tasks.get(child_session_id)
        if entry is None or entry.spec.notify != SubagentNotify.COMPLETION:
            return
        if not entry.parent_session_id or not entry.parent_channel:
            return

        snapshot = self.snapshot(child_session_id)
        request = ExecutionRequest(
            source="subagent",
            ingress_kind="internal",
            channel=entry.parent_channel,
            session_id=entry.parent_session_id,
            content=snapshot.notification_content(),
            trigger="subagent_notification",
            publish_outbound=False,
            allow_delegation=False,
            task_id=entry.parent_task_id,
            metadata={
                "sender_id": f"subagent:{child_session_id}",
                "media": [],
                "subagent_session_id": child_session_id,
                "subagent_status": snapshot.status,
            },
        )
        await self.submit_input(request, wait=False)

    async def shutdown(self) -> None:
        if self._shutdown_signal is not None:
            self._shutdown_signal.set()
        if self._main_task and not self._main_task.done():
            self._main_task.cancel()
            try:
                await self._main_task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                log.debug("Unexpected error awaiting main task shutdown: %s", e)

        tracked_tasks = [e.asyncio_task for e in self._tasks.values()]
        all_tasks = tracked_tasks + list(self._background)
        for task in all_tasks:
            if not task.done():
                task.cancel()
        if all_tasks:
            await asyncio.gather(*all_tasks, return_exceptions=True)

        for deferred_entries in self._deferred_inputs.values():
            for deferred in deferred_entries:
                if deferred.result_future is not None and not deferred.result_future.done():
                    deferred.result_future.cancel()

        self._tasks.clear()
        self._background.clear()
        self._session_locks.clear()
        self._active_execution_scopes.clear()
        self._scope_owner_tasks.clear()
        self._deferred_inputs.clear()
        self._main_task = None
        self._shutdown_signal = None
        self._loop = None
        log.info("Executor for workspace '%s' shut down", self._name)
