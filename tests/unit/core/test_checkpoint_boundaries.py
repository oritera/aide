"""Strict boundary tests for the simplified checkpoint + eval tools.

Covers:
- submit_checkpoint: options omitted / [] / list[str]; multiple per action;
  empty/unicode content; long content.
- Node scoping: evaluation is invisible in non-EVALUATION nodes (start /
  action); visible in evaluation nodes.
- Eval tools: evaluation attaches feedback to the matching checkpoint title;
  CheckpointReply uses {option, text} shape.
- Registry wiring: mtp.tools.aide exposes checkpoint/eval toolsets without
  leaking a top-level checkpoint namespace.
"""

from __future__ import annotations

from typing import Any

import pytest

from intent_claw.models.checkpoint import (
    CHECKPOINTS_KEY,
    Checkpoint,
    DEFAULT_CHECKPOINT_OPTIONS,
    checkpoint_reply_decision,
    effective_checkpoint_options,
)
from intent_claw.models.checkpoint import CheckpointReply
from intent_core.models.eval_state import EvalReasoned
from intent_core.models.node import Node, NodeType
from intent_core.runtime.context import IntentContext
from intent_core.runtime.telemetry import _current_apg_context


# ── Checkpoint accepts list[str] options ───────────────────────


def test_pending_checkpoint_accepts_list_str_options() -> None:
    cp = Checkpoint(
        kind="plan", title="p", content="c",
        options=["a", "b", "c"],
    )
    assert cp.options == ["a", "b", "c"]


def test_pending_checkpoint_default_options_is_empty_list() -> None:
    cp = Checkpoint(kind="plan", title="p", content="c")
    assert cp.options == []


def test_empty_checkpoint_options_project_default_approve() -> None:
    cp = Checkpoint(kind="plan", title="p", content="c")
    assert effective_checkpoint_options(cp.options) == list(DEFAULT_CHECKPOINT_OPTIONS)


def test_pending_checkpoint_options_with_unicode() -> None:
    cp = Checkpoint(
        kind="plan", title="p", content="c",
        options=["通过", "拒绝", "修改"],
    )
    assert cp.options == ["通过", "拒绝", "修改"]


# ── CheckpointReply shape: only {option, text} ─────────────────────────


def test_checkpoint_reply_has_only_option_and_text() -> None:
    reply = CheckpointReply(option="通过并继续", text="looks good")
    assert reply.option == "通过并继续"
    assert reply.text == "looks good"
    # No more 'intent' / 'option_id' fields:
    assert not hasattr(reply, "intent")
    assert not hasattr(reply, "option_id")


def test_checkpoint_reply_rejects_extra_fields() -> None:
    # extra='forbid' enforces the narrow contract.
    with pytest.raises(Exception):
        CheckpointReply(option="ok", text="", intent="approve")  # type: ignore


def test_checkpoint_reply_parse_json() -> None:
    reply = CheckpointReply.parse_reply('{"option":"补充意见","text":"add tests"}')
    assert reply.option == "补充意见"
    assert reply.text == "add tests"


def test_checkpoint_reply_decision_is_mechanism_control() -> None:
    assert checkpoint_reply_decision(CheckpointReply(option="Approve", text="")) == "approve"
    assert checkpoint_reply_decision(CheckpointReply(option="Approve", text="change it")) == "approve"
    assert checkpoint_reply_decision(CheckpointReply(option="Reject", text="")) == "revise"


# ── EvalReasoned carries route_target ──────────────────────────────────


def test_eval_reasoned_carries_route_target() -> None:
    r = EvalReasoned(title="Summary", summary="OK", route_target="plan")
    assert r.route_target == "plan"
    assert r.title == "Summary"
    assert r.summary == "OK"


# ── evaluation() tool applies feedback in-place ──────────────────────


def test_evaluation_tool_applies_feedback_in_place() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401 — trigger namespace registration
    from mtp.tools import aide

    evaluation = aide.eval.evaluation

    apg_ctx = IntentContext()
    # Pre-populate a checkpoint in the mailbox
    apg_ctx.append(
        CHECKPOINTS_KEY,
        Checkpoint(
            kind="plan",
            title="Plan",
            content="test",
            entity_id="e1",
            human_feedback="",
        ),
    )
    token = _current_apg_context.set(apg_ctx)
    try:
        evaluation(title="Plan", feedback="proceed")
    finally:
        _current_apg_context.reset(token)

    # Feedback should be applied in-place on the checkpoint
    checkpoints = apg_ctx.peek_list(CHECKPOINTS_KEY)
    assert len(checkpoints) == 1
    assert checkpoints[0].human_feedback == "proceed"


# ── submit_checkpoint accepts list[str] options ────────────────────────


def test_submit_checkpoint_accepts_list_str_options() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401
    from mtp.tools import aide

    submit_checkpoint = aide.checkpoint.submit_checkpoint

    apg_ctx = IntentContext()
    token = _current_apg_context.set(apg_ctx)
    try:
        # mtp.tools exports the sync variant — direct call, no asyncio.run.
        submit_checkpoint(
            kind="plan",
            title="Plan A",
            content="# Plan",
            options=["A: continue", "B: retry", "C: abort"],
        )
    finally:
        _current_apg_context.reset(token)

    pending = apg_ctx.take_list(CHECKPOINTS_KEY)
    assert len(pending) == 1
    assert pending[0].options == ["A: continue", "B: retry", "C: abort"]


def test_submit_checkpoint_omitting_options_records_empty_list() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401
    from mtp.tools import aide

    submit_checkpoint = aide.checkpoint.submit_checkpoint

    apg_ctx = IntentContext()
    token = _current_apg_context.set(apg_ctx)
    try:
        submit_checkpoint(kind="plan", title="Plan", content="# Plan")
    finally:
        _current_apg_context.reset(token)

    pending = apg_ctx.take_list(CHECKPOINTS_KEY)
    assert pending[0].options == []


def test_submit_checkpoint_empty_options_list_is_normalized() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401
    from mtp.tools import aide

    submit_checkpoint = aide.checkpoint.submit_checkpoint

    apg_ctx = IntentContext()
    token = _current_apg_context.set(apg_ctx)
    try:
        submit_checkpoint(kind="plan", title="p", content="c", options=[])
    finally:
        _current_apg_context.reset(token)

    pending = apg_ctx.take_list(CHECKPOINTS_KEY)
    assert pending[0].options == []


def test_submit_checkpoint_multiple_in_same_action() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401
    from mtp.tools import aide

    submit_checkpoint = aide.checkpoint.submit_checkpoint

    apg_ctx = IntentContext()
    token = _current_apg_context.set(apg_ctx)
    try:
        submit_checkpoint(kind="plan", title="Plan", content="step 1")
        submit_checkpoint(kind="review", title="Review", content="step 2")
        submit_checkpoint(kind="critique", title="Critique", content="step 3")
    finally:
        _current_apg_context.reset(token)

    pending = apg_ctx.take_list(CHECKPOINTS_KEY)
    titles = [p.title for p in pending]
    kinds = [p.kind for p in pending]
    assert titles == ["Plan", "Review", "Critique"]
    assert kinds == ["plan", "review", "critique"]


def test_submit_checkpoint_content_can_be_large_unicode() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401
    from mtp.tools import aide

    submit_checkpoint = aide.checkpoint.submit_checkpoint

    apg_ctx = IntentContext()
    token = _current_apg_context.set(apg_ctx)
    try:
        big = ("路由 " * 2000) + "\n\n---\n\n" + ("方案 🚀 " * 1000)
        submit_checkpoint(kind="plan", title="t", content=big)
    finally:
        _current_apg_context.reset(token)

    pending = apg_ctx.take_list(CHECKPOINTS_KEY)
    assert "路由" in pending[0].content
    assert "🚀" in pending[0].content


# ── Node scoping: evaluation absent from non-EVALUATION ───────────────


def _make_node(node_type: NodeType, node_id: str = "n") -> Node:
    return Node(id=node_id, name=node_id, type=node_type, prompt="p", edges=[])


def test_hidden_tools_for_action_node_returns_eval() -> None:
    from intent_core.runtime.tool_registrar import hidden_builtin_tools_for_node

    assert hidden_builtin_tools_for_node(_make_node(NodeType.ACTION, "plan")) == {
        "evaluation",
    }


def test_hidden_tools_for_intention_node_removes_side_effects() -> None:
    from intent_core.runtime.tool_registrar import hidden_builtin_tools_for_node

    hidden = hidden_builtin_tools_for_node(_make_node(NodeType.INTENTION, "start"))
    assert "evaluation" in hidden
    assert "submit_checkpoint" in hidden
    assert "ask_human" in hidden
    assert "handoff" in hidden
    assert "team_send" in hidden
    assert "send_message" in hidden
    assert "write" in hidden
    assert "shell" in hidden


def test_hidden_tools_for_result_node_removes_side_effects() -> None:
    from intent_core.runtime.tool_registrar import hidden_builtin_tools_for_node

    hidden = hidden_builtin_tools_for_node(_make_node(NodeType.RESULT, "done"))
    assert "evaluation" in hidden
    assert "checkpoint" in hidden
    assert "submit_checkpoint" in hidden
    assert "ask_human" in hidden
    assert "handoff" in hidden
    assert "team_send" in hidden
    assert "send_message" in hidden
    assert "write" in hidden
    assert "shell" in hidden


def test_hidden_tools_for_evaluation_node_is_empty() -> None:
    from intent_core.runtime.tool_registrar import hidden_builtin_tools_for_node

    hidden = hidden_builtin_tools_for_node(_make_node(NodeType.EVALUATION, "assess"))
    assert "tool_search" in hidden
    assert "submit_checkpoint" in hidden
    assert "ask_human" in hidden
    assert "evaluation" not in hidden


# ── Registry: namespace / toolset layout ───────────────────────────────


def test_aide_namespace_has_checkpoint_and_eval_toolsets() -> None:
    # Ensure importing triggers registration.
    import resources.tools.checkpoint.checkpoint  # noqa: F401
    from mtp.infra import get_registry

    registry = get_registry()
    ns = registry.get_namespace("aide")
    assert ns is not None
    toolset_names = set(ns.toolsets.keys())
    assert "checkpoint" in toolset_names
    assert "eval" in toolset_names
    assert registry.get_namespace("checkpoint") is None


def test_checkpoint_toolset_contains_submit_only() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401
    from mtp.infra import get_registry

    registry = get_registry()
    ns = registry.get_namespace("aide")
    assert ns is not None
    ts = ns.toolsets["checkpoint"]
    tool_names = set(ts.tools.keys())
    assert "submit_checkpoint" in tool_names
    assert "evaluation" not in tool_names


def test_eval_toolset_contains_evaluation_only() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401
    from mtp.infra import get_registry

    registry = get_registry()
    ns = registry.get_namespace("aide")
    assert ns is not None
    ts = ns.toolsets["eval"]
    tool_names = set(ts.tools.keys())
    assert tool_names == {"evaluation"}


# ── mtp.tools namespace proxy lookup ───────────────────────────


def test_mtp_tools_evaluation_resolves() -> None:
    from mtp.tools import aide

    assert callable(aide.eval.evaluation)


def test_mtp_tools_submit_checkpoint_resolves() -> None:
    from mtp.tools import aide

    assert callable(aide.checkpoint.submit_checkpoint)


def test_mtp_tools_eval_decision_no_longer_exists() -> None:
    # The old name must be gone — grep-sweep gate in prose form.
    # `from X import Y` on a missing attribute raises ImportError (wraps
    # AttributeError from the module's __getattr__).
    with pytest.raises((ImportError, AttributeError)):
        from mtp.tools import eval_decision  # type: ignore  # noqa: F401


def test_mtp_tools_aide_proxy_exposes_all_toolset_tools() -> None:
    # The aide namespace proxy still offers convenient cross-toolset lookup,
    # while the canonical structure remains aide.<toolset>.<tool>.
    from mtp.tools import aide

    assert callable(aide.submit_checkpoint)
    assert callable(aide.evaluation)


def test_mtp_tools_checkpoint_namespace_does_not_leak() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401

    with pytest.raises((ImportError, AttributeError)):
        from mtp.tools import checkpoint  # type: ignore  # noqa: F401
