"""Unit tests for multi-checkpoint HITL resume in GraphRunner.

Tests that _all_checkpoint_submitted, _all_checkpoint_feedback, and
_checkpoints_for_node correctly reconstruct multiple checkpoints
from JSONL event records.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from intent_core.models.checkpoint import Checkpoint
from intent_core.tracing.models import EventRecord


def _make_record(event_type: str, **data_kwargs) -> EventRecord:
    return EventRecord(event_type=event_type, data=dict(data_kwargs))


def _make_checkpoint_submitted(
    entity_id: str,
    node_id: str,
    title: str,
    kind: str = "checkpoint",
    content: str = "",
) -> EventRecord:
    from intent_claw.models.checkpoint import CheckpointSubmittedEvent

    checkpoint = Checkpoint(
        entity_id=entity_id,
        kind=kind,
        title=title,
        content=content,
        options=[],
        source_node_id=node_id,
    )
    return _make_record(
        "CheckpointSubmittedEvent",
        **CheckpointSubmittedEvent(checkpoint=checkpoint).model_dump(mode="json"),
    )


def _make_checkpoint_feedback(entity_id: str, feedback: str) -> EventRecord:
    return _make_record(
        "CheckpointFeedbackEvent",
        entity_id=entity_id,
        feedback=feedback,
        reviewer="human",
    )


def _make_node_started(node_id: str) -> EventRecord:
    return _make_record(
        "ExecutionGraphEvent",
        kind="node",
        phase="started",
        node_id=node_id,
    )


def _make_executor(**overrides):
    """Create a minimal executor-like object with the methods under test."""
    from intent_core.runtime.executor import GraphRunner

    # Build a minimal graph mock with get_node_by_id
    node_mock = SimpleNamespace(id="action", name="Action Node")
    graph_mock = SimpleNamespace(
        get_node_by_id=lambda nid: node_mock if nid == "action" else None,
        entry_node=node_mock,
        nodes=[node_mock],
    )

    executor = object.__new__(GraphRunner)
    executor.graph = graph_mock
    return executor


class TestAllCheckpointSubmitted:
    """_all_checkpoint_submitted collects all CheckpointSubmittedEvent records for the current node."""

    def test_single_checkpoint(self):
        executor = _make_executor()
        records = [
            _make_node_started("action"),
            _make_checkpoint_submitted("eid-1", "action", "Plan", kind="plan"),
        ]
        result = executor._all_checkpoint_submitted(records, current_node_id="action")
        assert len(result) == 1
        assert result[0].title == "Plan"
        assert result[0].kind == "plan"

    def test_multiple_checkpoints(self):
        executor = _make_executor()
        records = [
            _make_node_started("action"),
            _make_checkpoint_submitted("eid-1", "action", "Plan", kind="plan"),
            _make_checkpoint_submitted("eid-2", "action", "Review", kind="review"),
            _make_checkpoint_submitted("eid-3", "action", "Security", kind="audit"),
        ]
        result = executor._all_checkpoint_submitted(records, current_node_id="action")
        assert len(result) == 3
        assert [r.title for r in result] == ["Plan", "Review", "Security"]

    def test_ignores_previous_node_checkpoints(self):
        executor = _make_executor()
        records = [
            _make_node_started("scan"),
            _make_checkpoint_submitted("old-1", "scan", "Old Plan"),
            _make_node_started("action"),
            _make_checkpoint_submitted("new-1", "action", "New Plan"),
        ]
        result = executor._all_checkpoint_submitted(records, current_node_id="action")
        assert len(result) == 1
        assert result[0].title == "New Plan"

    def test_empty_records(self):
        executor = _make_executor()
        result = executor._all_checkpoint_submitted([], current_node_id="action")
        assert result == []


class TestAllCheckpointFeedback:
    """_all_checkpoint_feedback collects feedback events keyed by entity_id."""

    def test_single_resolved(self):
        executor = _make_executor()
        records = [
            _make_checkpoint_feedback("eid-1", "Approved, looks good"),
        ]
        result = executor._all_checkpoint_feedback(records)
        assert result == {"eid-1": "Approved, looks good"}

    def test_multiple_resolved(self):
        executor = _make_executor()
        records = [
            _make_checkpoint_feedback("eid-1", "Plan approved"),
            _make_checkpoint_feedback("eid-2", "Review approved with notes"),
        ]
        result = executor._all_checkpoint_feedback(records)
        assert len(result) == 2
        assert result["eid-1"] == "Plan approved"
        assert result["eid-2"] == "Review approved with notes"

    def test_empty_records(self):
        executor = _make_executor()
        result = executor._all_checkpoint_feedback([])
        assert result == {}


class TestResumeCheckpoints:
    """_checkpoints_for_node reconstructs all checkpoints with human replies."""

    def test_single_checkpoint_with_reply(self):
        executor = _make_executor()
        records = [
            _make_node_started("action"),
            _make_checkpoint_submitted(
                "eid-1", "action", "Plan", kind="plan", content="Step 1..."
            ),
            _make_checkpoint_feedback("eid-1", "Approved"),
        ]
        result = executor._checkpoints_for_node(
            records,
            current_node_id="action",
            current_step=2,
        )
        assert len(result) == 1
        assert result[0].title == "Plan"
        assert result[0].kind == "plan"
        assert result[0].content == "Step 1..."
        assert result[0].human_feedback == "Approved"
        assert result[0].source_node_id == "action"

    def test_multiple_checkpoints_with_individual_replies(self):
        executor = _make_executor()
        records = [
            _make_node_started("action"),
            _make_checkpoint_submitted("eid-1", "action", "Plan", kind="plan"),
            _make_checkpoint_submitted("eid-2", "action", "Review", kind="review"),
            _make_checkpoint_feedback("eid-1", "Plan approved"),
            _make_checkpoint_feedback("eid-2", "Review approved"),
        ]
        result = executor._checkpoints_for_node(
            records,
            current_node_id="action",
            current_step=3,
        )
        assert len(result) == 2
        assert result[0].title == "Plan"
        assert result[0].human_feedback == "Plan approved"
        assert result[1].title == "Review"
        assert result[1].human_feedback == "Review approved"

    def test_multiple_checkpoints_no_replies(self):
        executor = _make_executor()
        records = [
            _make_node_started("action"),
            _make_checkpoint_submitted("eid-1", "action", "Plan", kind="plan"),
            _make_checkpoint_submitted("eid-2", "action", "Review", kind="review"),
        ]
        result = executor._checkpoints_for_node(
            records,
            current_node_id="action",
            current_step=2,
        )
        assert len(result) == 2
        assert result[0].human_feedback == ""
        assert result[1].human_feedback == ""

    def test_no_hitl_events_returns_empty(self):
        executor = _make_executor()
        records = [_make_node_started("action")]
        result = executor._checkpoints_for_node(
            records,
            current_node_id="action",
            current_step=1,
        )
        assert result == []

    def test_single_checkpoint_no_fallback_on_mismatched_entity_id(self):
        """Strict entity_id pairing: unmatched resolved events don't populate feedback."""
        executor = _make_executor()
        records = [
            _make_node_started("action"),
            _make_checkpoint_submitted("eid-1", "action", "Plan", kind="plan"),
            # Feedback event without matching entity_id -> must be ignored
            _make_checkpoint_feedback("different-eid", "Fallback reply"),
        ]
        result = executor._checkpoints_for_node(
            records,
            current_node_id="action",
            current_step=2,
        )
        assert len(result) == 1
        # Without fallback: checkpoint stays unreviewed.
        assert result[0].human_feedback == ""
