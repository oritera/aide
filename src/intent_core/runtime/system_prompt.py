"""Runtime context helpers for system prompts.

Template rendering and prompt loading now live in
:class:`intent_core.prompt_loader.PromptLoader`. This module only exposes
stable runtime facts (OS/Python/CWD) that are appended to system prompts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable


def runtime_context_text(
    *,
    cwd: Path | None = None,
    extra_lines: Iterable[str] | None = None,
) -> str:
    """Render shared stable runtime facts for system prompts."""
    import platform

    lines = [
        f"OS: {platform.system()} {platform.release()}",
        f"Python: {platform.python_version()}",
        f"CWD: {cwd or Path.cwd()}",
    ]
    if extra_lines is not None:
        lines.extend(str(line) for line in extra_lines if str(line).strip())
    return "\n".join(lines)


__all__ = ["runtime_context_text"]
