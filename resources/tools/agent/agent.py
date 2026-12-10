"""Sub-agent tools — @toolset("agent").

Single primitive: ``subagent()`` returns a structured handle object.
Inside ``python_exec`` the caller decides whether to ``await`` the handle,
poll it, or ignore it.
"""

from __future__ import annotations

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.models.subagent import SubagentHandle, SubagentNotify
from intent_claw.tools import _current_task_scheduler

namespace("aide")
toolset("agent")


@tool()
async def subagent(
    prompt: str,
    *,
    description: str = "",
    role: str = "",
    task_id: str = "",
    context_inheritance: str = "summary",
    timeout: float | None = None,
    notify: str = "completion",
) -> SubagentHandle:
    """Launch a sub-agent to handle a task autonomously.

    Returns a structured ``SubagentHandle`` object. Inside ``python_exec`` you can:
    - read ``handle.session_id``
    - ``await handle`` to wait for the child itself to settle
    - ``await handle.refresh()`` to fetch current status
    - ``handle.cancel()`` to stop a running child
    - ignore the handle entirely for notify-driven background work

    Background completion notifications re-enter the parent session through the
    session input ingress. ``notify`` is declared at spawn time:
    - ``notify="completion"``: child completion becomes a new async parent input turn
    - ``notify="never"``: child completion does not notify the parent automatically

    #### When to use sub-agents

    - Complex multi-step tasks that benefit from independent execution
    - Parallel research or analysis — launch multiple sub-agents in one turn
    - Tasks requiring a different role or expertise than the current context
    - When intermediate tool output isn't worth keeping in your context
    - If a role description says "use proactively", do so without the user asking

    #### When NOT to use sub-agents

    - Simple file reads or searches — use fs.read / grep directly, it's faster
    - Single-step operations that you can do immediately
    - Tasks where you need the result for your very next action and can't continue in parallel

    #### Writing the prompt

    Brief the sub-agent like a smart colleague who just joined the project —
    it hasn't seen this conversation:
    - Explain what you're trying to accomplish and **why**
    - Describe what you've already learned or ruled out
    - Include file paths, line numbers, specific context — not vague references
    - If you need a short response, say so ("report in under 200 words")

    **Never delegate understanding.** Don't write "based on your findings,
    fix the bug." Write prompts that prove you understood: include file paths,
    line numbers, what specifically to change.

    Args:
        prompt: Complete task briefing. Write it like a colleague just walked
            in — include what, why, what you've tried, file paths, constraints.
        description: Short label (3-5 words) for tracking.
        role: Role name mapped to a workspace task (e.g. "reviewer", "researcher").
            Leave empty to use the default task.
        task_id: Explicit task ID override (takes precedence over role).
        context_inheritance: Parent context passed to child —
            "summary" (default, delegation brief),
            "none" (zero context, prompt must be self-contained).
        timeout: Execution timeout in seconds.
        notify: Parent notification policy — "completion" (default) or "never".
    """
    from intent_claw.models.subagent import ContextInheritance, SubagentSpec

    scheduler = _current_task_scheduler.get()
    if scheduler is None:
        raise RuntimeError("No task scheduler available")

    spec = SubagentSpec(
        prompt=prompt,
        description=description,
        role=role,
        task_id=task_id,
        context_inheritance=ContextInheritance(context_inheritance),
        timeout=timeout,
        notify=SubagentNotify(notify),
    )
    session_id = await scheduler.spawn(spec=spec)
    snapshot = scheduler.snapshot(session_id)
    return SubagentHandle.from_snapshot(
        snapshot,
        notify=spec.notify.value,
        status_override="spawned",
    )
