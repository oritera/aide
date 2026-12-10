from __future__ import annotations

import inspect
import subprocess
from pathlib import Path

import nbformat

from intent_claw.models.checkpoint import CHECKPOINTS_KEY
from intent_core.runtime.context import IntentContext
from intent_core.runtime.telemetry import _current_apg_context
from mtp.cli.commands.call import _to_jsonable
from mtp.runtime import Instance


def test_exec_success_returns_output() -> None:
    instance = Instance()
    output = instance.exec_sync(code="print('hello')\nresult = 1 + 1")

    assert output.traceback is None
    assert "hello" in output.stdout
    assert output.result == 2


def test_exec_uses_last_expression_as_result() -> None:
    instance = Instance()
    output = instance.exec_sync(code="a = 1\n{'value': a}")

    assert output.traceback is None
    assert output.result == {"value": 1}


def test_exec_error_returns_traceback() -> None:
    instance = Instance()
    output = instance.exec_sync(code="raise ValueError('boom')")

    assert output.traceback is not None
    assert output.traceback.exc_type == "ValueError"
    assert "boom" in output.traceback.exc_value
    assert output.traceback.frames
    assert "Traceback (most recent call last):" in output.traceback.to_string()


def test_exec_writes_ipynb(tmp_path: Path) -> None:
    notebook_path = tmp_path / "run.ipynb"
    instance = Instance(notebook_path=str(notebook_path))
    output = instance.exec_sync(code="result = 3")

    assert output.traceback is None
    assert notebook_path.exists()

    notebook = nbformat.read(notebook_path, as_version=4)
    assert notebook.cells
    cell = notebook.cells[-1]
    assert "result = 3" in cell.source
    assert any(item.get("output_type") == "execute_result" for item in cell.outputs)


def test_mtp_tools_exports_evaluation_for_python_exec() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401 — trigger @namespace/@tool registration
    from mtp.tools import aide

    evaluation = aide.eval.evaluation

    apg_ctx = IntentContext()
    token = _current_apg_context.set(apg_ctx)
    try:
        first = evaluation(title="Plan", feedback="proceed")
        second = evaluation(title="Review", feedback="fix typo")
    finally:
        _current_apg_context.reset(token)

    assert first == "Checkpoint feedback submitted for 'Plan'."
    assert second == "Checkpoint feedback submitted for 'Review'."
    # evaluation() now writes feedback in-place on matching checkpoints,
    # not to a separate checkpoint_reviews queue.
    assert apg_ctx.take_list("checkpoint_reviews") == []

def test_mtp_tools_namespace_exports_checkpoint_submit_checkpoint_for_python_exec() -> None:
    import resources.tools.checkpoint.checkpoint  # noqa: F401 — trigger @namespace/@tool registration
    from mtp.tools import aide

    apg_ctx = IntentContext()
    token = _current_apg_context.set(apg_ctx)
    try:
        assert not inspect.iscoroutinefunction(aide.checkpoint.submit_checkpoint)

        result = aide.checkpoint.submit_checkpoint(
            kind="plan",
            title="Playwright smoke test plan",
            content="Checkpoint created from namespace proxy.",
        )
    finally:
        _current_apg_context.reset(token)

    assert isinstance(result, str)
    assert result == "Checkpoint 'Playwright smoke test plan' submitted. Continue working."
    pending = apg_ctx.take_list(CHECKPOINTS_KEY)
    assert len(pending) == 1
    assert pending[0].kind == "plan"
    assert pending[0].title == "Playwright smoke test plan"
    assert pending[0].content == "Checkpoint created from namespace proxy."
