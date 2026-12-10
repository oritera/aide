"""Workspace helper utilities — session lookup and prompt text extraction."""

from __future__ import annotations

import re
import textwrap
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING

from fastapi import HTTPException

from intent_claw.models.session import Session as SessionModel
from intent_claw.workspace.manager import WorkspaceManager

if TYPE_CHECKING:
    from intent_claw.session.index import SessionIndexStore
    from intent_claw.session.manager import SessionManager

_PROMPT_SECTION_LABELS = {
    "node-name": "Node",
    "goal": "Goal",
    "output": "Output",
    "input": "Input",
    "branches": "Branches",
    "rules": "Rules",
    "examples": "Examples",
    "context": "Context",
    "guardrail": "Guardrail",
    "fallback": "Fallback",
    "user-intent": "User Intent",
    "user-message": "User Message",
    "dialectics": "Dialectics",
    "history": "History",
    "system": "System",
    "instructions": "Instructions",
}


def _titleize_prompt_tag(tag: str) -> str:
    if tag in _PROMPT_SECTION_LABELS:
        return _PROMPT_SECTION_LABELS[tag]
    return tag.replace("_", " ").replace("-", " ").title()


def _looks_like_prompt_xml(text: str) -> bool:
    trimmed = text.strip()
    if not trimmed.startswith("<"):
        return False
    return bool(re.match(r"^<([\w-]+)>", trimmed))


def _element_markdown(element: ET.Element, level: int) -> str:
    heading = "#" * min(max(level, 2), 6)
    blocks: list[str] = []

    if element.text and element.text.strip():
        blocks.append(textwrap.dedent(element.text).strip())

    for child in list(element):
        child_md = _element_markdown(child, level + 1)
        if child_md:
            blocks.append(child_md)
        if child.tail and child.tail.strip():
            blocks.append(textwrap.dedent(child.tail).strip())

    body = "\n\n".join(block for block in blocks if block.strip())
    if not body:
        return ""
    return f"{heading} {_titleize_prompt_tag(element.tag)}\n\n{body}"


def prompt_xml_to_markdown(prompt: str) -> str:
    text = textwrap.dedent(prompt).strip()
    if not text or not _looks_like_prompt_xml(text):
        return text
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return text

    if root.tag == "prompt":
        sections = [_element_markdown(child, 2) for child in list(root)]
        return "\n\n".join(section for section in sections if section.strip()).strip()
    return _element_markdown(root, 2).strip()


def humanize_markdown_value(value: object) -> object:
    if isinstance(value, str):
        return prompt_xml_to_markdown(value)
    if isinstance(value, list):
        return [humanize_markdown_value(item) for item in value]
    if isinstance(value, dict):
        return {key: humanize_markdown_value(item) for key, item in value.items()}
    return value


def extract_visible_user_message(prompt: str) -> str:
    start_tag = "<user-message>"
    end_tag = "</user-message>"
    start = prompt.find(start_tag)
    end = prompt.find(end_tag)
    if start == -1 or end == -1 or end <= start:
        return textwrap.dedent(prompt).strip()
    inner = prompt[start + len(start_tag):end]
    return textwrap.dedent(inner).strip()

def session_manager(name: str, mgr: WorkspaceManager) -> "SessionManager":
    """Get SessionManager for the workspace (uses config_root = data_root)."""
    return mgr.session_manager(name)


def session_index(name: str, mgr: WorkspaceManager) -> "SessionIndexStore":
    return mgr.session_index_store(name)


def resolve_session(
    name: str,
    session_id: str,
    mgr: WorkspaceManager,
) -> SessionModel | None:
    """Resolve an exact canonical session_id for this workspace."""
    sm = session_manager(name, mgr)
    lookup = session_id.strip()
    if not lookup:
        return None
    return sm.load(lookup)


def resolve_resume_session(
    name: str,
    session_id: str,
    mgr: WorkspaceManager,
) -> SessionModel:
    """Resolve an exact internal session_id for this workspace."""
    session = resolve_session(name, session_id, mgr)
    if session is not None:
        return session
    raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found")
