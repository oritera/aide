"""Canonical workspace layout and rejection of unsupported historical layouts."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict

LAYOUT_VERSION = "4"
LAYOUT_VERSION_FILE = ".layout-version"


class WorkspaceLayout(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    root: Path

    @property
    def sessions_root(self) -> Path:
        return self.root / "sessions"

    @property
    def conflicts_root(self) -> Path:
        return self.root / "conflicts"

    @property
    def runtime_state_path(self) -> Path:
        return self.root / "runtime.json"

    @property
    def memory_path(self) -> Path:
        return self.root / "memory.md"

    @property
    def history_path(self) -> Path:
        return self.root / "history.md"

    @property
    def memory_lock_path(self) -> Path:
        return self.root / ".memory.lock"

    @property
    def layout_version_path(self) -> Path:
        return self.root / LAYOUT_VERSION_FILE


def workspace_layout(root: Path) -> WorkspaceLayout:
    return WorkspaceLayout(root=root)


def safe_stem(value: str) -> str:
    normalized = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in value)
    return normalized or "item"


def ensure_workspace_layout(root: Path) -> WorkspaceLayout:
    layout = workspace_layout(root)
    layout.root.mkdir(parents=True, exist_ok=True)
    layout.sessions_root.mkdir(parents=True, exist_ok=True)
    layout.conflicts_root.mkdir(parents=True, exist_ok=True)
    _ensure_markdown_file(layout.memory_path, "# Memory\n\n")
    _ensure_markdown_file(layout.history_path, "# History\n\n")
    return layout


def migrate_workspace_layout(root: Path) -> WorkspaceLayout:
    layout = ensure_workspace_layout(root)
    unsupported_artifacts = _unsupported_layout_artifacts(layout)
    if unsupported_artifacts:
        joined = ", ".join(
            path.relative_to(layout.root).as_posix()
            for path in unsupported_artifacts
        )
        raise RuntimeError(
            "Unsupported workspace layout is no longer supported. "
            f"Remove or manually migrate these paths under {layout.root}: {joined}"
        )
    layout.layout_version_path.write_text(LAYOUT_VERSION, encoding="utf-8")
    return layout


def _unsupported_conversations_dir(layout: WorkspaceLayout) -> Path:
    return layout.sessions_root / "conversations"


def _unsupported_traces_dir(layout: WorkspaceLayout) -> Path:
    return layout.sessions_root / "traces"


def _unsupported_layout_artifacts(layout: WorkspaceLayout) -> list[Path]:
    artifacts: list[Path] = []
    root_names = {child.name for child in layout.root.iterdir()} if layout.root.exists() else set()
    if "MEMORY.md" in root_names:
        artifacts.append(layout.root / "MEMORY.md")
    if "HISTORY.md" in root_names:
        artifacts.append(layout.root / "HISTORY.md")
    if "memory" in root_names:
        artifacts.append(layout.root / "memory")
    if "memories" in root_names:
        artifacts.append(layout.root / "memories")

    sessions_names = (
        {child.name for child in layout.sessions_root.iterdir()}
        if layout.sessions_root.exists()
        else set()
    )
    if "conversations" in sessions_names:
        artifacts.append(_unsupported_conversations_dir(layout))
    if "traces" in sessions_names:
        artifacts.append(_unsupported_traces_dir(layout))
    return artifacts


def _ensure_markdown_file(path: Path, content: str) -> None:
    if path.exists():
        return
    path.write_text(content, encoding="utf-8")
