"""Workspace-scoped filesystem tools for the ``mtp/fs`` toolset.

Thin wrappers that enforce workspace boundary checks on top of
standard I/O operations. These override the unrestricted MTP builtin
filesystem functions when loaded into an Aide workspace registry.
"""

from __future__ import annotations

import os
import re
import subprocess
import stat
from fnmatch import fnmatchcase
from pathlib import Path
import subprocess

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.tools import (
    _get_workspace,
    _get_project_root,
    _get_fs_root,
    _get_request_metadata,
    _safe_resolve,
)

namespace("mtp")
toolset("fs")

_ALLOWED_EXTENSIONS = {
    ".md", ".yaml", ".yml", ".txt", ".py", ".json", ".jsonl",
    ".toml", ".cfg", ".ini", ".csv", ".tsv", ".html", ".css",
    ".js", ".ts", ".sh", ".bat", ".xml", ".env", ".log",
}
_MAX_READ_BYTES = 128 * 1024  # 128 KB
_ENV_KEY_PATTERN = re.compile(r"[^A-Z0-9_]")
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


def _build_request_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for key, value in _get_request_metadata().items():
        if value is None:
            continue
        env_key = _ENV_KEY_PATTERN.sub("_", str(key).upper()).strip("_")
        if not env_key:
            continue
        env[f"AIDE_{env_key}"] = str(value)
    return env


def _is_reparse_point(entry: os.DirEntry[str]) -> bool:
    if _REPARSE_POINT == 0:
        return entry.is_symlink()
    try:
        return bool(entry.stat(follow_symlinks=False).st_file_attributes & _REPARSE_POINT)
    except OSError:
        return True


def _iter_workspace_entries(base: Path):
    stack = [base]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    entry_path = Path(entry.path)
                    yield entry_path
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_dir and not _is_reparse_point(entry):
                        stack.append(entry_path)
        except OSError:
            continue


def _glob_match(rel_path: str, pattern: str) -> bool:
    rel_parts = [part for part in rel_path.replace("\\", "/").split("/") if part]
    pattern_parts = [part for part in pattern.replace("\\", "/").split("/") if part]

    def match(pattern_index: int, rel_index: int) -> bool:
        if pattern_index == len(pattern_parts):
            return rel_index == len(rel_parts)
        part = pattern_parts[pattern_index]
        if part == "**":
            return any(
                match(pattern_index + 1, next_index)
                for next_index in range(rel_index, len(rel_parts) + 1)
            )
        if rel_index >= len(rel_parts):
            return False
        return fnmatchcase(rel_parts[rel_index], part) and match(
            pattern_index + 1,
            rel_index + 1,
        )

    return match(0, 0)


@tool()
def read(path: str, *, encoding: str = "utf-8") -> str:
    """Read a text file from the workspace.

    Args:
        path: Relative path inside workspace.
        encoding: Text encoding (default utf-8).
    """
    ws = _get_fs_root()
    target = _safe_resolve(ws, path)
    if not target.is_file():
        return f"File not found: {path}"
    if target.suffix.lower() not in _ALLOWED_EXTENSIONS:
        return f"Unsupported file type: {target.suffix}"
    try:
        content = target.read_text(encoding=encoding)
    except UnicodeDecodeError:
        return f"Cannot read binary file: {path}"
    if len(content) > _MAX_READ_BYTES:
        content = content[:_MAX_READ_BYTES] + "\n... (truncated at 128 KB)"
    return content


@tool()
def write(path: str, content: str, *, encoding: str = "utf-8") -> str:
    """Write content to a file in the workspace.

    Args:
        path: Relative path inside workspace.
        content: Text to write.
        encoding: Text encoding (default utf-8).
    """
    ws = _get_fs_root()
    target = _safe_resolve(ws, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding=encoding)
    return str(target.relative_to(ws.resolve()))


@tool()
def edit(path: str, old_string: str, new_string: str) -> str:
    """Replace an exact string in a workspace file.

    Args:
        path: Relative path inside workspace.
        old_string: Text to find (must appear exactly once).
        new_string: Replacement text.
    """
    ws = _get_fs_root()
    target = _safe_resolve(ws, path)
    if not target.is_file():
        return f"File not found: {path}"
    text = target.read_text(encoding="utf-8")
    count = text.count(old_string)
    if count == 0:
        return "old_string not found in file"
    if count > 1:
        return f"old_string is ambiguous — found {count} occurrences"
    target.write_text(text.replace(old_string, new_string, 1), encoding="utf-8")
    return "OK"


@tool()
def delete(path: str) -> str:
    """Delete a file or empty directory from the workspace.

    Args:
        path: Relative path inside workspace.
    """
    ws = _get_fs_root()
    target = _safe_resolve(ws, path)
    if target.is_file():
        target.unlink()
        return f"Deleted {path}"
    if target.is_dir():
        try:
            target.rmdir()
        except OSError as e:
            return f"Cannot delete directory: {e}"
        return f"Deleted {path}/"
    return f"Not found: {path}"


@tool()
def glob(pattern: str, path: str = "") -> str:
    """Find files matching a glob pattern within the workspace.

    Args:
        pattern: Glob pattern (e.g. '**/*.md').
        path: Optional subdirectory to scope the search.
    """
    ws = _get_fs_root()
    base = _safe_resolve(ws, path) if path else ws.resolve()
    try:
        is_dir = base.is_dir()
    except OSError:
        is_dir = False
    if not is_dir:
        return f"Not a directory: {path}"
    ws_resolved = ws.resolve()
    results = []
    for m in _iter_workspace_entries(base):
        try:
            rel_to_base = m.relative_to(base).as_posix()
            rel_to_ws = m.relative_to(ws_resolved)
        except ValueError:
            continue
        if _glob_match(rel_to_base, pattern):
            results.append(str(rel_to_ws))
    if not results:
        return "(no matches)"
    return "\n".join(sorted(results)[:200])


@tool()
def ripgrep(pattern: str, path: str = "", *, glob_filter: str = "") -> str:
    """Search file contents within the workspace using ripgrep.

    Args:
        pattern: Regex pattern to search for.
        path: Optional subdirectory to scope the search.
        glob_filter: Optional glob to filter files (e.g. '*.py').
    """
    ws = _get_fs_root()
    base = _safe_resolve(ws, path) if path else ws.resolve()
    cmd = ["rg", "--no-heading", "-n", "--max-count", "50", pattern, str(base)]
    if glob_filter:
        cmd.insert(1, f"--glob={glob_filter}")
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=30, cwd=str(ws),
        )
        output = result.stdout
        if len(output) > 64_000:
            output = output[:64_000] + "\n... (truncated)"
        return output or "(no matches)"
    except FileNotFoundError:
        return "ripgrep (rg) not found — install it for content search"
    except subprocess.TimeoutExpired:
        return "Search timed out"


@tool()
def shell(command: str, *, timeout: float = 120.0) -> str:
    """Execute a shell command scoped to the project directory.

    The command runs with cwd set to the project root (or workspace root for
    standalone workspaces).

    Uses a thread to avoid blocking the asyncio event loop.

    Args:
        command: Shell command to execute.
        timeout: Seconds before timeout (default 120).
    """
    import concurrent.futures

    cwd = _get_project_root()
    env = os.environ.copy()
    env.update(_build_request_env())

    def _run():
        return subprocess.run(
            command, shell=True, cwd=str(cwd),
            capture_output=True, text=True, timeout=timeout, env=env,
        )

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_run)
            result = future.result(timeout=timeout + 5)

        parts = []
        if result.stdout:
            parts.append(result.stdout)
        if result.stderr:
            parts.append(f"[stderr]\n{result.stderr}")
        parts.append(f"[exit {result.returncode}]")
        output = "\n".join(parts)
        if len(output) > 64_000:
            output = output[:64_000] + "\n... (truncated)"
        return output
    except (subprocess.TimeoutExpired, concurrent.futures.TimeoutError):
        return f"Command timed out after {timeout}s"
