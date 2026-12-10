"""Memory context loader for prompt injection."""

from __future__ import annotations

from intent_claw.memory.markdown import MarkdownMemory


class MemoryLoader:
    def __init__(self, min_relevance: float = 0.3, max_entries: int = 10) -> None:
        self.min_relevance = min_relevance
        self.max_entries = max_entries

    async def load_context(self, memory: MarkdownMemory, user_message: str) -> str:
        parts: list[str] = []
        # Workspace memory is explicit state written during execution.
        long_term = memory.read_long_term()
        if long_term is not None and long_term.strip():
            parts.append(f"## Workspace Memory\n{long_term}")
        # Recall relevant entries
        recalled = await memory.recall(user_message, limit=self.max_entries)
        recalled = [e for e in recalled if (e.score or 0) >= self.min_relevance]
        if recalled:
            lines = "\n".join(f"- {e.content}" for e in recalled)
            parts.append(f"## Relevant Shared Context\n{lines}")
        return "\n\n".join(parts)
