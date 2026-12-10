"""Tests for CronScheduler dispatch logic and persistence."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fixtures import make_mock_gateway, setup_test_db
from intent_claw.cron.scheduler import CronScheduler
from intent_claw.cron.store import CronStore


def _make_scheduler(
    tmp_path: Path,
    *,
    gateway: MagicMock | None = None,
    connector_manager: MagicMock | None = None,
) -> CronScheduler:
    setup_test_db(tmp_path)
    scheduler = CronScheduler(gateway=gateway)
    scheduler.set_connector_manager(connector_manager)
    return scheduler


class TestCronDispatchRouting:
    @pytest.mark.asyncio
    async def test_task_trigger_runs_task_manager(self, tmp_path: Path):
        gateway = make_mock_gateway()
        gateway.workspace_manager = MagicMock()
        gateway.workspace_manager.resolve_data_root.return_value = tmp_path / ".aide"
        scheduler = _make_scheduler(tmp_path, gateway=gateway)

        with patch("intent_claw.task.manager.TaskManager") as manager_cls:
            manager = manager_cls.return_value
            manager.run = AsyncMock(return_value="ok")

            await scheduler._execute(
                "my-task-id",
                trigger_type="task",
                workspace="ws-1",
                job_name="daily-scan",
            )

        manager_cls.assert_called_once()
        assert manager_cls.call_args.kwargs["workspace_name"] == "ws-1"
        assert manager_cls.call_args.kwargs["data_root"] == tmp_path / ".aide"
        manager.run.assert_awaited_once_with(
            "my-task-id",
            source_data="",
            trigger="cron:daily-scan",
            source="cron:daily-scan",
            channel="task",
            wait=True,
        )

    @pytest.mark.asyncio
    async def test_task_trigger_without_workspace_is_noop(self, tmp_path: Path):
        gateway = make_mock_gateway()
        scheduler = _make_scheduler(tmp_path, gateway=gateway)

        with patch("intent_claw.task.manager.TaskManager") as manager_cls:
            await scheduler._execute("task-1", trigger_type="task", workspace="")

        manager_cls.assert_not_called()

    @pytest.mark.asyncio
    async def test_task_trigger_without_gateway_is_noop(self, tmp_path: Path):
        scheduler = _make_scheduler(tmp_path, gateway=None)

        with patch("intent_claw.task.manager.TaskManager") as manager_cls:
            await scheduler._execute("task-1", trigger_type="task", workspace="ws")

        manager_cls.assert_not_called()

    @pytest.mark.asyncio
    async def test_connector_trigger_calls_connector_manager(self, tmp_path: Path):
        connector_manager = MagicMock()
        connector_manager.trigger = AsyncMock(return_value=None)
        scheduler = _make_scheduler(tmp_path, connector_manager=connector_manager)

        await scheduler._execute("github-sync", trigger_type="connector", workspace="ws-1")

        connector_manager.trigger.assert_awaited_once_with(
            "github-sync",
            trigger="scheduled",
            workspace="ws-1",
        )

    @pytest.mark.asyncio
    async def test_connector_trigger_without_workspace_is_noop(self, tmp_path: Path):
        connector_manager = MagicMock()
        connector_manager.trigger = AsyncMock(return_value=None)
        scheduler = _make_scheduler(tmp_path, connector_manager=connector_manager)

        await scheduler._execute("github-sync", trigger_type="connector", workspace="")

        connector_manager.trigger.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_connector_trigger_without_manager_is_noop(self, tmp_path: Path):
        scheduler = _make_scheduler(tmp_path)
        await scheduler._execute("github-sync", trigger_type="connector", workspace="ws-1")

    @pytest.mark.asyncio
    async def test_unknown_trigger_type_is_noop(self, tmp_path: Path):
        connector_manager = MagicMock()
        connector_manager.trigger = AsyncMock(return_value=None)
        scheduler = _make_scheduler(tmp_path, connector_manager=connector_manager)

        await scheduler._execute("x", trigger_type="unknown_type", workspace="ws")

        connector_manager.trigger.assert_not_awaited()


class TestCronJobPersistence:
    def _fresh_scheduler(self, tmp_path: Path) -> CronScheduler:
        setup_test_db(tmp_path)
        return CronScheduler()

    def test_add_job_persists_to_store(self, tmp_path: Path):
        scheduler = self._fresh_scheduler(tmp_path)

        job_id = scheduler.add_job(
            "0 9 * * *",
            "my-task",
            name="daily-task",
            trigger_type="task",
            workspace="ws-1",
        )

        jobs = CronStore().load_all()
        assert len(jobs) == 1
        assert jobs[0].id == job_id
        assert jobs[0].cron_expr == "0 9 * * *"
        assert jobs[0].prompt == "my-task"
        assert jobs[0].task_id == "my-task"
        assert jobs[0].trigger_type == "task"
        assert jobs[0].workspace == "ws-1"

    def test_remove_job_deletes_from_store(self, tmp_path: Path):
        scheduler = self._fresh_scheduler(tmp_path)

        job_id = scheduler.add_job("0 9 * * *", "task-1", name="test", trigger_type="task")
        assert len(CronStore().load_all()) == 1

        scheduler.remove_job(job_id)
        assert len(CronStore().load_all()) == 0

    def test_add_job_with_explicit_id(self, tmp_path: Path):
        scheduler = self._fresh_scheduler(tmp_path)

        job_id = scheduler.add_job(
            "0 9 * * *",
            "task-1",
            name="test",
            trigger_type="task",
            job_id="custom-id-123",
        )
        assert job_id == "custom-id-123"

        jobs = CronStore().load_all()
        assert jobs[0].id == "custom-id-123"

    def test_add_job_replaces_existing_with_same_id(self, tmp_path: Path):
        scheduler = self._fresh_scheduler(tmp_path)

        scheduler.add_job("0 9 * * *", "task-v1", name="test", trigger_type="task", job_id="same-id")
        scheduler.add_job("0 10 * * *", "task-v2", name="test-v2", trigger_type="task", job_id="same-id")

        jobs = CronStore().load_all()
        assert len(jobs) == 1
        assert jobs[0].cron_expr == "0 10 * * *"
        assert jobs[0].prompt == "task-v2"

    def test_invalid_cron_expr_raises(self, tmp_path: Path):
        scheduler = self._fresh_scheduler(tmp_path)

        with pytest.raises(ValueError, match="5 fields"):
            scheduler.add_job("invalid", "task-1", name="test", trigger_type="task")

    def test_invalid_trigger_type_raises(self, tmp_path: Path):
        scheduler = self._fresh_scheduler(tmp_path)

        with pytest.raises(ValueError, match="trigger_type"):
            scheduler.add_job("0 9 * * *", "task-1", name="test", trigger_type="prompt")

    @pytest.mark.asyncio
    async def test_start_recovers_jobs_from_store(self, tmp_path: Path):
        setup_test_db(tmp_path)
        store = CronStore()
        store.save("job-1", "0 9 * * *", "task-1", "daily", workspace="ws-1", trigger_type="task", task_id="task-1")
        store.save("job-2", "*/5 * * * *", "conn-1", "frequent", workspace="ws-2", trigger_type="connector")

        scheduler = CronScheduler()
        await scheduler.start()

        try:
            assert scheduler._scheduler.get_job("job-1") is not None
            assert scheduler._scheduler.get_job("job-2") is not None
        finally:
            await scheduler.stop()


class TestCronSchedulerBind:
    def test_bind_sets_gateway(self, tmp_path: Path):
        scheduler = _make_scheduler(tmp_path)
        assert scheduler._gateway is None

        gateway = make_mock_gateway()
        scheduler.bind(gateway)
        assert scheduler._gateway is gateway

    def test_set_connector_manager_sets_connector_manager(self, tmp_path: Path):
        scheduler = _make_scheduler(tmp_path)
        assert scheduler._connector_manager is None

        connector_manager = MagicMock()
        scheduler.set_connector_manager(connector_manager)

        assert scheduler._connector_manager is connector_manager

