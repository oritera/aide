"""Workspace-based markdown memory storage."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from intent_claw.lib.fileio import atomic_write_text, exclusive_file_lock
from intent_claw.models.memory import MemoryCategory, MemoryEntry
from intent_claw.workspace.layout import ensure_workspace_layout


class MarkdownMemory:
    """Workspace-scoped `memory.md` plus append-only `history.md`."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self._layout = ensure_workspace_layout(workspace)

    @property
    def _core_path(self) -> Path:
        return self._layout.memory_path

    @property
    def _history_path(self) -> Path:
        return self._layout.history_path

    @property
    def _lock_path(self) -> Path:
        return self._layout.memory_lock_path

    def name(self) -> str:
        return "markdown"

    async def store(self, key: str, content: str, category: MemoryCategory,
                    session_id: str | None = None) -> None:
        if category == MemoryCategory.CORE:
            self.append_to_file(self._core_path, f"- **{key}**: {content}\n")
            return
        else:
            self.append_history(f"{key}: {content}")

    async def recall(self, query: str, limit: int = 5,
                     session_id: str | None = None) -> list[MemoryEntry]:
        all_entries = await self._read_all_entries()
        keywords = query.lower().split()
        if not keywords:
            return all_entries[:limit]
        scored: list[MemoryEntry] = []
        for entry in all_entries:
            content_lower = f"{entry.key} {entry.content}".lower()
            matched = sum(1 for kw in keywords if kw in content_lower)
            if matched > 0:
                entry.score = matched / len(keywords)
                scored.append(entry)
        scored.sort(key=lambda e: e.score or 0, reverse=True)
        return scored[:limit]

    async def get(self, key: str) -> MemoryEntry | None:
        for entry in await self._read_all_entries():
            if entry.key == key:
                return entry
        return None

    async def list_entries(self, category: MemoryCategory | None = None,
                           session_id: str | None = None) -> list[MemoryEntry]:
        entries = await self._read_all_entries()
        if category:
            entries = [e for e in entries if e.category == category]
        return entries

    async def forget(self, key: str) -> bool:
        return False  # append-only

    async def count(self) -> int:
        return len(await self._read_all_entries())

    def read_long_term(self) -> str:
        if self._core_path.exists():
            text = self._core_path.read_text(encoding="utf-8")
            if text.strip() == "# Memory":
                return ""
            return text
        return ""

    def write_long_term(self, content: str) -> None:
        """Overwrite workspace `memory.md` with updated long-term facts."""
        with exclusive_file_lock(self._lock_path):
            atomic_write_text(self._core_path, content, encoding="utf-8")

    def append_history(self, entry: str) -> None:
        """Append a timestamped entry to workspace `history.md`."""
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        line = f"[{ts}] {entry.rstrip()}\n\n"
        self.append_to_file(self._history_path, line)

    def append_to_file(self, path: Path, content: str) -> None:
        with exclusive_file_lock(self._lock_path):
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                title = "Memory" if path == self._core_path else "History"
                atomic_write_text(path, f"# {title}\n\n", encoding="utf-8")
            with open(path, "a", encoding="utf-8") as f:
                f.write(content)

    async def _read_all_entries(self) -> list[MemoryEntry]:
        return self._read_all_entries_sync()

    def _read_all_entries_sync(self) -> list[MemoryEntry]:
        entries: list[MemoryEntry] = []
        if self._core_path.exists():
            entries.extend(self._parse_entries(self._core_path, MemoryCategory.CORE))
        return entries

    def _parse_entries(self, path: Path, category: MemoryCategory) -> list[MemoryEntry]:
        text = path.read_text(encoding="utf-8")
        entries: list[MemoryEntry] = []
        for line in text.splitlines():
            m = re.match(r"^- \*\*(.+?)\*\*:\s*(.+)$", line)
            if m:
                entries.append(MemoryEntry(
                    id=uuid.uuid4().hex[:8],
                    key=m.group(1),
                    content=m.group(2).strip(),
                    category=category,
                    timestamp=path.stem,
                ))
        return entries
