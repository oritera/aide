"""MarkdownDoc — reusable markdown key-value document model.

Operates on documents with ``- **key**: content`` entries.
Pure data structure: no filesystem, no workspace, no MTP dependency.
Input is a string, output is a string.

Usage::

    doc = MarkdownDoc.parse("# MEMORY\\n\\n- **a**: hello [0.8]\\n")
    doc.set("a", "updated [0.9]")   # upsert
    doc.remove("b")                  # delete
    doc.decay(0.9)                   # weights *= 0.9
    doc.prune(0.1)                   # drop weight < 0.1
    print(doc.render())              # back to markdown
"""

from __future__ import annotations

import re
from collections import OrderedDict

# Matches: - **key**: content
_ENTRY_RE = re.compile(r"^- \*\*(.+?)\*\*:\s*(.+)$")

# Matches a trailing [number] weight in content, e.g. "some text [0.8]"
_WEIGHT_RE = re.compile(r"\[(\d+(?:\.\d+)?)\]\s*$")


class MarkdownDoc:
    """A markdown document with ``- **key**: content`` entries."""

    __slots__ = ("_preamble", "_entries")

    def __init__(self) -> None:
        self._preamble: list[str] = []  # header lines before first entry
        self._entries: OrderedDict[str, str] = OrderedDict()

    # ── Factory ──────────────────────────────────────────────────────

    @classmethod
    def parse(cls, text: str) -> MarkdownDoc:
        """Parse markdown text into a MarkdownDoc."""
        doc = cls()
        in_preamble = True
        for line in text.splitlines():
            m = _ENTRY_RE.match(line)
            if m:
                in_preamble = False
                doc._entries[m.group(1)] = m.group(2).strip()
            elif in_preamble:
                doc._preamble.append(line)
            # Non-entry lines after preamble are silently dropped
        return doc

    # ── Core operations ──────────────────────────────────────────────

    def get(self, key: str) -> str | None:
        """Get content by key, or None."""
        return self._entries.get(key)

    def set(self, key: str, content: str) -> None:
        """Upsert — insert or update."""
        self._entries[key] = content

    def remove(self, key: str) -> bool:
        """Delete by key. Returns True if found."""
        if key in self._entries:
            del self._entries[key]
            return True
        return False

    def has(self, key: str) -> bool:
        return key in self._entries

    def keys(self) -> list[str]:
        return list(self._entries.keys())

    def items(self) -> list[tuple[str, str]]:
        return list(self._entries.items())

    def count(self) -> int:
        return len(self._entries)

    # ── Search ───────────────────────────────────────────────────────

    def search(self, query: str, limit: int = 10) -> list[tuple[str, str, float]]:
        """Keyword search. Returns (key, content, score) tuples."""
        keywords = query.lower().split()
        if not keywords:
            return [(k, v, 0.0) for k, v in list(self._entries.items())[:limit]]
        results: list[tuple[str, str, float]] = []
        for key, content in self._entries.items():
            text = f"{key} {content}".lower()
            matched = sum(1 for kw in keywords if kw in text)
            if matched > 0:
                score = matched / len(keywords)
                results.append((key, content, score))
        results.sort(key=lambda x: x[2], reverse=True)
        return results[:limit]

    # ── Weight operations (bio-pattern support) ──────────────────────

    @staticmethod
    def _get_weight(content: str) -> float | None:
        """Extract trailing [number] weight from content."""
        m = _WEIGHT_RE.search(content)
        return float(m.group(1)) if m else None

    @staticmethod
    def _set_weight(content: str, weight: float) -> str:
        """Replace or append [number] weight in content."""
        m = _WEIGHT_RE.search(content)
        tag = f"[{weight:.2f}]"
        if m:
            return content[: m.start()].rstrip() + " " + tag
        return content.rstrip() + " " + tag

    def decay(self, factor: float = 0.9) -> int:
        """Multiply all [weight] values by factor. Returns count updated."""
        count = 0
        for key in list(self._entries):
            content = self._entries[key]
            w = self._get_weight(content)
            if w is not None:
                self._entries[key] = self._set_weight(content, w * factor)
                count += 1
        return count

    def prune(self, threshold: float = 0.1) -> int:
        """Remove entries with [weight] below threshold. Returns count removed."""
        to_remove: list[str] = []
        for key, content in self._entries.items():
            w = self._get_weight(content)
            if w is not None and w < threshold:
                to_remove.append(key)
        for key in to_remove:
            del self._entries[key]
        return len(to_remove)

    # ── Serialization ────────────────────────────────────────────────

    def render(self) -> str:
        """Render back to markdown string."""
        lines: list[str] = []
        # Preamble (header lines)
        if self._preamble:
            lines.extend(self._preamble)
            # Ensure blank line between preamble and entries
            if lines and lines[-1].strip():
                lines.append("")
        # Entries
        for key, content in self._entries.items():
            lines.append(f"- **{key}**: {content}")
        # Trailing newline
        text = "\n".join(lines)
        if not text.endswith("\n"):
            text += "\n"
        return text
