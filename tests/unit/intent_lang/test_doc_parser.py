"""Non-happy path tests for intent-lang doc parsing."""

from __future__ import annotations

import pytest

from intent_lang.doc_parser import IntentDocParser


def test_parse_empty_inputs_do_not_share_mutable_outputs() -> None:
    parsed_none = IntentDocParser.parse(None)
    parsed_none.examples.append("leaked")
    parsed_none.produces.add("leaked")

    parsed_blank = IntentDocParser.parse("")

    assert parsed_blank.prompt == ""
    assert parsed_blank.examples == []
    assert parsed_blank.produces == set()


def test_parse_propagates_non_string_input_error() -> None:
    with pytest.raises(AttributeError, match="expandtabs"):
        IntentDocParser.parse(object())  # type: ignore[arg-type]


def test_parse_ignores_empty_sections_between_headers() -> None:
    parsed = IntentDocParser.parse(
        """
        Describe the task.

        Rule:

        Guardrail:

        Fallback:

        Example:

        Facts:
        """
    )

    assert parsed.prompt == "Describe the task."
    assert parsed.rule is None
    assert parsed.guardrail is None
    assert parsed.fallback is None
    assert parsed.examples == []
    assert parsed.produces == set()


def test_parse_preserves_unknown_header_text_inside_known_section() -> None:
    parsed = IntentDocParser.parse(
        """
        Describe the task.

        Rule:
        Keep the original wording.

        Risk:
        This is not a supported section header.

        Fallback:
        Ask for clarification.
        """
    )

    assert parsed.rule == (
        "Keep the original wording.\n\n"
        "Risk:\n"
        "This is not a supported section header."
    )
    assert parsed.fallback == "Ask for clarification."


def test_parse_fact_section_deduplicates_aliases_and_skips_blank_lines() -> None:
    parsed = IntentDocParser.parse(
        """
        Describe the task.

        Facts:
        - built

        * built
        • tested
        """
    )

    assert parsed.produces == {"built", "tested"}
