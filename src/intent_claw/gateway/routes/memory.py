"""Memory endpoints — read/write workspace `memory.md` plus structured entries."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from intent_claw.gateway.deps import get_workspace_manager
from intent_claw.workspace.layout import workspace_layout
from intent_claw.workspace.manager import WorkspaceManager

memory_router = APIRouter(tags=["memory"])

_ENTRY_RE = re.compile(r"^- \*\*(.+?)\*\*:\s*(.+)$")


class MemoryBody(BaseModel):
    content: str


class EntryBody(BaseModel):
    key: str
    content: str


def _memory_path(name: str, mgr: WorkspaceManager) -> Path:
    ws = mgr.get_workspace(name)
    if ws is None:
        raise HTTPException(404, f"Workspace '{name}' not found")
    layout = workspace_layout(mgr.resolve_config_root(name))
    return layout.memory_path


def _parse_entries(text: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for line in text.splitlines():
        match = _ENTRY_RE.match(line)
        if match:
            entries.append({"key": match.group(1), "content": match.group(2).strip()})
    return entries


def _replace_entry(text: str, target_key: str, new_line: str | None) -> str:
    lines = text.splitlines(keepends=True)
    result: list[str] = []
    found = False
    for line in lines:
        match = _ENTRY_RE.match(line.rstrip("\n"))
        if match and match.group(1) == target_key and not found:
            found = True
            if new_line is not None:
                result.append(new_line if new_line.endswith("\n") else new_line + "\n")
            continue
        result.append(line)
    if not found:
        raise HTTPException(404, f"Entry '{target_key}' not found")
    return "".join(result)


@memory_router.get("/workspaces/{name}/memory")
async def get_memory(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, str]:
    """Read workspace `memory.md`."""
    path = _memory_path(name, mgr)
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    return {"content": content}


@memory_router.put("/workspaces/{name}/memory")
async def update_memory(
    name: str,
    body: MemoryBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, bool]:
    """Write workspace `memory.md`."""
    path = _memory_path(name, mgr)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body.content, encoding="utf-8")
    return {"updated": True}


@memory_router.get("/workspaces/{name}/memory/entries")
async def list_memory_entries(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> dict:
    """Parse workspace `memory.md` and return structured entries."""
    path = _memory_path(name, mgr)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    return {"entries": _parse_entries(text)}


@memory_router.post("/workspaces/{name}/memory/entries", status_code=201)
async def add_memory_entry(
    name: str,
    body: EntryBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> dict:
    """Append a new entry to workspace `memory.md`."""
    path = _memory_path(name, mgr)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("# Memory\n\n", encoding="utf-8")
    line = f"- **{body.key}**: {body.content}\n"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line)
    return {"added": True, "key": body.key}


@memory_router.put("/workspaces/{name}/memory/entries/{key:path}")
async def update_memory_entry(
    name: str,
    key: str,
    body: EntryBody,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> dict:
    """Update an existing entry by key."""
    path = _memory_path(name, mgr)
    if not path.exists():
        raise HTTPException(404, f"Entry '{key}' not found")
    text = path.read_text(encoding="utf-8")
    new_line = f"- **{body.key}**: {body.content}"
    updated = _replace_entry(text, key, new_line)
    path.write_text(updated, encoding="utf-8")
    return {"updated": True, "key": body.key}


@memory_router.delete("/workspaces/{name}/memory/entries/{key:path}")
async def delete_memory_entry(
    name: str,
    key: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
) -> dict:
    """Delete an entry by key."""
    path = _memory_path(name, mgr)
    if not path.exists():
        raise HTTPException(404, f"Entry '{key}' not found")
    text = path.read_text(encoding="utf-8")
    updated = _replace_entry(text, key, None)
    path.write_text(updated, encoding="utf-8")
    return {"deleted": True, "key": key}
