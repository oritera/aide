"""HackTricks tools — @toolset("hacktricks")."""

from __future__ import annotations

import os
from pathlib import Path

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.tools.corpus import read_corpus_file, search_corpus


HACKTRICKS_ROOT = Path("/root/hacktricks/src")
_DEFAULT_HACKTRICKS_ROOT = HACKTRICKS_ROOT
_FALLBACK_HACKTRICKS_ROOT = Path.home() / ".aide-corpora" / "hacktricks" / "src"


namespace("hacktricks")
toolset("hacktricks")


def _readable_existing_path(path: Path) -> Path | None:
    try:
        if path.exists():
            return path.resolve()
    except (OSError, PermissionError):
        return None
    return None


def _hacktricks_root() -> Path:
    if HACKTRICKS_ROOT != _DEFAULT_HACKTRICKS_ROOT:
        return HACKTRICKS_ROOT.expanduser().resolve()

    env_path = os.environ.get("AIDE_HACKTRICKS_ROOT", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()

    for candidate in (_FALLBACK_HACKTRICKS_ROOT, _DEFAULT_HACKTRICKS_ROOT):
        resolved = _readable_existing_path(candidate.expanduser())
        if resolved is not None:
            return resolved

    return _FALLBACK_HACKTRICKS_ROOT.expanduser().resolve()


@tool()
def search(pattern: str, *, path: str = "", glob_filter: str = "*.md", max_results: int = 20) -> str:
    """Search the HackTricks source tree.

    Args:
        pattern: Regex or literal pattern accepted by ripgrep.
        path: Optional relative subdirectory under the HackTricks root.
        glob_filter: Optional file glob, default ``*.md``.
        max_results: Maximum number of matches to return.
    """
    return search_corpus(
        pattern,
        root=_hacktricks_root(),
        path=path,
        glob_filter=glob_filter,
        max_results=max_results,
        root_error_label="HackTricks root",
        path_error_label="HackTricks path",
        escape_error_label="HackTricks root",
        timeout_error_label="HackTricks search",
        failure_error_label="HackTricks search",
    )


@tool()
def read(path: str, *, from_line: int = 1, lines: int = 120) -> str:
    """Read a bounded snippet from a HackTricks file.

    Args:
        path: Relative path under the HackTricks root.
        from_line: Starting line number (1-based).
        lines: Number of lines to return.
    """
    return read_corpus_file(
        path,
        root=_hacktricks_root(),
        from_line=from_line,
        lines=lines,
        root_error_label="HackTricks root",
        file_error_label="HackTricks file",
        escape_error_label="HackTricks root",
    )
