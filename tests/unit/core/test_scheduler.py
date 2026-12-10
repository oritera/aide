"""Tests for SessionScheduler — real async, zero mocks."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from intent_core.models.agent import AgentResponse
from intent_core.models.event import ClawInboundEvent
from intent_claw.models.execution import ExecutionRequest, ExecutorSpec, PatternExecutionSpec
from intent_claw.models.runtime import RequestContext
from intent_claw.models.subagent import SubagentNotify, SubagentSpec
from intent_claw.models.task import TaskRecord
from intent_claw.context import _current_request
from intent_claw.scheduler import SessionScheduler

_DEFAULT_EXECUTION = object()


class FakeInputChannel:
    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()

    async def wait_for_input(self):
        return await self.queue.get()


class FakeEventBus:
    def __init__(self) -> None:
        self._input = FakeInputChannel()
        self.published: list[tuple[object, bool]] = []

    def create_input_channel(self):
        return self._input

    def publish(self, event, *, detached: bool = False) -> None:
        self.published.append((event, detached))
        return None

    def subscribe(self, *args, **kwargs) -> None:
        return None

    def unsubscribe(self, *args, **kwargs) -> None:
        return None

    def subscribe_all(self, *args, **kwargs) -> None:
        return None

    def unsubscribe_all(self, *args, **kwargs) -> None:
        return None


class FakeAgentLoop:
    """Real async agent loop for testing — no mocks."""

    def __init__(self, workspace=None, *, response="ok", delay=0, error=None, event_bus=None):
        self.workspace = workspace or Path("/fake")
        self.config_root = self.workspace
        self.response = response
        self.delay = delay
        self.error = error
        self.cleaned_up = False
        self.handle_calls: list[ExecutionRequest] = []
        self.event_bus = event_bus

    async def handle(self, request: ExecutionRequest) -> AgentResponse:
        self.handle_calls.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        if isinstance(self.response, AgentResponse):
            return self.response
        return AgentResponse(message=self.response)

    async def cleanup(self):
        self.cleaned_up = True


class FakeWorkspaceManager:
    """Workspace manager that yields fake sub-loops."""

    def __init__(self, *, sub_loop=None, sub_loop_factory=None):
        self._sub_loop = sub_loop
        self._sub_loop_factory = sub_loop_factory
        self.created_loops: list[FakeAgentLoop] = []

    def create_sub_agent_loop(self, workspace, *, config_root=None, scheduler=None):
        if self._sub_loop_factory:
            loop = self._sub_loop_factory()
        elif self._sub_loop:
            loop = self._sub_loop
        else:
            loop = FakeAgentLoop(workspace)
        self.created_loops.append(loop)
        return loop


def _make_task_record(**overrides) -> TaskRecord:
    defaults = dict(
        id="task-1",
        name="test-task",
        workspace="test-ws",
        description="",
        task_dir="",
        task_md="Analyze the current project.",
        session_mode="persistent",
        executor="",
        pattern="ralphloop",
        max_steps=4,
        context_mode="continuous",
        node_context={},
        publish_outbound=False,
        cron_expr="",
        enabled=True,
        created_at="",
        updated_at="",
        run_count=0,
        error_count=0,
        last_run_at=None,
        last_error=None,
    )
    defaults.update(overrides)
    return TaskRecord(**defaults)


@pytest.fixture(autouse=True)
def _stub_task_store(monkeypatch):
    class FakeTaskStore:
        def get(self, task_id: str):
            if task_id == "task-explicit":
                return _make_task_record(
                    id=task_id,
                    name="explicit-task",
                    workspace="test-ws",
                    publish_outbound=True,
                )
            if task_id.startswith("default-task:"):
                workspace = task_id.split(":", 1)[1]
                return _make_task_record(
                    id=task_id,
                    name="__default__",
                    workspace=workspace,
                )
            return None

        def get_by_name(self, workspace: str, name: str):
            if name == "__default__":
                return _make_task_record(
                    id=f"default-task:{workspace}",
                    name=name,
                    workspace=workspace,
                )
            return None

        def update_last_run(
            self,
            task_id: str,
            success: bool = True,
            error: str | None = None,
        ) -> None:
            return None

    monkeypatch.setattr("intent_claw.task.store.TaskStore", lambda: FakeTaskStore())


def _make_request(
    content: str = "go",
    *,
    channel: str = "test",
    session_id: str = "test",
    publish_outbound: bool = False,
    execution: PatternExecutionSpec | None | object = _DEFAULT_EXECUTION,
) -> ExecutionRequest:
    return ExecutionRequest(
        source="test",
        channel=channel,
        session_id=session_id,
        content=content,
        publish_outbound=publish_outbound,
        execution=PatternExecutionSpec() if execution is _DEFAULT_EXECUTION else execution,
    )


def _make_scheduler(
    *,
    response="ok",
    delay=0,
    error=None,
    sub_loop=None,
    sub_loop_factory=None,
    event_bus=None,
):
    main_loop = FakeAgentLoop(response=response, delay=delay, error=error, event_bus=event_bus)
    if sub_loop_factory:
        mgr = FakeWorkspaceManager(sub_loop_factory=sub_loop_factory)
    elif sub_loop:
        mgr = FakeWorkspaceManager(sub_loop=sub_loop)
    else:
        mgr = FakeWorkspaceManager(
            sub_loop_factory=lambda: FakeAgentLoop(response=response, delay=delay, error=error),
        )
    return SessionScheduler("test-ws", main_loop, mgr), mgr


class TestSpawnLifecycle:
    @pytest.mark.asyncio
    async def test_poll_running_then_completed(self):
        scheduler, _ = _make_scheduler(delay=0.1)
        sid = await scheduler.spawn("hello")
        assert isinstance(sid, str)

        status, result = scheduler.poll(sid)
        assert status == "running"
        assert result is None

        await scheduler.wait_for_snapshot(sid)
        status, result = scheduler.poll(sid)
        assert status == "completed"
        assert result == "ok"

        status, result = scheduler.poll(sid)
        assert status == "completed"
        assert result == "ok"
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_await_returns_snapshot(self):
        scheduler, _ = _make_scheduler(response="the answer is 42")
        sid = await scheduler.spawn("question")
        snapshot = await scheduler.wait_for_snapshot(sid)
        assert snapshot.result == "the answer is 42"
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_error_captured_as_failed(self):
        scheduler, _ = _make_scheduler(error=RuntimeError("LLM timeout"))
        sid = await scheduler.spawn("fail")
        snapshot = await scheduler.wait_for_snapshot(sid)
        assert snapshot.status == "failed"
        status, result = scheduler.poll(sid)
        assert status == "failed"
        assert "LLM timeout" in result
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_sub_loop_cleanup_called(self):
        sub = FakeAgentLoop(response="done")
        scheduler, _ = _make_scheduler(sub_loop=sub)
        sid = await scheduler.spawn("go")
        await scheduler.wait_for_snapshot(sid)
        assert sub.cleaned_up is True
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_completed_result_is_re_readable(self):
        scheduler, _ = _make_scheduler(response="once")
        sid = await scheduler.spawn("go")
        await scheduler.wait_for_snapshot(sid)
        s1, r1 = scheduler.poll(sid)
        assert s1 == "completed" and r1 == "once"
        s2, r2 = scheduler.poll(sid)
        assert s2 == "completed" and r2 == "once"
        await scheduler.shutdown()


class TestTaskApplication:
    def test_apply_task_sets_task_executor_when_request_has_none(self):
        scheduler, _ = _make_scheduler()
        request = _make_request()
        task = _make_task_record(executor="codex")

        scheduler._apply_task(request, task)

        assert request.executor == ExecutorSpec.named("codex")

    def test_apply_task_preserves_existing_executor_override(self):
        scheduler, _ = _make_scheduler()
        request = _make_request()
        request.executor = ExecutorSpec.named("claude-code")
        task = _make_task_record(executor="codex")

        scheduler._apply_task(request, task)

        assert request.executor == ExecutorSpec.named("claude-code")

    def test_apply_task_inherits_parent_executor_when_task_has_none(self):
        scheduler, _ = _make_scheduler()
        request = _make_request()
        request.parent_executor = ExecutorSpec.named("codex")
        task = _make_task_record(executor="")

        scheduler._apply_task(request, task)

        assert request.executor == ExecutorSpec.named("codex")

    def test_apply_task_preserves_empty_request_content(self):
        scheduler, _ = _make_scheduler()
        request = _make_request(content="")
        task = _make_task_record()

        scheduler._apply_task(request, task)

        assert request.content == ""

    def test_apply_task_merges_request_execution_overrides(self):
        scheduler, _ = _make_scheduler()
        request = _make_request(
            execution=PatternExecutionSpec(runtime_location="local", skills=["reviewer"]),
        )
        task = _make_task_record(pattern="explore_plan_execute", max_steps=6)

        scheduler._apply_task(request, task)

        assert request.execution is not None
        assert request.execution.pattern == "explore_plan_execute"
        assert request.execution.max_steps == 6
        assert request.execution.runtime_location == "local"
        assert request.execution.skills == ["reviewer"]


class TestTaskRunBookkeeping:
    @pytest.mark.asyncio
    async def test_submit_records_success_after_execution(self, monkeypatch):
        task = _make_task_record(id="task-success")
        updates: list[tuple[str, bool, str | None]] = []

        class FakeTaskStore:
            def get(self, task_id: str):
                return task if task_id == task.id else None

            def get_by_name(self, workspace: str, name: str):
                return None

            def update_last_run(
                self,
                task_id: str,
                success: bool = True,
                error: str | None = None,
            ) -> None:
                updates.append((task_id, success, error))

        monkeypatch.setattr("intent_claw.task.store.TaskStore", lambda: FakeTaskStore())

        main_loop = FakeAgentLoop(response="ok")
        scheduler = SessionScheduler("test-ws", main_loop, FakeWorkspaceManager())
        request = _make_request("run task", execution=None)
        request.task_id = task.id

        result = await scheduler.submit(request)

        assert result.message == "ok"
        assert updates == [(task.id, True, None)]
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_submit_records_error_response_as_failure(self, monkeypatch):
        task = _make_task_record(id="task-failure")
        updates: list[tuple[str, bool, str | None]] = []

        class FakeTaskStore:
            def get(self, task_id: str):
                return task if task_id == task.id else None

            def get_by_name(self, workspace: str, name: str):
                return None

            def update_last_run(
                self,
                task_id: str,
                success: bool = True,
                error: str | None = None,
            ) -> None:
                updates.append((task_id, success, error))

        monkeypatch.setattr("intent_claw.task.store.TaskStore", lambda: FakeTaskStore())

        main_loop = FakeAgentLoop(response=AgentResponse(error="pattern failed"))
        scheduler = SessionScheduler("test-ws", main_loop, FakeWorkspaceManager())
        request = _make_request("run task", execution=None)
        request.task_id = task.id

        result = await scheduler.submit(request)

        assert result.error == "pattern failed"
        assert updates == [(task.id, False, "pattern failed")]
        await scheduler.shutdown()


class TestSpawnTimeout:
    @pytest.mark.asyncio
    async def test_timeout_succeeds(self):
        scheduler, _ = _make_scheduler(delay=0.05)
        sid = await scheduler.spawn("fast", timeout=5.0)
        snapshot = await scheduler.wait_for_snapshot(sid)
        assert snapshot.status == "completed"
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_timeout_exceeded(self):
        scheduler, _ = _make_scheduler(delay=5.0)
        sid = await scheduler.spawn("slow", timeout=0.05)
        snapshot = await scheduler.wait_for_snapshot(sid)
        assert snapshot.status == "timed_out"
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_timeout_cleanup_called(self):
        sub = FakeAgentLoop(delay=5.0)
        scheduler, _ = _make_scheduler(sub_loop=sub)
        sid = await scheduler.spawn("slow", timeout=0.05)
        await scheduler.wait_for_snapshot(sid)
        await asyncio.sleep(0.05)
        assert sub.cleaned_up is True
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_await_timeout_raises(self):
        scheduler, _ = _make_scheduler(delay=5.0)
        sid = await scheduler.spawn("slow", timeout=0.05)
        snapshot = await scheduler.wait_for_snapshot(sid)
        assert snapshot.status == "timed_out"
        await scheduler.shutdown()


class TestSpawnCancel:
    @pytest.mark.asyncio
    async def test_cancel_running(self):
        scheduler, _ = _make_scheduler(delay=5.0)
        sid = await scheduler.spawn("long")
        await asyncio.sleep(0.02)
        assert scheduler.cancel(sid) is True
        snapshot = await scheduler.wait_for_snapshot(sid)
        assert snapshot.status == "cancelled"
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_cancel_nonexistent(self):
        scheduler, _ = _make_scheduler()
        assert scheduler.cancel("xxx") is False
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_cancel_completed(self):
        scheduler, _ = _make_scheduler(response="done")
        sid = await scheduler.spawn("fast")
        await scheduler.wait_for_snapshot(sid)
        assert scheduler.cancel(sid) is False
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_cancel_cleanup_called(self):
        sub = FakeAgentLoop(delay=5.0)
        scheduler, _ = _make_scheduler(sub_loop=sub)
        sid = await scheduler.spawn("long")
        await asyncio.sleep(0.02)
        scheduler.cancel(sid)
        await scheduler.wait_for_snapshot(sid)
        await asyncio.sleep(0.05)
        assert sub.cleaned_up is True
        await scheduler.shutdown()


class TestWaitForSnapshot:
    @pytest.mark.asyncio
    async def test_wait_with_timeout_succeeds(self):
        scheduler, _ = _make_scheduler(delay=0.02)
        sid = await scheduler.spawn("quick")
        snapshot = await scheduler.wait_for_snapshot(sid, timeout=5.0)
        assert snapshot.status == "completed"
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_wait_timeout_exceeded(self):
        scheduler, _ = _make_scheduler(delay=5.0)
        sid = await scheduler.spawn("slow")
        snapshot = await scheduler.wait_for_snapshot(sid, timeout=0.05)
        # wait_for_snapshot returns snapshot even on timeout
        status, _ = scheduler.peek(sid)
        assert status == "running"
        await scheduler.shutdown()


class TestConcurrentSpawns:
    @pytest.mark.asyncio
    async def test_multiple_independent(self):
        counter = 0

        def factory():
            nonlocal counter
            counter += 1
            return FakeAgentLoop(response=f"result-{counter}", delay=0.02)

        scheduler, _ = _make_scheduler(sub_loop_factory=factory)
        s1 = await scheduler.spawn("a")
        s2 = await scheduler.spawn("b")
        s3 = await scheduler.spawn("c")

        snapshots = await asyncio.gather(
            scheduler.wait_for_snapshot(s1),
            scheduler.wait_for_snapshot(s2),
            scheduler.wait_for_snapshot(s3),
        )
        assert {s.result for s in snapshots} == {"result-1", "result-2", "result-3"}
        await scheduler.shutdown()

class TestDelegationPolicy:
    @pytest.mark.asyncio
    async def test_spawn_blocked_when_delegation_disallowed(self):
        scheduler, _ = _make_scheduler()
        token = _current_request.set(RequestContext(
            channel="cli", session_id="parent-1",
            metadata={}, allow_delegation=False,
        ))
        try:
            with pytest.raises(RuntimeError, match="Delegation is not allowed"):
                await scheduler.spawn("hello")
        finally:
            _current_request.reset(token)
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_spawn_allowed_by_default(self):
        scheduler, _ = _make_scheduler()
        # No request context set — should work fine
        sid = await scheduler.spawn("hello")
        assert isinstance(sid, str)
        await scheduler.wait_for_snapshot(sid)
        await scheduler.shutdown()


class TestSubagentNotifications:
    @pytest.mark.asyncio
    async def test_completed_subagent_submits_parent_input_notification(self):
        event_bus = FakeEventBus()
        scheduler, _ = _make_scheduler(event_bus=event_bus)
        token = _current_request.set(RequestContext(
            channel="cli",
            session_id="parent-1",
            task_id="task-explicit",
        ))
        try:
            sid = await scheduler.spawn("hello")
            await scheduler.wait_for_snapshot(sid)
        finally:
            _current_request.reset(token)

        await asyncio.sleep(0.05)

        inbound_events = [
            event
            for event, detached in event_bus.published
            if isinstance(event, ClawInboundEvent)
        ]
        assert len(inbound_events) == 1
        event = inbound_events[0]
        assert isinstance(event, ClawInboundEvent)
        assert event.channel == "cli"
        assert event.session_id == "parent-1"
        assert event.sender_id == f"subagent:{sid}"
        assert event.request_context is not None
        assert event.request_context.publish_outbound is False
        assert event.metadata["subagent_session_id"] == sid
        assert "<subagent-notification>" in event.content
        assert "**Status**: completed" in event.content
        assert len(scheduler.agent_loop.handle_calls) == 1
        delivered = scheduler.agent_loop.handle_calls[0]
        assert delivered.session_id == "parent-1"
        assert delivered.task_id == "task-explicit"
        assert delivered.publish_outbound is False
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_notify_never_skips_reverse_input_notification(self):
        event_bus = FakeEventBus()
        scheduler, _ = _make_scheduler(event_bus=event_bus)
        token = _current_request.set(RequestContext(
            channel="cli",
            session_id="parent-1",
            task_id="task-explicit",
        ))
        try:
            sid = await scheduler.spawn(spec=SubagentSpec(
                prompt="hello",
                notify=SubagentNotify.NEVER,
            ))
            await scheduler.wait_for_snapshot(sid)
        finally:
            _current_request.reset(token)

        await asyncio.sleep(0.05)
        inbound_events = [
            event
            for event, detached in event_bus.published
            if isinstance(event, ClawInboundEvent)
        ]
        assert inbound_events == []
        assert scheduler.agent_loop.handle_calls == []
        await scheduler.shutdown()


class TestSubmit:
    @pytest.mark.asyncio
    async def test_returns_result(self):
        main_loop = FakeAgentLoop(response="exec-result")
        scheduler = SessionScheduler("test", main_loop, FakeWorkspaceManager())
        result = await scheduler.submit(_make_request("go"))
        assert result.message == "exec-result"
        assert len(main_loop.handle_calls) == 1
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_execution_timeout_exceeded(self):
        main_loop = FakeAgentLoop(response="slow", delay=5.0)
        scheduler = SessionScheduler("test", main_loop, FakeWorkspaceManager())
        with pytest.raises(asyncio.TimeoutError):
            await scheduler.submit(_make_request("go"), execution_timeout=0.05)
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_background_submit_completes_and_cleans(self):
        main_loop = FakeAgentLoop(response="bg-ok", delay=0.02)
        scheduler = SessionScheduler("test", main_loop, FakeWorkspaceManager())
        result = await scheduler.submit(_make_request("event happened"), wait=False)
        assert result is None
        assert len(scheduler._background) == 1
        await asyncio.sleep(0.1)
        assert len(scheduler._background) == 0
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_preserves_pre_resolved_task_session_id(self):
        main_loop = FakeAgentLoop(response="exec-result")
        scheduler = SessionScheduler("test", main_loop, FakeWorkspaceManager())
        request = _make_request("go", execution=None)
        request.task_id = "default-task:test"
        request.session_id = "placeholder"
        request.resolved_task_session_id = "live-test:abcd1234"

        result = await scheduler.submit(request)

        assert result.message == "exec-result"
        assert len(main_loop.handle_calls) == 1
        delivered = main_loop.handle_calls[0]
        assert delivered.session_id == "live-test:abcd1234"
        await scheduler.shutdown()


class TestResolveTaskMetadata:
    @pytest.mark.asyncio
    async def test_project_workspace_injects_project_id_for_explicit_task(self, monkeypatch):
        task = _make_task_record(
            id="task-123",
            workspace="project-394018f27aae4426bae392b9a35a4111",
        )

        class FakeTaskStore:
            def get(self, task_id: str):
                return task if task_id == task.id else None

            def get_by_name(self, workspace: str, name: str):
                return None

            def update_last_run(
                self,
                task_id: str,
                success: bool = True,
                error: str | None = None,
            ) -> None:
                return None

        monkeypatch.setattr("intent_claw.task.store.TaskStore", lambda: FakeTaskStore())

        main_loop = FakeAgentLoop(response="ok")
        scheduler = SessionScheduler(
            "project-394018f27aae4426bae392b9a35a4111",
            main_loop,
            FakeWorkspaceManager(),
        )
        request = _make_request("run task", execution=None)
        request.task_id = task.id

        result = await scheduler.submit(request)
        assert result.message == "ok"
        assert len(main_loop.handle_calls) == 1
        delivered = main_loop.handle_calls[0]
        assert delivered.metadata["project_id"] == "394018f27aae4426bae392b9a35a4111"
        assert delivered.execution is not None
        assert delivered.execution.task_id == task.id
        assert delivered.execution.task_name == task.name
        assert delivered.execution.pattern == "ralphloop"
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_existing_project_id_is_preserved(self, monkeypatch):
        task = _make_task_record(id="task-456", workspace="project-aaa")

        class FakeTaskStore:
            def get(self, task_id: str):
                return task if task_id == task.id else None

            def get_by_name(self, workspace: str, name: str):
                return None

            def update_last_run(
                self,
                task_id: str,
                success: bool = True,
                error: str | None = None,
            ) -> None:
                return None

        monkeypatch.setattr("intent_claw.task.store.TaskStore", lambda: FakeTaskStore())

        main_loop = FakeAgentLoop(response="ok")
        scheduler = SessionScheduler("project-aaa", main_loop, FakeWorkspaceManager())
        request = _make_request("run task", execution=None)
        request.task_id = task.id
        request.metadata["project_id"] = "from-request"

        await scheduler.submit(request)
        delivered = main_loop.handle_calls[0]
        assert delivered.metadata["project_id"] == "from-request"
        await scheduler.shutdown()


class TestMainLoop:
    @pytest.mark.asyncio
    async def test_start_and_shutdown(self):
        event_bus = FakeEventBus()
        main_loop = FakeAgentLoop(event_bus=event_bus)
        scheduler = SessionScheduler("test", main_loop, FakeWorkspaceManager())
        task = scheduler.start_loop()
        await asyncio.sleep(0.01)
        assert not task.done()
        await scheduler.shutdown()
        assert task.done()

    @pytest.mark.asyncio
    async def test_submit_input_respects_publish_outbound_override(self):
        event_bus = FakeEventBus()
        main_loop = FakeAgentLoop(event_bus=event_bus)
        scheduler = SessionScheduler("test-ws", main_loop, FakeWorkspaceManager())
        scheduler.start_loop()

        await scheduler.submit_input(
            ExecutionRequest(
                source="subagent",
                ingress_kind="internal",
                channel="cli",
                session_id="parent-1",
                content="<subagent-notification>{}</subagent-notification>",
                publish_outbound=False,
                task_id="task-explicit",
                metadata={
                    "sender_id": "subagent:child-1",
                },
            ),
            wait=False,
        )

        await asyncio.sleep(0.1)

        assert len(main_loop.handle_calls) == 1
        delivered = main_loop.handle_calls[0]
        assert delivered.publish_outbound is False
        assert delivered.session_id == "parent-1"
        assert delivered.task_id == "task-explicit"
        assert len(event_bus.published) == 1
        mirrored_event, detached = event_bus.published[0]
        assert isinstance(mirrored_event, ClawInboundEvent)
        assert detached is True
        await scheduler.shutdown()

    @pytest.mark.asyncio
    async def test_submit_input_defers_until_execution_scope_closes(self):
        event_bus = FakeEventBus()
        main_loop = FakeAgentLoop(event_bus=event_bus)
        scheduler = SessionScheduler("test-ws", main_loop, FakeWorkspaceManager())
        scheduler.start_loop()

        scope_id, token = scheduler._enter_execution_scope()
        try:
            await asyncio.create_task(
                scheduler.submit_input(
                    ExecutionRequest(
                        source="subagent",
                        ingress_kind="internal",
                        channel="cli",
                        session_id="parent-2",
                        content="deferred notification",
                        publish_outbound=False,
                        task_id="task-explicit",
                        metadata={"sender_id": "subagent:child-2"},
                    ),
                    wait=False,
                )
            )
            await asyncio.sleep(0.05)
            assert main_loop.handle_calls == []
            assert len(event_bus.published) == 1
        finally:
            deferred = scheduler._close_execution_scope(scope_id, token)
            scheduler._release_deferred_inputs(deferred)

        await asyncio.sleep(0.1)

        assert len(main_loop.handle_calls) == 1
        delivered = main_loop.handle_calls[0]
        assert delivered.session_id == "parent-2"
        assert delivered.task_id == "task-explicit"
        await scheduler.shutdown()


class TestShutdown:
    @pytest.mark.asyncio
    async def test_cancels_all(self):
        event_bus = FakeEventBus()
        main_loop = FakeAgentLoop(event_bus=event_bus)
        scheduler = SessionScheduler(
            "test",
            main_loop,
            FakeWorkspaceManager(sub_loop_factory=lambda: FakeAgentLoop(delay=5.0)),
        )
        scheduler.start_loop()
        await scheduler.spawn("long1")
        await scheduler.spawn("long2")
        await scheduler.submit(_make_request("bg"), wait=False)
        await asyncio.sleep(0.02)
        await scheduler.shutdown()
        assert len(scheduler._tasks) == 0
        assert len(scheduler._background) == 0

    @pytest.mark.asyncio
    async def test_idempotent(self):
        scheduler, _ = _make_scheduler()
        await scheduler.shutdown()
        await scheduler.shutdown()


class TestCleanupEdge:
    @pytest.mark.asyncio
    async def test_cleanup_failure_handled(self):
        class BadCleanup(FakeAgentLoop):
            async def cleanup(self):
                raise RuntimeError("cleanup exploded")

        scheduler, _ = _make_scheduler(sub_loop_factory=lambda: BadCleanup(response="ok"))
        sid = await scheduler.spawn("go")
        snapshot = await scheduler.wait_for_snapshot(sid)
        assert snapshot.status == "completed"
        await scheduler.shutdown()


def test_idle_executor_can_rebind_without_shutdown():
    scheduler, _ = _make_scheduler(response="ok")

    async def _first_loop() -> None:
        assert (await scheduler.submit(_make_request("first"))).message == "ok"

    async def _second_loop() -> None:
        assert (await scheduler.submit(_make_request("second"))).message == "ok"
        await scheduler.shutdown()

    asyncio.run(_first_loop())
    asyncio.run(_second_loop())


def test_executor_can_rebind_after_shutdown():
    scheduler, _ = _make_scheduler(response="ok")

    async def _first_loop() -> None:
        assert (await scheduler.submit(_make_request("first"))).message == "ok"
        await scheduler.shutdown()

    async def _second_loop() -> None:
        assert (await scheduler.submit(_make_request("second"))).message == "ok"
        await scheduler.shutdown()

    asyncio.run(_first_loop())
    asyncio.run(_second_loop())


class TestSubmitHITL:
    @pytest.mark.asyncio
    async def test_shutdown_during_slow_execution(self):
        """shutdown() while a slow execution is in progress — no hang."""
        event_bus = FakeEventBus()
        main_loop = FakeAgentLoop(event_bus=event_bus, delay=5.0)
        scheduler = SessionScheduler("test", main_loop, FakeWorkspaceManager())

        scheduler.start_loop()
        await asyncio.sleep(0.05)

        # Submit as background (wait=False) so it's tracked by scheduler
        await scheduler.submit(
            _make_request("long", channel="test", session_id="s1"),
            wait=False,
        )
        await asyncio.sleep(0.05)
        assert len(scheduler._background) == 1

        # Shutdown should cancel background tasks and not hang
        await asyncio.wait_for(scheduler.shutdown(), timeout=3.0)
        assert len(scheduler._background) == 0
