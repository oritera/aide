"""Markdown frontmatter parsing utilities."""

from __future__ import annotations

import re

import yaml

from intent_core.models.types import RuntimeMap


def parse_frontmatter(text: str) -> RuntimeMap:
    """Extract YAML frontmatter from a markdown document."""
    m = re.match(r"^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)", text)
    if not m:
        return {}
    try:
        data = yaml.safe_load(m.group(1)) or {}
        return data if isinstance(data, dict) else {}
    except yaml.YAMLError:
        return {}


def strip_frontmatter(text: str) -> str:
    """Remove YAML frontmatter block from a markdown document."""
    return re.sub(r"^---\r?\n[\s\S]*?\r?\n---(?:\r?\n|$)", "", text, count=1).strip()
