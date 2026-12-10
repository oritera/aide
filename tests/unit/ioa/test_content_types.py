"""L2 content type contract tests."""

from __future__ import annotations

from intent_claw.ioa.protocols import (
    CheckpointFeedbackContent,
    CheckpointSubmittedContent,
    SwarmContent,
    TeamMessageContent,
    parse_message_content,
    try_parse_feedback,
)
from intent_claw.models.handoff import Handoff


class TestParseMessageContent:

    def test_checkpoint_uses_envelope_content_type(self):
        payload = {"id": "cp-1", "title": "Plan"}
        result = parse_message_content(payload, content_type="checkpoint")
        assert isinstance(result, CheckpointSubmittedContent)
        assert result.id == "cp-1"
        assert result.title == "Plan"
        assert "type" not in payload

    def test_feedback_is_identified_by_refs_context_not_content_type(self):
        result = try_parse_feedback({"feedback": "Looks good"})
        assert isinstance(result, CheckpointFeedbackContent)
        assert result.feedback == "Looks good"
        assert result.actor.type == "human"
        assert parse_message_content({"feedback": "Looks good"}) is None

    def test_feedback_with_option(self):
        result = try_parse_feedback({
            "feedback": "Continue",
            "option": "Approve",
            "actor": {"type": "human", "id": "human-node", "name": "Human"},
        })
        assert isinstance(result, CheckpointFeedbackContent)
        assert result.option == "Approve"
        assert result.feedback == "Continue"
        assert result.actor.id == "human-node"

    def test_handoff_uses_envelope_content_type(self):
        payload = {
            "title": "Deploy staging",
            "message": "Set up staging. Port in use.",
        }
        result = parse_message_content(payload, content_type="handoff")
        assert isinstance(result, Handoff)
        assert result.title == "Deploy staging"
        assert result.message == "Set up staging. Port in use."
        assert "type" not in payload

    def test_team_uses_envelope_content_type(self):
        payload = {"team": "reviewers", "text": "ready for review"}
        result = parse_message_content(payload, content_type="team")
        assert isinstance(result, TeamMessageContent)
        assert result.team == "reviewers"
        assert result.text == "ready for review"
        assert "type" not in payload

    def test_swarm_uses_envelope_content_type(self):
        payload = {"content": "coordinate the scan", "targets": ["api"]}
        result = parse_message_content(payload, content_type="swarm")
        assert isinstance(result, SwarmContent)
        assert result.content == "coordinate the scan"
        assert result.targets == ["api"]
        assert "type" not in payload

    def test_missing_type_returns_none(self):
        assert parse_message_content({"id": "cp-1"}) is None

    def test_unknown_type_returns_none(self):
        assert parse_message_content({"id": "cp-1"}, content_type="unknown_thing") is None

    def test_invalid_checkpoint_missing_id(self):
        assert parse_message_content({}, content_type="checkpoint") is None

    def test_empty_dict_returns_none(self):
        assert parse_message_content({}) is None

    def test_handoff_minimal(self):
        result = parse_message_content({}, content_type="handoff")
        assert isinstance(result, Handoff)
        assert result.title == ""
        assert result.message == ""

    def test_feedback_minimal(self):
        result = try_parse_feedback({})
        assert isinstance(result, CheckpointFeedbackContent)
        assert result.feedback == ""
        assert result.option == ""

    def test_legacy_body_type_checkpoint_backward_compat(self):
        result = parse_message_content({"type": "checkpoint", "id": "cp-1"})
        assert isinstance(result, CheckpointSubmittedContent)

    def test_legacy_body_type_handoff_backward_compat(self):
        result = parse_message_content({"type": "handoff", "title": "Legacy"})
        assert isinstance(result, Handoff)


class TestPayloadRoundtrip:

    def test_checkpoint_roundtrip(self):
        original = CheckpointSubmittedContent(id="cp-1", title="Plan", options=["Approve", "Reject"])
        payload = original.to_payload()
        assert "type" not in payload
        parsed = parse_message_content(payload, content_type="checkpoint")
        assert isinstance(parsed, CheckpointSubmittedContent)
        assert parsed.id == "cp-1"
        assert parsed.options == ["Approve", "Reject"]

    def test_feedback_roundtrip(self):
        original = CheckpointFeedbackContent.from_feedback("Great work", option="Approve")
        payload = original.to_payload()
        parsed = try_parse_feedback(payload)
        assert isinstance(parsed, CheckpointFeedbackContent)
        assert parsed.feedback == "Great work"
        assert parsed.option == "Approve"
        assert parsed.actor.type == "human"

    def test_feedback_empty_option_not_in_payload(self):
        payload = CheckpointFeedbackContent.from_feedback("Done").to_payload()
        assert "option" not in payload
        assert payload["actor"]["type"] == "human"

    def test_handoff_roundtrip(self):
        payload = {"title": "Deploy", "message": "Set up staging"}
        parsed = parse_message_content(payload, content_type="handoff")
        assert isinstance(parsed, Handoff)
        assert parsed.title == "Deploy"
        assert parsed.message == "Set up staging"

    def test_team_roundtrip(self):
        original = TeamMessageContent.from_text("plan ready", team="ops")
        payload = original.to_payload()
        assert "type" not in payload
        parsed = parse_message_content(payload, content_type="team")
        assert isinstance(parsed, TeamMessageContent)
        assert parsed.team == "ops"
        assert parsed.text == "plan ready"

    def test_swarm_roundtrip(self):
        payload = {"content": "plan ready", "targets": ["ops"]}
        parsed = parse_message_content(payload, content_type="swarm")
        assert isinstance(parsed, SwarmContent)
        assert parsed.content == "plan ready"
        assert parsed.targets == ["ops"]


class TestNodeIdentity:

    def test_task_node_name(self):
        from intent_claw.ioa.task_identity import task_ioa_node_name
        assert task_ioa_node_name("my-ws", "task-1") == "aide.task.my-ws.task-1"

    def test_human_node_name(self):
        from intent_claw.ioa.task_identity import human_ioa_node_name
        assert human_ioa_node_name("my-ws") == "aide.human.my-ws"
