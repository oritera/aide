"""Memory tool implementations — importable from tests.

The MTP-decorated versions live in ``resources/tools/memory.py``;
this module holds the pure logic so tests can import directly.
"""

from __future__ import annotations

import re

from intent_claw.lib.fileio import atomic_write_text, exclusive_file_lock
from intent_claw.tools import _get_workspace
from intent_claw.workspace.layout import workspace_layout

_WEIGHT_RE = re.compile(r"\[(\d+(?:\.\d+)?)\]\s*$")

def memory_search(query: str, *, limit: int = 10) -> str:
    """Mandatory recall step — search workspace memory.md."""
    from intent_claw.memory.markdown import MarkdownMemory

    ws = _get_workspace()
    memory = MarkdownMemory(ws)

    all_entries = memory._read_all_entries_sync()
    keywords = query.lower().split()
    if not keywords:
        entries = all_entries[:limit]
    else:
        scored = []
        for entry in all_entries:
            content_lower = f"{entry.key} {entry.content}".lower()
            matched = sum(1 for kw in keywords if kw in content_lower)
            if matched > 0:
                entry.score = matched / len(keywords)
                scored.append(entry)
        scored.sort(key=lambda e: e.score or 0, reverse=True)
        entries = scored[:limit]

    if not entries:
        return f"No memory entries matching '{query}'"

    lines: list[str] = []
    for e in entries:
        score_str = f" (score={e.score:.2f})" if e.score else ""
        lines.append(f"- [{e.timestamp}] **{e.key}**: {e.content}{score_str}")
    return "\n".join(lines)


def memory_get(path: str, *, from_line: int = 1, lines: int = 50) -> str:
    """Read a snippet from `memory.md` or `history.md`."""
    ws = _get_workspace()
    layout = workspace_layout(ws)
    normalized = path.strip().replace("\\", "/")
    allowed = {
        "memory.md": layout.memory_path.resolve(),
        "history.md": layout.history_path.resolve(),
    }
    target = allowed.get(normalized)
    if target is None:
        return f"Error: path '{path}' is not a workspace memory file. Use 'memory.md' or 'history.md'."

    if not target.exists():
        return f"File not found: {normalized}"

    all_lines = target.read_text(encoding="utf-8").splitlines()
    start = max(from_line - 1, 0)
    end = start + lines
    snippet = all_lines[start:end]

    header = f"## {normalized} (lines {start + 1}\u2013{min(end, len(all_lines))} of {len(all_lines)})"
    return header + "\n" + "\n".join(snippet)


def _load_doc() -> tuple["Path", "MarkdownDoc"]:
    """Load workspace `memory.md` as a MarkdownDoc."""
    from intent_claw.memory.doc import MarkdownDoc
    ws = _get_workspace()
    layout = workspace_layout(ws)
    mem_path = layout.memory_path
    if mem_path.exists():
        text = mem_path.read_text(encoding="utf-8")
    else:
        text = "# Memory\n\n"
    return mem_path, MarkdownDoc.parse(text)


def _save_doc(path: "Path", doc: "MarkdownDoc") -> None:
    """Save a MarkdownDoc back to file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, doc.render(), encoding="utf-8")


def _memory_lock_path() -> "Path":
    ws = _get_workspace()
    layout = workspace_layout(ws)
    return layout.memory_lock_path


def _normalize_confidence(value: object) -> float | None:
    """Coerce LLM-produced confidence values to float. System boundary — input is untyped MTP arg."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0.0, min(float(value), 1.0))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return max(0.0, min(float(text), 1.0))
        except ValueError:
            return None
    return None


def _normalize_bulk_entries(entries: object) -> tuple[list[tuple[str, str]], int]:
    """Parse LLM-produced bulk entries. System boundary — isinstance checks are intentional."""
    if not isinstance(entries, list):
        return [], 0

    normalized: list[tuple[str, str]] = []
    skipped = 0
    for item in entries:
        if not isinstance(item, dict):
            skipped += 1
            continue

        key = str(item.get("key") or "").strip()
        content = str(item.get("content") or item.get("fact") or "").strip()
        if not key or not content:
            skipped += 1
            continue

        confidence = _normalize_confidence(item.get("confidence"))
        if confidence is not None and _WEIGHT_RE.search(content) is None:
            content = f"{content} [{confidence:.2f}]"
        normalized.append((key, content))
    return normalized, skipped


def memory_write(key: str, content: str) -> str:
    """Write a fact to workspace `memory.md` (upsert)."""
    with exclusive_file_lock(_memory_lock_path()):
        path, doc = _load_doc()
        doc.set(key, content)
        _save_doc(path, doc)
    return f"Written to memory.md: {key}"


def memory_write_many(entries: list[dict[str, object]]) -> str:
    """Write multiple facts to workspace `memory.md` in one atomic update."""
    normalized, skipped = _normalize_bulk_entries(entries)
    if not normalized:
        return "No valid memory entries to write"

    with exclusive_file_lock(_memory_lock_path()):
        path, doc = _load_doc()
        for key, content in normalized:
            doc.set(key, content)
        _save_doc(path, doc)

    keys = list(dict.fromkeys(key for key, _ in normalized))
    message = f"Written {len(keys)} entries to memory.md: {', '.join(keys)}"
    if skipped:
        message += f" (skipped {skipped} invalid)"
    return message


def commit_progress(facts: list[dict[str, object]]) -> str:
    """Explicitly sync reusable progress facts into shared runtime memory."""
    return memory_write_many(facts)


def memory_forget(key: str) -> str:
    """Remove a fact from workspace `memory.md` by key."""
    with exclusive_file_lock(_memory_lock_path()):
        path, doc = _load_doc()
        if doc.remove(key):
            _save_doc(path, doc)
            return f"Removed from memory.md: {key}"
    return f"Not found: {key}"


def memory_decay(factor: float = 0.9) -> str:
    """Multiply all [weight] values in workspace `memory.md` by factor."""
    with exclusive_file_lock(_memory_lock_path()):
        path, doc = _load_doc()
        count = doc.decay(factor)
        _save_doc(path, doc)
    return f"Decayed {count} entries by factor {factor}"


def memory_prune(threshold: float = 0.1) -> str:
    """Remove entries with [weight] below threshold from workspace `memory.md`."""
    with exclusive_file_lock(_memory_lock_path()):
        path, doc = _load_doc()
        count = doc.prune(threshold)
        _save_doc(path, doc)
    return f"Pruned {count} entries below {threshold}"
