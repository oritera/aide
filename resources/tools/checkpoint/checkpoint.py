"""Checkpoint tools — MTP plugin registration.

Thin wrappers that register tools in the MTP registry and delegate
to ``intent_claw.tools.checkpoint`` for implementation.
"""

from __future__ import annotations

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.tools.checkpoint import do_submit_checkpoint, do_evaluation

namespace("aide")
toolset("checkpoint")


@tool()
async def submit_checkpoint(
    kind: str, title: str, content: str,
    options: list[str] | None = None,
    labels: list[str] | None = None,
) -> str:
    """Submit a reviewable artifact at an approval boundary.

    Args:
        kind: Free-form checkpoint kind (e.g. "plan", "review", "critique").
        title: Short title.
        content: Markdown content.
        options: Optional reviewer button labels; omitted or empty means free-form feedback only.
        labels: Optional semantic labels for filtering and review organization.
    """
    return await do_submit_checkpoint(kind=kind, title=title, content=content, options=options, labels=labels)


@tool()
async def ask_human(
    question: str, *, title: str = "", context: str = "",
) -> str:
    """Ask the human a question and wait for their reply."""
    content = question
    if context:
        content += f"\n\n---\n\n**Context:**\n{context}"
    return await do_submit_checkpoint(
        kind="question", title=title or "Human Input Required", content=content,
    )


toolset("eval")


@tool()
def evaluation(title: str, feedback: str = "") -> str:
    """Record a review for the pending checkpoint with the matching title."""
    return do_evaluation(title=title, feedback=feedback)
