"""Unified YAML frontmatter parsing for all markdown resources.

All markdown-based resources (prompts, tasks, skills, memories) share the
same frontmatter format:

    ---
    description: What this resource does
    tags:
      - action
      - security
    ---

    # Markdown body here

This module provides canonical parse/strip functions used by all loaders.
Replaces duplicate implementations in intent_core.runtime.skills and
intent_claw.workspace.manager.
"""

from __future__ import annotations

import logging
import re

import yaml

from intent_claw.models.types import JsonObject

log = logging.getLogger(__name__)

# Handles both Unix (\n) and Windows (\r\n) line endings.
_FRONTMATTER_RE = re.compile(r"^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)")


def parse_frontmatter(text: str) -> JsonObject:
    """Extract YAML frontmatter from a markdown document.

    Returns the parsed dict, or {} if no frontmatter or parsing fails.
    """
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        return {}
    try:
        payload = yaml.safe_load(match.group(1))
    except Exception:
        log.debug("Failed to parse markdown frontmatter", exc_info=True)
        return {}
    return payload if isinstance(payload, dict) else {}


def strip_frontmatter(text: str) -> str:
    """Remove YAML frontmatter block, returning only the body."""
    return _FRONTMATTER_RE.sub("", text, count=1).strip()


def first_heading(text: str) -> str:
    """Extract the first markdown heading as a description fallback."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
    return ""


def extract_tags(metadata: JsonObject) -> list[str]:
    """Extract a list of string tags from metadata."""
    raw = metadata.get("tags")
    if isinstance(raw, list):
        return [str(t) for t in raw if isinstance(t, str)]
    if isinstance(raw, str):
        return [t.strip() for t in raw.split(",") if t.strip()]
    return []
