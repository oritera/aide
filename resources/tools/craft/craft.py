"""Craft workspace tools — @toolset("craft").

Tools for self-improving workspaces. All content is markdown
with YAML frontmatter (L0 description, L1 first section, L2 full body).
MTP-decorated wrappers; pure logic lives in ``intent_claw.tools.craft``.
"""

from __future__ import annotations

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.tools.craft import (
    craft_ls as _ls,
    craft_read as _read,
    craft_recall as _recall,
    craft_save as _save,
    craft_status as _status,
)

namespace("aide")
toolset("craft")


@tool()
def craft_recall(query: str, *, scope: str = "all", limit: int = 5) -> str:
    """Search craft workspace using deterministic retrieval.

    Collects L0 summaries (frontmatter description) from all craft files,
    ranks them by deterministic keyword/path overlap, then returns L1
    overviews (first ## section) of top matches.

    Args:
        query: Search query.
        scope: Directory scope — "all", "knowledge", "cases", or "playbook".
        limit: Maximum results (default 5).
    """
    return _recall(query, scope=scope, limit=limit)


@tool()
def craft_save(path: str, content: str, *, tags: str = "", merge: bool = False) -> str:
    """Write markdown to a craft workspace path.

    Auto-injects YAML frontmatter if missing (description as L0,
    tags, created_at). Auto-updates parent index.md with L0 summary.

    When merge=True and the file already exists, performs deterministic
    safe merge: duplicate content is skipped, matching sections are
    extended with only new blocks, and new sections are appended without
    overwriting the existing document.

    Args:
        path: Relative path from project root (e.g. "playbook/rules.md").
        content: Markdown content to write.
        tags: Optional comma-separated tags.
        merge: If True, intelligently merge into existing file.
    """
    return _save(path, content, tags=tags, merge=merge)


@tool()
def craft_read(path: str, *, layer: str = "l1") -> str:
    """Read a craft document at a specific layer.

    Like OpenViking's abstract()/overview()/read():
    - l0: One-line summary from frontmatter description (~100 tokens)
    - l1: First ## section — overview (~500 tokens)
    - l2: Full body without frontmatter

    Args:
        path: Relative path from project root.
        layer: "l0" (abstract), "l1" (overview), or "l2" (full body).
    """
    return _read(path, layer=layer)


@tool()
def craft_ls(*, scope: str = "all") -> str:
    """List craft entries with L0 summaries.

    Quick inventory of the craft workspace — like OpenViking's ls().

    Args:
        scope: "all", "knowledge", "cases", or "playbook".
    """
    return _ls(scope=scope)


@tool()
def craft_status() -> str:
    """Craft workspace statistics — entry counts per directory."""
    return _status()
