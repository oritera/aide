"""Tests for WorkerInfo model."""

from intent_claw.worker.connection import WorkerInfo, WorkerStatus


class TestWorkerInfo:
    def test_defaults(self):
        info = WorkerInfo(worker_id="w-1", workspace="ws-a")
        assert info.status == WorkerStatus.CONNECTED
        assert info.host == ""
        assert info.pid == 0

    def test_serialization_roundtrip(self):
        info = WorkerInfo(
            worker_id="w-1", workspace="ws-a",
            status=WorkerStatus.CONNECTED,
            host="10.0.0.5", pid=1234,
            connected_at="2026-01-01T00:00:00Z",
            last_heartbeat="2026-01-01T00:01:00Z",
        )
        data = info.model_dump()
        assert data["worker_id"] == "w-1"
        assert data["status"] == "connected"
        restored = WorkerInfo.model_validate(data)
        assert restored == info

    def test_status_enum_values(self):
        assert WorkerStatus.CONNECTED == "connected"
        assert WorkerStatus.DISCONNECTED == "disconnected"
