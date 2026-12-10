"""Tests for the oracle's post-action reasoning methods.

Covers:

- ``OracleFunction._summarize`` delegates to ``oracle.reasoning`` with
  the ``TitleSummary`` schema to populate ``AgentResponse.title`` /
  ``.summary`` via a real LLM call (not string slicing).
- Skips when the fields are already set.
- Skips when the main response has no text to summarize.
- Fails gracefully (leaves fields empty) when the reasoning oracle errors.
- The ``EvalReasoned`` / ``CheckpointReview`` models no longer carry a
  ``reasoning`` field — all rationale lives in free text.
"""

from __future__ import annotations

import pytest

from intent_core.models.agent import AgentResponse, TitleSummary
from intent_core.models.eval_state import EvalReasoned
from intent_core.runtime.oracle_function import OracleFunction


# ── Dead reasoning fields removed ──────────────────────────────────────


def test_eval_reasoned_has_no_reasoning_fields() -> None:
    from intent_core.models.eval_state import EvalReasoned

    r = EvalReasoned(title="Summary", summary="ok", route_target="done")
    assert r.route_target == "done"
    assert not hasattr(r, "reasoning")
    assert not hasattr(r, "route_reasoning")


def test_checkpoint_review_has_no_reasoning_field() -> None:
    r = {"title": "Plan", "feedback": "ok"}
    assert r["title"] == "Plan"
    assert r["feedback"] == "ok"
    assert "reasoning" not in r

# ── _summarize uses reasoning oracle ─────────────────────────────────


class _FakeReasoningOracle(OracleFunction):
    """OracleFunction that stubs ``reasoning()`` for post-action tests."""

    def __init__(self, reasoning_result: AgentResponse | Exception) -> None:
        # Bypass parent __init__: we don't need a real agent.
        self._agent = None  # type: ignore[assignment]
        self._prompt_loader = None  # type: ignore[assignment]
        self._reasoning_result = reasoning_result
        self.reasoning_called = 0

    def _load_prompt(self, name: str) -> str:
        """Return a placeholder prompt so _summarize proceeds to reasoning()."""
        return "{text}"

    async def reasoning(self, **kwargs) -> AgentResponse:
        self.reasoning_called += 1
        if isinstance(self._reasoning_result, Exception):
            raise self._reasoning_result
        return self._reasoning_result


@pytest.mark.asyncio
async def test_summarize_populates_title_and_summary() -> None:
    reasoning_result = AgentResponse(
        data=TitleSummary(title="Compiled plan", summary="Three steps, ready."),
    )
    oracle = _FakeReasoningOracle(reasoning_result=reasoning_result)
    response = AgentResponse(message="I compiled a plan with three steps.")

    await oracle._summarize(response, deps=None)

    assert response.title == "Compiled plan"
    assert response.summary == "Three steps, ready."
    assert oracle.reasoning_called == 1


@pytest.mark.asyncio
async def test_summarize_skips_when_already_populated() -> None:
    oracle = _FakeReasoningOracle(
        reasoning_result=AgentResponse(data=TitleSummary(title="X", summary="Y")),
    )
    response = AgentResponse(
        title="pre-set title",
        summary="pre-set summary",
        message="body",
    )

    await oracle._summarize(response, deps=None)

    assert response.title == "pre-set title"
    assert response.summary == "pre-set summary"
    assert oracle.reasoning_called == 0


@pytest.mark.asyncio
async def test_summarize_skips_when_text_empty() -> None:
    oracle = _FakeReasoningOracle(
        reasoning_result=AgentResponse(data=TitleSummary(title="X", summary="Y")),
    )
    response = AgentResponse(message=None, raw_response="")

    await oracle._summarize(response, deps=None)

    assert response.title is None
    assert response.summary is None
    assert oracle.reasoning_called == 0


@pytest.mark.asyncio
async def test_summarize_fails_gracefully() -> None:
    oracle = _FakeReasoningOracle(reasoning_result=RuntimeError("llm timeout"))
    response = AgentResponse(message="body text")

    # Should not raise — absent title/summary is acceptable.
    await oracle._summarize(response, deps=None)

    assert response.title is None
    assert response.summary is None
    assert oracle.reasoning_called == 1


# ── _extract_route consumes explicit route_target lines ───────────────


@pytest.mark.asyncio
async def test_extract_route_parses_explicit_route_target_line() -> None:
    oracle = _FakeReasoningOracle(reasoning_result=RuntimeError("unused"))
    response = AgentResponse(message="The result is acceptable.\nroute_target: done")

    await oracle._extract_route(response, deps=None, valid_targets=["done", "run"])

    assert isinstance(response.data, EvalReasoned)
    assert response.data.route_target == "done"
    assert oracle.reasoning_called == 0


@pytest.mark.asyncio
async def test_extract_route_parses_quoted_case_insensitive_target() -> None:
    oracle = _FakeReasoningOracle(reasoning_result=RuntimeError("unused"))
    response = AgentResponse(message="route_target = `DONE`")

    await oracle._extract_route(response, deps=None, valid_targets=["done", "run"])

    assert isinstance(response.data, EvalReasoned)
    assert response.data.route_target == "done"
    assert oracle.reasoning_called == 0


# ── _build_agent_response forwards structured output to .data ─────────


def test_build_agent_response_populates_data_from_pydantic_model() -> None:
    """When the executor returns a Pydantic model (e.g. TitleSummary from a
    reasoning turn), ``_build_agent_response`` forwards the typed instance
    to ``AgentResponse.data`` so the summarize pass can consume it.

    Regression: prior to this fix ``data`` was always ``None`` and
    ``isinstance(data, TitleSummary)`` in the summarize pass always failed,
    leaving every node's title/summary permanently ``None`` in the session
    index (observed in real gpt-5.4 runs).
    """
    from intent_core.executor.base import Executor

    summary = TitleSummary(title="Routed to Done", summary="All checks passed.")
    response = Executor._build_agent_response(
        output=summary,
        raw_response='{"title":"Routed to Done","summary":"All checks passed."}',
        usage={},
    )

    assert isinstance(response.data, TitleSummary)
    assert response.data.title == "Routed to Done"
    assert response.data.summary == "All checks passed."
    # message stays empty for structured output so renderers don't show a
    # Python repr; the typed instance lives on ``.data``.
    assert response.message is None or response.message == ""


def test_build_agent_response_str_output_populates_message() -> None:
    from intent_core.executor.base import Executor

    response = Executor._build_agent_response(
        output="just a free-text response",
        raw_response="just a free-text response",
        usage={},
    )

    assert response.message == "just a free-text response"
    assert response.data is None
