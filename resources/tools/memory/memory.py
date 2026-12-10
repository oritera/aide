"""Memory tools — @toolset("memory").

Workspace-scoped memory: mandatory recall, targeted read, and durable write.
MTP-decorated wrappers; pure logic lives in ``intent_claw.tools.memory``.
"""

from __future__ import annotations

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.tools.memory import (
    commit_progress as _commit_progress,
    memory_get as _memory_get,
    memory_search as _memory_search,
    memory_write_many as _memory_write_many,
    memory_write as _memory_write,
    memory_forget as _memory_forget,
    memory_decay as _memory_decay,
    memory_prune as _memory_prune,
)

namespace("aide")
toolset("memory")


@tool()
def memory_search(query: str, *, limit: int = 10) -> str:
    """Mandatory recall step — search workspace memory.md before answering.

    ALWAYS run this tool BEFORE answering questions about prior work,
    decisions, dates, people, preferences, or todos.  Returns top
    matching entries with relevance scores.  If nothing is found, tell
    the user you checked memory.

    Args:
        query: Search keywords (space-separated).
        limit: Maximum number of results to return (default 10).
    """
    return _memory_search(query, limit=limit)


@tool()
def memory_get(path: str, *, from_line: int = 1, lines: int = 50) -> str:
    """Read a snippet from `memory.md` or `history.md`.

    Use after memory_search to pull only the needed lines and keep
    context small.  Path is relative to workspace root.

    Args:
        path: Relative workspace path, either ``memory.md`` or ``history.md``.
        from_line: Starting line number (1-based, default 1).
        lines: Number of lines to read (default 50).
    """
    return _memory_get(path, from_line=from_line, lines=lines)


@tool()
def memory_write(key: str, content: str) -> str:
    """Write a fact to workspace `memory.md` (upsert — updates if key exists).

    Use when the user states a preference, makes a decision, or says
    "remember this".  If a key already exists, its content is replaced.

    Args:
        key: Short label for the memory entry.
        content: The information to remember.
    """
    return _memory_write(key, content)


@tool()
def memory_write_many(entries: list[dict[str, object]]) -> str:
    """Write multiple shared-memory facts in one atomic update.

    Use this when one execution step produced several related reusable facts
    and you want other sessions to see them immediately without making many
    single-entry calls.

    Args:
        entries: List of dicts with ``key`` and ``content``. Optional
            ``confidence`` appends a trailing ``[weight]`` when content
            does not already include one.
    """
    return _memory_write_many(entries)


@tool()
def commit_progress(facts: list[dict[str, object]]) -> str:
    """Explicitly sync verified progress facts for cross-run coordination.

    This is the preferred high-level interface for live coordination:
    batch together pivots, access, blockers, target re-identification, and
    other deltas that should change what another agent does next.

    Args:
        facts: List of dicts with ``key`` and ``content``. Optional
            ``confidence`` appends a trailing ``[weight]`` when content
            does not already include one.
    """
    return _commit_progress(facts)


@tool()
def memory_forget(key: str) -> str:
    """Remove a fact from workspace `memory.md` by key.

    Args:
        key: The key of the entry to remove.
    """
    return _memory_forget(key)


@tool()
def memory_decay(factor: float = 0.9) -> str:
    """Multiply all [weight] values in workspace `memory.md` by a factor.

    Used for pheromone evaporation — makes old signals fade over time.

    Args:
        factor: Multiplier for all weights (default 0.9).
    """
    return _memory_decay(factor)


@tool()
def memory_prune(threshold: float = 0.1) -> str:
    """Remove entries with [weight] below threshold from workspace `memory.md`.

    Used to clean up dead signals — entries too weak to matter.

    Args:
        threshold: Minimum weight to keep (default 0.1).
    """
    return _memory_prune(threshold)
