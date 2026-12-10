"""Generic bounded read/search helpers for workspace-bound file corpora."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path


def resolve_corpus_root(root: Path) -> Path:
    return root.resolve()


def resolve_corpus_path(path: str, *, root: Path) -> Path:
    base = resolve_corpus_root(root)
    candidate = Path(path)
    resolved = candidate.resolve() if candidate.is_absolute() else (base / candidate).resolve()
    if not resolved.is_relative_to(base):
        raise PermissionError(f"Path escapes {base}")
    return resolved


def read_corpus_file(
    path: str,
    *,
    root: Path,
    from_line: int = 1,
    lines: int = 120,
    encoding: str = "utf-8",
    max_read_lines: int = 400,
    root_error_label: str,
    file_error_label: str,
    escape_error_label: str,
) -> str:
    """Read a bounded snippet from a file inside a fixed corpus root."""

    base = resolve_corpus_root(root)
    if not base.exists():
        raise FileNotFoundError(f"{root_error_label} not found: {base}")

    try:
        target = resolve_corpus_path(path, root=base)
    except PermissionError as exc:
        raise PermissionError(f"Path escapes {escape_error_label}: {path}") from exc

    if not target.is_file():
        raise FileNotFoundError(f"{file_error_label} not found: {path}")

    bounded_lines = max(1, min(lines, max_read_lines))
    all_lines = target.read_text(encoding=encoding, errors="replace").splitlines()
    start = max(from_line - 1, 0)
    end = min(start + bounded_lines, len(all_lines))
    snippet = "\n".join(all_lines[start:end])
    rel = target.relative_to(base).as_posix()
    return f"## {rel} (lines {start + 1}-{end} of {len(all_lines)})\n{snippet}"


def search_corpus(
    pattern: str,
    *,
    root: Path,
    path: str = "",
    glob_filter: str = "",
    max_results: int = 20,
    max_allowed_results: int = 50,
    timeout_seconds: int = 30,
    root_error_label: str,
    path_error_label: str,
    escape_error_label: str,
    timeout_error_label: str,
    failure_error_label: str,
) -> str:
    """Search a fixed corpus root with ripgrep and return compact matches."""

    base = resolve_corpus_root(root)
    if not base.exists():
        raise FileNotFoundError(f"{root_error_label} not found: {base}")

    if path:
        try:
            search_root = resolve_corpus_path(path, root=base)
        except PermissionError as exc:
            raise PermissionError(f"Path escapes {escape_error_label}: {path}") from exc
    else:
        search_root = base

    if not search_root.exists():
        raise FileNotFoundError(f"{path_error_label} not found: {path}")

    rg = shutil.which("rg")
    if rg is None:
        raise RuntimeError("ripgrep (rg) not found on PATH")

    capped_results = max(1, min(max_results, max_allowed_results))
    cmd = [rg, "--json", pattern, str(search_root)]
    if glob_filter:
        cmd.extend(["--glob", glob_filter])

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"{timeout_error_label} timed out") from exc

    if result.returncode not in (0, 1):
        stderr = result.stderr.strip() or "unknown ripgrep error"
        raise RuntimeError(f"{failure_error_label} failed: {stderr}")

    matches: list[str] = []
    for raw_line in result.stdout.splitlines():
        try:
            message = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if message.get("type") != "match":
            continue
        data = message.get("data") or {}
        raw_path = ((data.get("path") or {}).get("text") or "").strip()
        if not raw_path:
            continue
        rel_path = Path(raw_path).resolve().relative_to(base).as_posix()
        line_number = int(data.get("line_number") or 0)
        text = str((data.get("lines") or {}).get("text") or "").rstrip("\n")
        matches.append(f"{rel_path}:{line_number}: {text}")
        if len(matches) >= capped_results:
            break

    if not matches:
        return "(no matches)"
    return "\n".join(matches)
