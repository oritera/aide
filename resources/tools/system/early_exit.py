"""Early exit tool — graceful task termination from any execution phase."""

from __future__ import annotations

from mtp.core.docgen import namespace, tool, toolset

namespace("aide")
toolset("checkpoint")


@tool()
def early_exit(summary: str) -> str:
    """Immediately end the current task execution with a summary.

    Call this when the task objective is already met (e.g. received a
    "SOLVED" message from a teammate) and further execution is wasteful.

    The exit is cooperative: it signals the runtime to stop after the
    current tool call completes. A RaiseEvent with reason=early_exit
    is emitted for traceability.

    Args:
        summary: Brief explanation of why the task is exiting early.
    """
    from intent_core.runtime.control import request_early_exit
    from mtp.runtime.runtime import _current_instance

    instance = _current_instance.get(None)
    request_early_exit(instance, summary=summary)
    return f"Early exit requested: {summary}"
