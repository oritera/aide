"""Serialization tests for the current typed API and domain models."""

from __future__ import annotations

from pydantic import TypeAdapter

from intent_claw.models.api import (
    ChannelConfigResponse,
    JobResultsResponse,
    MutationResult,
    ResourceContentResponse,
)
from intent_claw.models.connector import (
    ConnectorConfig,
    ConnectorInfo,
    ConnectorJob,
    EventResult,
    JobInfo,
    JobStatus,
)
from intent_claw.models.task import TaskInfo, TaskRecord


class TestResponseModelRoundtrip:
    def test_connector_info(self) -> None:
        original = ConnectorInfo(name="gh-sync", description="GitHub sync", mode="parallel")
        restored = ConnectorInfo.model_validate_json(original.model_dump_json())
        assert restored == original

    def test_job_info(self) -> None:
        original = JobInfo(
            id="job-1",
            connector_name="sync",
            status="running",
            trigger="manual",
            total_events=10,
            completed_events=3,
        )
        restored = JobInfo.model_validate_json(original.model_dump_json())
        assert restored == original

    def test_job_results_response(self) -> None:
        original = JobResultsResponse(
            results=[
                EventResult(index=0, key="k1", status="success", result="ok"),
                EventResult(index=1, key="k2", status="error", error="timeout"),
            ],
            offset=0,
            limit=50,
        )
        restored = JobResultsResponse.model_validate_json(original.model_dump_json())
        assert len(restored.results) == 2
        assert restored.results[1].error == "timeout"

    def test_channel_config_response(self) -> None:
        original = ChannelConfigResponse(
            name="telegram",
            type="telegram",
            enabled=True,
            running=False,
            config={"token": "***"},
        )
        restored = ChannelConfigResponse.model_validate_json(original.model_dump_json())
        assert restored == original

    def test_resource_content_response(self) -> None:
        original = ResourceContentResponse(
            name="scan-skill",
            description="Scan targets",
            metadata={"version": "1.0"},
            content="# Skill\nScan all.",
        )
        restored = ResourceContentResponse.model_validate_json(original.model_dump_json())
        assert restored == original

    def test_list_endpoints_use_typed_bare_lists(self) -> None:
        adapter = TypeAdapter(list[ConnectorInfo])
        restored = adapter.validate_json('[{"name":"gh-sync","mode":"parallel"}]')
        assert restored == [ConnectorInfo(name="gh-sync", mode="parallel")]


class TestMutationResult:
    def test_roundtrip(self) -> None:
        original = MutationResult(ok=True, id="task-1", detail="saved")
        restored = MutationResult.model_validate_json(original.model_dump_json())
        assert restored == original


class TestTaskRecordToInfo:
    def _make_record(self, **overrides) -> TaskRecord:
        defaults = dict(
            id="task-001",
            name="daily-scan",
            workspace="ws-prod",
            description="Run daily scan",
            task_dir="D:/tasks/daily-scan",
            session_mode="persistent",
            cron_expr="0 9 * * *",
            enabled=True,
            last_run_at="2025-01-01T00:00:00",
            run_count=42,
            error_count=3,
            last_error="timeout",
            created_at="2024-01-01T00:00:00",
            updated_at="2025-01-01T00:00:00",
        )
        defaults.update(overrides)
        return TaskRecord(**defaults)

    def test_preserves_config_and_runtime_fields(self) -> None:
        info = self._make_record().to_info()
        assert isinstance(info, TaskInfo)
        assert info.id == "task-001"
        assert info.session_mode == "persistent"
        assert info.cron_expr == "0 9 * * *"
        assert info.run_count == 42
        assert info.error_count == 3
        assert info.last_error == "timeout"
        assert info.task_dir == "D:/tasks/daily-scan"
        assert info.updated_at == "2025-01-01T00:00:00"

    def test_minimal_record_converts(self) -> None:
        info = TaskRecord(id="min", name="minimal").to_info()
        assert info.id == "min"
        assert info.run_count == 0
        assert info.last_run_at is None


class TestConnectorJobToInfo:
    def test_preserves_summary_fields(self) -> None:
        job = ConnectorJob(
            id="job-123",
            connector_name="github-sync",
            status=JobStatus.COMPLETED,
            trigger="scheduled",
            total_events=10,
            completed_events=8,
            failed_events=2,
            results=[EventResult(index=0, key="k", result="ok")],
        )

        info = job.to_info()

        assert info.status == "completed"
        assert info.completed_events == 8
        assert "results" not in info.model_dump()

    def test_connector_info_from_config(self) -> None:
        cfg = ConnectorConfig(name="gh", description="GitHub", enabled=True, mode="parallel")
        assert ConnectorInfo.from_config(cfg) == ConnectorInfo(
            name="gh",
            description="GitHub",
            enabled=True,
            mode="parallel",
        )


class TestExecutionRequestSerialization:
    def test_roundtrip(self) -> None:
        from intent_claw.models.execution import ExecutionRequest, ExecutorSpec

        original = ExecutionRequest(
            source="cron:nightly",
            channel="cron",
            session_id="cron:task:t1",
            content="",
            task_id="t1",
            publish_outbound=True,
            executor=ExecutorSpec.named("codex", model="gpt-5.4", reasoning_effort="xhigh"),
            metadata={"trigger": "cron:nightly"},
        )
        restored = ExecutionRequest.model_validate_json(original.model_dump_json())
        assert restored == original

    def test_defaults(self) -> None:
        from intent_claw.models.execution import ExecutionRequest

        request = ExecutionRequest(channel="test", session_id="s1", content="hi")
        assert request.source == ""
        assert request.task_id == ""
        assert request.publish_outbound is False
        assert request.metadata == {}
