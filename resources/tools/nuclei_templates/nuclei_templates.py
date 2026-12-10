"""Nuclei Templates tools — @toolset("nuclei_templates")."""

from __future__ import annotations

import os
from pathlib import Path

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.tools.corpus import read_corpus_file, search_corpus


NUCLEI_TEMPLATES_ROOT = Path("/root/nuclei-templates")
_DEFAULT_NUCLEI_TEMPLATES_ROOT = NUCLEI_TEMPLATES_ROOT
_FALLBACK_NUCLEI_TEMPLATES_ROOT = Path.home() / ".aide-corpora" / "nuclei-templates"


namespace("nuclei_templates")
toolset("nuclei_templates")


def _readable_existing_path(path: Path) -> Path | None:
    try:
        if path.exists():
            return path.resolve()
    except (OSError, PermissionError):
        return None
    return None


def _nuclei_templates_root() -> Path:
    if NUCLEI_TEMPLATES_ROOT != _DEFAULT_NUCLEI_TEMPLATES_ROOT:
        return NUCLEI_TEMPLATES_ROOT.expanduser().resolve()

    env_path = os.environ.get("AIDE_NUCLEI_TEMPLATES_ROOT", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()

    for candidate in (_FALLBACK_NUCLEI_TEMPLATES_ROOT, _DEFAULT_NUCLEI_TEMPLATES_ROOT):
        resolved = _readable_existing_path(candidate.expanduser())
        if resolved is not None:
            return resolved

    return _FALLBACK_NUCLEI_TEMPLATES_ROOT.expanduser().resolve()


@tool()
def search(pattern: str, *, path: str = "", glob_filter: str = "*.yaml", max_results: int = 20) -> str:
    """Search nuclei templates by CVE ID, product name, tag, or any keyword.

    Args:
        pattern: Regex or literal pattern accepted by ripgrep (e.g. "CVE-2024-36401", "geoserver", "rce").
        path: Optional relative subdirectory under the nuclei-templates root (e.g. "http/cves/2024").
        glob_filter: Optional file glob, default ``*.yaml``.
        max_results: Maximum number of matches to return.
    """
    return search_corpus(
        pattern,
        root=_nuclei_templates_root(),
        path=path,
        glob_filter=glob_filter,
        max_results=max_results,
        root_error_label="nuclei-templates root",
        path_error_label="nuclei-templates path",
        escape_error_label="nuclei-templates root",
        timeout_error_label="nuclei-templates search",
        failure_error_label="nuclei-templates search",
    )


@tool()
def read(path: str, *, from_line: int = 1, lines: int = 200) -> str:
    """Read a nuclei template file to get full exploit details.

    Args:
        path: Relative path under the nuclei-templates root (e.g. "http/cves/2024/CVE-2024-36401.yaml").
        from_line: Starting line number (1-based).
        lines: Number of lines to return.
    """
    return read_corpus_file(
        path,
        root=_nuclei_templates_root(),
        from_line=from_line,
        lines=lines,
        root_error_label="nuclei-templates root",
        file_error_label="nuclei template",
        escape_error_label="nuclei-templates root",
    )
