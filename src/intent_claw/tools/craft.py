"""Craft workspace tool implementations — importable from tests.

The MTP-decorated versions live in ``resources/tools/craft.py``;
this module holds the pure logic so tests can import directly.

Craft document format (like SKILL.md):
  ---
  description: One-line summary (L0)
  tags: [tag1, tag2]
  created_at: 2026-04-05
  ---

  ## Overview          ← L1 (first ## section, auto-parsed)

  Key insights...

  ## Details           ← L2 (rest of the body)

  Full content...

Tools:
  craft_recall  — deterministic retrieval across craft directories
  craft_save    — write markdown with auto-frontmatter, auto-index, and safe merge
  craft_read    — read a craft document at a specific layer (L0/L1/L2)
  craft_ls      — list craft entries with L0 summaries
  craft_status  — workspace statistics
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

from intent_claw.lib.fileio import atomic_write_text, exclusive_file_lock
from intent_claw.lib.markdown import parse_frontmatter, strip_frontmatter
from intent_claw.tools import _get_project_root


# ── Helpers ──────────────────────────────────────────────────────────


def _project_root() -> Path:
    return _get_project_root()


def _ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


_CRAFT_DIRS = ("knowledge", "cases", "playbook")


def _craft_lock_path(root: Path) -> Path:
    return root / ".craft.lock"


def craft_save_at_root(root: Path, path: str, content: str, *, tags: str = "", merge: bool = False) -> str:
    """Root-scoped variant of ``craft_save`` for non-tool callers."""
    parts = Path(path).parts
    if not parts or parts[0] not in _CRAFT_DIRS:
        return f"Error: path must start with one of {_CRAFT_DIRS}"

    target = root / path
    with exclusive_file_lock(_craft_lock_path(root)):
        if merge and target.exists():
            existing = target.read_text(encoding="utf-8")
            result = _merge_content(existing, content)
            if result.action == "skip":
                return f"Skipped {path}: already captured"
            if result.action != "patch":
                raise RuntimeError(
                    f"merge=True on existing document must resolve to patch/skip, got {result.action!r}",
                )

            merged = _ensure_frontmatter(result.content, tags)
            atomic_write_text(target, merged, encoding="utf-8")
            l0 = _extract_l0(merged)
            _auto_index(root, path, l0, tags)
            return f"Merged into {path} ({result.summary})"

        _ensure(target.parent)
        content_with_fm = _ensure_frontmatter(content, tags)
        atomic_write_text(target, content_with_fm, encoding="utf-8")

        l0 = _extract_l0(content_with_fm)
        _auto_index(root, path, l0, tags)

        return f"Saved {path} ({len(content_with_fm)} chars)"


# ── L0 / L1 / L2 parsing ────────────────────────────────────────────


def _extract_l0(content: str) -> str:
    """Extract L0 summary from markdown content.

    If frontmatter has ``description``, use it.
    Otherwise, take the first non-heading non-empty line (max 150 chars).
    """
    meta = parse_frontmatter(content)
    desc = meta.get("description", "")
    if desc:
        return str(desc)[:150]

    body = strip_frontmatter(content)
    for line in body.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped[:150]
    # Fallback: first heading
    for line in body.splitlines():
        if line.strip().startswith("#"):
            return line.strip().lstrip("#").strip()[:150]
    return body[:150]


def _extract_l1(path: Path) -> str:
    """Extract L1 (first ## section) from a craft markdown file."""
    if not path.exists():
        return ""
    body = strip_frontmatter(path.read_text(encoding="utf-8"))
    lines = body.splitlines()

    # Find first ## heading
    start = -1
    for i, line in enumerate(lines):
        if line.strip().startswith("## "):
            start = i
            break
    if start < 0:
        # No ## section — return first paragraph as fallback
        return body[:300]

    # Collect until next ## heading
    section_lines = []
    for line in lines[start + 1:]:
        if line.strip().startswith("## "):
            break
        section_lines.append(line)

    return "\n".join(section_lines).strip()[:500]


def _ensure_frontmatter(content: str, tags: str = "") -> str:
    """Inject YAML frontmatter if content doesn't already have it."""
    if content.lstrip().startswith("---"):
        return content  # Already has frontmatter

    # Extract L0 from body
    l0 = _extract_l0(content)

    # Build frontmatter
    meta: dict[str, object] = {"description": l0, "created_at": _today()}
    if tags:
        meta["tags"] = [t.strip() for t in tags.split(",") if t.strip()]

    fm = yaml.dump(meta, allow_unicode=True, default_flow_style=False).strip()
    return f"---\n{fm}\n---\n\n{content}"


# ── Index management ─────────────────────────────────────────────────


def _upsert_index(index_path: Path, key: str, description: str, tags: str = "") -> None:
    """Upsert a ``- **key**: description`` entry in an index.md file."""
    _ensure(index_path.parent)
    if not index_path.exists():
        atomic_write_text(index_path, f"# {index_path.parent.name}\n\n", encoding="utf-8")

    text = index_path.read_text(encoding="utf-8")
    tag_str = f" [{tags}]" if tags else ""
    new_line = f"- **{key}**: {description}{tag_str}"
    pattern = rf"^- \*\*{re.escape(key)}\*\*:.*$"

    if re.search(pattern, text, re.MULTILINE):
        text = re.sub(pattern, new_line, text, flags=re.MULTILINE)
    else:
        text = text.rstrip() + "\n" + new_line + "\n"
    atomic_write_text(index_path, text, encoding="utf-8")


# ── Merge (distillation core) ────────────────────────────────────────


@dataclass
class MergeResult:
    """Result of a merge decision — mirrors OpenViking's skip/patch/create."""

    action: str  # "skip" | "patch" | "create"
    content: str  # merged content (only meaningful for "patch")
    summary: str  # human-readable description of what happened


def _normalize_text(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.strip().splitlines())


def _split_blocks(text: str) -> list[str]:
    return [block.strip() for block in re.split(r"\n\s*\n", text.strip()) if block.strip()]


def _merge_block_text(existing: str, new_content: str) -> str:
    merged = _split_blocks(existing)
    seen = {_normalize_text(block) for block in merged}
    for block in _split_blocks(new_content):
        normalized = _normalize_text(block)
        if normalized in seen:
            continue
        seen.add(normalized)
        merged.append(block)
    return "\n\n".join(merged).strip()


def _parse_sections(body: str) -> tuple[str, list[tuple[str, str]]]:
    preamble_lines: list[str] = []
    sections: list[tuple[str, str]] = []
    current_title: str | None = None
    current_lines: list[str] = []

    for line in body.splitlines():
        if line.strip().startswith("## "):
            if current_title is None:
                preamble = "\n".join(preamble_lines).strip()
            else:
                sections.append((current_title, "\n".join(current_lines).strip()))
            current_title = line.strip()[3:].strip()
            current_lines = []
            continue
        if current_title is None:
            preamble_lines.append(line)
        else:
            current_lines.append(line)

    if current_title is None:
        return "\n".join(preamble_lines).strip(), []

    sections.append((current_title, "\n".join(current_lines).strip()))
    return "\n".join(preamble_lines).strip(), sections


def _render_sections(preamble: str, sections: list[tuple[str, str]]) -> str:
    parts: list[str] = []
    if preamble.strip():
        parts.append(preamble.strip())
    for title, content in sections:
        section = f"## {title}".rstrip()
        if content.strip():
            section = f"{section}\n{content.strip()}"
        parts.append(section)
    return "\n\n".join(parts).strip()


def _merge_content(existing: str, new_content: str) -> MergeResult:
    """Decide how to merge *new_content* into an *existing* document.

    Merge is deterministic:
    - duplicate content -> skip
    - matching ``##`` sections -> append only new unique blocks
    - new sections -> append without overwriting existing sections
    """
    existing_body = strip_frontmatter(existing).strip()
    new_body = strip_frontmatter(new_content).strip()

    if not new_body:
        return MergeResult("skip", existing_body, "empty")

    normalized_existing = _normalize_text(existing_body)
    normalized_new = _normalize_text(new_body)
    if normalized_new and normalized_new in normalized_existing:
        return MergeResult("skip", existing_body, "duplicate")

    existing_preamble, existing_sections = _parse_sections(existing_body)
    new_preamble, new_sections = _parse_sections(new_body)

    if not existing_sections and not new_sections:
        merged_body = _merge_block_text(existing_body, new_body)
        if _normalize_text(merged_body) == normalized_existing:
            return MergeResult("skip", existing_body, "duplicate")
        return MergeResult("patch", merged_body, "merged")

    section_order: list[str] = []
    merged_sections: dict[str, str] = {}
    for title, content in existing_sections:
        section_order.append(title)
        merged_sections[title] = content

    changed = False
    for title, content in new_sections:
        if title in merged_sections:
            merged = _merge_block_text(merged_sections[title], content)
            if _normalize_text(merged) != _normalize_text(merged_sections[title]):
                merged_sections[title] = merged
                changed = True
            continue
        section_order.append(title)
        merged_sections[title] = content.strip()
        changed = True

    merged_preamble = _merge_block_text(existing_preamble, new_preamble)
    if _normalize_text(merged_preamble) != _normalize_text(existing_preamble):
        changed = True

    if not changed:
        return MergeResult("skip", existing_body, "duplicate")

    merged_body = _render_sections(
        merged_preamble,
        [(title, merged_sections[title]) for title in section_order],
    )
    return MergeResult("patch", merged_body, "merged")


# ── craft_save ───────────────────────────────────────────────────────


def craft_save(path: str, content: str, *, tags: str = "", merge: bool = False) -> str:
    """Write markdown to a craft path with auto-frontmatter and auto-index.

    When *merge* is True and the target file already exists, merge is
    deterministic and non-destructive: duplicates are skipped and new
    material is integrated into the existing document without overwrite.

    Args:
        path: Relative path from project root (must start with a craft dir).
        content: Markdown content to write.
        tags: Optional comma-separated tags.
        merge: If True, intelligently merge into existing file instead of overwriting.
    """
    return craft_save_at_root(_project_root(), path, content, tags=tags, merge=merge)


def _auto_index(root: Path, path: str, l0: str, tags: str) -> None:
    """Update parent directory's index.md with the L0 description."""
    parts = Path(path).parts

    # cases/{case-id}/*.md → update cases/index.md
    if parts[0] == "cases" and len(parts) >= 3:
        _upsert_index(root / "cases" / "index.md", parts[1], l0, tags)

    # knowledge/sources/{id}.md → update knowledge/index.md
    elif parts[0] == "knowledge" and len(parts) >= 3 and parts[1] == "sources":
        source_id = Path(parts[2]).stem
        _upsert_index(root / "knowledge" / "index.md", source_id, l0, tags)

    # knowledge/curated/{topic}.md → also update knowledge/index.md
    elif parts[0] == "knowledge" and len(parts) >= 3 and parts[1] == "curated":
        topic = Path(parts[2]).stem
        _upsert_index(root / "knowledge" / "index.md", f"curated:{topic}", l0, tags)


# ── craft_recall ─────────────────────────────────────────────────────


def craft_recall_at_root(root: Path, query: str, *, scope: str = "all", limit: int = 5) -> str:
    """Root-scoped variant of ``craft_recall`` for non-tool callers."""
    l0_entries = _collect_l0(root, scope)
    if not l0_entries:
        return f"No craft documents found (scope={scope})"

    selected = _keyword_rank(query, l0_entries, limit)
    if not selected:
        return f"No craft entries matching '{query}'"

    results: list[str] = []
    for rel_path, l0_desc in selected:
        full_path = root / rel_path
        l1 = _extract_l1(full_path)
        short_l1 = l1[:300] if l1 else "(no overview section)"
        results.append(f"**[{rel_path}]** {l0_desc}\n  {short_l1}")

    return "\n\n".join(results)


def craft_recall(query: str, *, scope: str = "all", limit: int = 5) -> str:
    """Deterministic retrieval across craft directories.

    1. Collect L0 (frontmatter description) from all craft files
    2. Rank by deterministic keyword/path overlap
    3. Return L1 (first ## section) of top matches

    Args:
        query: Search query.
        scope: "all", "knowledge", "cases", or "playbook".
        limit: Maximum results.
    """
    return craft_recall_at_root(_project_root(), query, scope=scope, limit=limit)


def _collect_l0(root: Path, scope: str) -> list[tuple[str, str]]:
    """Collect (relative_path, L0_description) from craft markdown files."""
    entries: list[tuple[str, str]] = []

    dirs_to_scan: list[str] = []
    if scope == "all":
        dirs_to_scan = [d for d in _CRAFT_DIRS if d != "metrics"]
    elif scope in _CRAFT_DIRS:
        dirs_to_scan = [scope]
    else:
        return entries

    for dir_name in dirs_to_scan:
        craft_dir = root / dir_name
        if not craft_dir.exists():
            continue
        for md_file in sorted(craft_dir.rglob("*.md")):
            if md_file.name == "index.md":
                continue  # Skip index files — they're derived
            try:
                content = md_file.read_text(encoding="utf-8")
            except Exception:
                continue
            l0 = _extract_l0(content)
            rel = md_file.relative_to(root).as_posix()
            entries.append((rel, l0))

    return entries


def _keyword_rank(query: str, entries: list[tuple[str, str]], limit: int) -> list[tuple[str, str]]:
    """Rank entries by keyword overlap on path + L0 description."""
    keywords = query.lower().split()
    if not keywords:
        return entries[:limit]

    scored: list[tuple[str, str, float]] = []
    for path, desc in entries:
        haystack = f"{path} {desc}".lower()
        matched = sum(1 for kw in keywords if kw in haystack)
        if matched > 0:
            scored.append((path, desc, matched / len(keywords)))
    scored.sort(key=lambda x: x[2], reverse=True)
    return [(p, d) for p, d, _ in scored[:limit]]


# ── craft_read ──────────────────────────────────────────────────────


def craft_read(path: str, *, layer: str = "l1") -> str:
    """Read a craft document at a specific layer.

    Mirrors OpenViking's ``abstract()`` / ``overview()`` / ``read()``.

    Args:
        path: Relative path from project root.
        layer: ``"l0"`` (abstract), ``"l1"`` (overview), or ``"l2"`` (full body).
    """
    root = _project_root()
    target = root / path
    if not target.exists():
        return f"Not found: {path}"

    content = target.read_text(encoding="utf-8")
    if layer == "l0":
        return _extract_l0(content)
    elif layer == "l1":
        return _extract_l1(target)
    else:  # l2
        return strip_frontmatter(content)


# ── craft_ls ────────────────────────────────────────────────────────


def craft_ls(*, scope: str = "all") -> str:
    """List craft entries with L0 summaries.

    Mirrors OpenViking's ``ls()`` — gives the agent a quick inventory.

    Args:
        scope: ``"all"``, ``"knowledge"``, ``"cases"``, or ``"playbook"``.
    """
    root = _project_root()
    entries = _collect_l0(root, scope)
    if not entries:
        return f"No entries (scope={scope})"
    lines = [f"- **{path}**: {desc}" for path, desc in entries]
    return f"{len(entries)} entries:\n" + "\n".join(lines)


# ── craft_status ────────────────────────────────────────────────────


def craft_status() -> str:
    """Craft workspace statistics — entry counts per directory."""
    root = _project_root()
    parts: list[str] = []
    total = 0
    for d in _CRAFT_DIRS:
        dir_path = root / d
        if not dir_path.exists():
            parts.append(f"- {d}: 0 entries")
            continue
        count = sum(1 for f in dir_path.rglob("*.md") if f.name != "index.md")
        total += count
        parts.append(f"- {d}: {count} entries")
    parts.append(f"- **total**: {total}")
    return "\n".join(parts)
