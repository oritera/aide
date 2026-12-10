"""Unit tests for Handoff model."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from intent_claw.models.handoff import Handoff, HandoffTarget


class TestHandoffModelDefaults:
    """Tests for Handoff model default values."""

    def test_handoff_model_defaults(self) -> None:
        """Empty Handoff() has correct defaults for all fields."""
        h = Handoff()
        assert h.title == ""
        assert h.message == ""

    def test_handoff_model_with_all_fields(self) -> None:
        """Handoff with all fields populated."""
        h = Handoff(
            title="SQL injection handoff",
            message="Exploit SQL injection in /api/search. Identified error-based injection. Parameter 'q' is injectable, MySQL 8.0 backend. Need to extract credentials from users table. WAF blocks UNION.",
        )
        assert h.title == "SQL injection handoff"
        assert "SQL injection" in h.message


class TestHandoffExtraFields:
    """Tests for extra field handling."""

    def test_handoff_allows_extra_fields(self) -> None:
        """Handoff has extra='allow' for forward compatibility."""
        h = Handoff(priority="critical")  # type: ignore[call-arg]
        assert h.title == ""

    def test_handoff_serialization_roundtrip(self) -> None:
        """Handoff can be serialized and deserialized via JSON."""
        original = Handoff(
            title="Test",
            message="Do things",
        )
        data = original.model_dump(mode="json", exclude_defaults=True)
        assert "type" not in data
        restored = Handoff.model_validate(data)
        assert restored.title == "Test"
        assert restored.message == "Do things"

    def test_handoff_from_dict_with_message_as_string(self) -> None:
        """Handoff can be constructed with message as a plain string."""
        h = Handoff.model_validate({
            "title": "From dict",
            "message": "Found open port 22 and injectable param",
        })
        assert h.message == "Found open port 22 and injectable param"

    def test_handoff_accepts_unknown_fields(self) -> None:
        """Extra fields are allowed for forward compatibility."""
        h = Handoff.model_validate({
            "title": "Test",
            "extra_field": "value",
        })
        assert h.title == "Test"


class TestHandoffTarget:
    """Tests for multi-target dispatch entries."""

    def test_handoff_target_requires_task_id(self) -> None:
        with pytest.raises(ValidationError):
            HandoffTarget(title="Directed")
