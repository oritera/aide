from __future__ import annotations

from pathlib import Path

import pytest

from intent_claw.session.manager import SessionManager
from intent_claw.tools import _current_workspace
from intent_core.tracing.models import EventRecord


@pytest.fixture
def workspace(tmp_path: Path):
    ws = tmp_path / "trace-workspace"
    ws.mkdir()
    token = _current_workspace.set(ws)
    try:
        yield ws
    finally:
        _current_workspace.reset(token)


def _append(
    manager: SessionManager,
    session_id: str,
    event_type: str,
    data: dict[str, object],
    seq: int,
) -> None:
    manager.append_event(
        session_id,
        EventRecord(
            event_type=event_type,
            session_id=session_id,
            timestamp=f"2026-04-08T12:00:{seq:02d}Z",
            data=data,
        ),
    )


def test_trace_summary_surfaces_missing_runtime_evidence(workspace: Path) -> None:
    from intent_claw.tools.trace import trace_evidence, trace_summary

    session_id = "asset-discovery:false-pass"
    manager = SessionManager(workspace)

    _append(manager, session_id, "NodeStartEvent", {
        "node_id": "run_action",
        "node_name": "Run Action",
        "node_type": "action",
        "step": 1,
        "total": 3,
        "prev_node": "",
        "next_node": "evaluate",
    }, 1)
    _append(manager, session_id, "NodeOutputEvent", {
        "node_id": "run_action",
        "output": {"message": "claimed success", "data": {"candidate_result": "done"}},
    }, 2)
    _append(manager, session_id, "ExecutionGraphEvent", {
        "execution_id": "exec-1",
        "session_id": session_id,
        "timestamp": "2026-04-08T12:00:03Z",
        "event_name": "eval.started",
        "kind": "eval",
        "phase": "started",
        "entity_id": "eval:run_action",
        "parent_id": "exec-1",
        "node_id": "run_action",
        "label": "Evaluate: Run Action",
        "status": "running",
        "data": {},
    }, 3)
    _append(manager, session_id, "ConversationTurnStartEvent", {
        "turn_id": "eval-turn",
        "agent_name": "PydanticExecutor",
        "user_prompt": "Review the node output.",
        "system_prompt": "",
        "timestamp": "2026-04-08T12:00:04Z",
    }, 4)
    _append(manager, session_id, "NodeApprovalEvent", {
        "node_id": "run_action",
        "node_name": "Run Action",
        "verdict": "approve",
        "reviewer": "dialectics",
        "reasoning": "looks good",
        "attempt": 1,
    }, 5)
    _append(manager, session_id, "ExecutionGraphEvent", {
        "execution_id": "exec-1",
        "session_id": session_id,
        "timestamp": "2026-04-08T12:00:06Z",
        "event_name": "eval.completed",
        "kind": "eval",
        "phase": "completed",
        "entity_id": "eval:run_action",
        "parent_id": "exec-1",
        "node_id": "run_action",
        "label": "Evaluate: Run Action",
        "status": "completed",
        "data": {},
    }, 6)
    _append(manager, session_id, "ExecutionCompleteEvent", {
        "step_count": 2,
        "success": True,
        "error_message": None,
    }, 7)

    summary = trace_summary(session_id=session_id)
    assert summary["summary"]["tool_call_start_count"] == 0
    assert summary["summary"]["tool_call_complete_count"] == 0
    assert summary["summary"]["report_count"] == 0
    assert summary["summary"]["eval_count"] == 1
    assert summary["summary"]["success"] is True
    assert summary["summary"]["available_node_ids"] == ["run_action"]

    evidence = trace_evidence(
        session_id=session_id,
        node_id="run_action",
    )
    assert evidence["summary"]["matched_evaluations"] == 1
    item = evidence["evaluations"][0]
    assert item["reviewed_node_id"] == "run_action"
    assert item["tool_call_count"] == 0
    assert item["report_count"] == 0
    assert item["has_runtime_evidence"] is False
    assert item["approval_verdicts"] == ["approve"]


def test_trace_evidence_attributes_tool_and_report_to_node(workspace: Path) -> None:
    from intent_claw.tools.trace import trace_evidence

    session_id = "asset-discovery:with-evidence"
    manager = SessionManager(workspace)

    _append(manager, session_id, "NodeStartEvent", {
        "node_id": "run_action",
        "node_name": "Run Action",
        "node_type": "action",
        "step": 1,
        "total": 3,
        "prev_node": "",
        "next_node": "evaluate",
    }, 1)
    _append(manager, session_id, "ConversationTurnStartEvent", {
        "turn_id": "action-turn",
        "agent_name": "PydanticExecutor",
        "user_prompt": "Execute the discovery workflow.",
        "system_prompt": "",
        "timestamp": "2026-04-08T12:00:02Z",
    }, 2)
    _append(manager, session_id, "ExecutionGraphEvent", {
        "execution_id": "exec-2",
        "session_id": session_id,
        "timestamp": "2026-04-08T12:00:03Z",
        "event_name": "tool.started",
        "kind": "tool",
        "phase": "started",
        "entity_id": "call-1",
        "parent_id": "run_action",
        "node_id": "run_action",
        "label": "mapping.cli.scan",
        "status": "running",
        "data": {
            "call_id": "call-1",
            "namespace": "mapping",
            "toolset": "cli",
            "tool_name": "scan",
            "qualified_name": "mapping.cli.scan",
            "infra_type": "python",
            "cwd": str(workspace),
            "args": [],
            "kwargs": {"target": "example.com"},
        },
    }, 3)
    _append(manager, session_id, "MtpToolCallStartEvent", {
        "call_id": "call-1",
        "parent_call_id": None,
        "call_depth": 0,
        "namespace": "mapping",
        "toolset": "cli",
        "tool_name": "scan",
        "qualified_name": "mapping.cli.scan",
        "infra_type": "python",
        "cwd": str(workspace),
        "args": [],
        "kwargs": {"target": "example.com"},
        "channel": "task",
        "session_id": session_id,
    }, 4)
    _append(manager, session_id, "MtpToolCallCompleteEvent", {
        "call_id": "call-1",
        "parent_call_id": None,
        "call_depth": 0,
        "namespace": "mapping",
        "toolset": "cli",
        "tool_name": "scan",
        "qualified_name": "mapping.cli.scan",
        "infra_type": "python",
        "cwd": str(workspace),
        "args": [],
        "kwargs": {"target": "example.com"},
        "result": {"assets": 4},
        "error": "",
        "duration_ms": 320,
        "channel": "task",
        "session_id": session_id,
    }, 5)
    _append(manager, session_id, "ExecutionGraphEvent", {
        "execution_id": "exec-2",
        "session_id": session_id,
        "timestamp": "2026-04-08T12:00:06Z",
        "event_name": "tool.completed",
        "kind": "tool",
        "phase": "completed",
        "entity_id": "call-1",
        "parent_id": "run_action",
        "node_id": "run_action",
        "label": "mapping.cli.scan",
        "status": "completed",
        "data": {
            "call_id": "call-1",
            "namespace": "mapping",
            "toolset": "cli",
            "tool_name": "scan",
            "qualified_name": "mapping.cli.scan",
            "infra_type": "python",
            "cwd": str(workspace),
            "args": [],
            "kwargs": {"target": "example.com"},
            "result": {"assets": 4},
            "duration_ms": 320,
            "error": "",
        },
    }, 6)
    _append(manager, session_id, "CheckpointSubmittedEvent", {
        "control": {"session_id": session_id, "execution_id": "exec"},
        "checkpoint": {
            "kind": "report",
            "title": "Discovery Report",
            "content": "Found 4 assets.",
            "options": [],
            "source_node_id": "run_action",
            "created_at_step": 7,
        },
    }, 7)

    evidence = trace_evidence(session_id=session_id, node_id="run_action")
    assert evidence["summary"]["matched_tool_calls"] == 1
    tool_item = evidence["tool_calls"][0]
    assert tool_item["node_id"] == "run_action"
    assert tool_item["qualified_name"] == "mapping.cli.scan"
    assert tool_item["status"] == "done"

    assert evidence["summary"]["matched_reports"] == 1
    report_item = evidence["reports"][0]
    assert report_item["node_id"] == "run_action"
    assert report_item["title"] == "Discovery Report"
    assert report_item["kind"] == "report"


def test_trace_events_support_filtering_pagination_and_payload(workspace: Path) -> None:
    from intent_claw.tools.trace import trace_events

    session_id = "asset-discovery:event-slice"
    manager = SessionManager(workspace)

    _append(manager, session_id, "NodeStartEvent", {
        "node_id": "run_action",
        "node_name": "Run Action",
        "node_type": "action",
        "step": 1,
        "total": 3,
        "prev_node": "",
        "next_node": "evaluate",
    }, 1)
    _append(manager, session_id, "MtpToolCallCompleteEvent", {
        "call_id": "call-1",
        "parent_call_id": None,
        "call_depth": 0,
        "namespace": "mapping",
        "toolset": "cli",
        "tool_name": "scan",
        "qualified_name": "mapping.cli.scan",
        "infra_type": "python",
        "cwd": str(workspace),
        "args": [],
        "kwargs": {"target": "example.com"},
        "result": {"assets": 4},
        "error": "",
        "duration_ms": 320,
        "channel": "task",
        "session_id": session_id,
    }, 2)
    _append(manager, session_id, "CheckpointSubmittedEvent", {
        "control": {"session_id": session_id, "execution_id": "exec"},
        "checkpoint": {
            "kind": "report",
            "title": "Discovery Report",
            "content": "Found 4 assets.",
            "options": [],
            "source_node_id": "run_action",
            "created_at_step": 3,
        },
    }, 3)

    events = trace_events(
        session_id=session_id,
        node_id="run_action",
        event_types=["MtpToolCallCompleteEvent", "CheckpointSubmittedEvent"],
        limit=1,
        offset=1,
        include_payload=True,
    )
    assert events["summary"]["matched_events"] == 2
    assert events["summary"]["returned_events"] == 1
    assert events["events"][0]["event_type"] == "CheckpointSubmittedEvent"
    assert "payload" in events["events"][0]
