"""Unified prompt template loader with jinja2 rendering and YAML frontmatter.

Single source of truth for loading and rendering prompt templates. Replaces
the scattered ``load_prompt_asset`` (plain file load), ``render_prompt_asset``
(jinja2 in intent_core), and ``render_prompt`` (jinja2 in intent_claw).

Usage::

    loader = PromptLoader([Path("resources/prompts"), Path("builtin/prompts")])
    text = loader.render("eval_review", action_node=node, routes=routes)
    meta = loader.meta("eval_review")  # YAML frontmatter dict
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from jinja2 import BaseLoader, Environment, FileSystemLoader, TemplateNotFound


class PromptLoader:
    """Jinja2 template loader with optional YAML frontmatter.

    Templates are ``.md`` files in one or more search directories. When
    directories share a file name, the first directory in *search_dirs* wins
    (workspace override > managed resources > builtin).

    Each template may start with a YAML frontmatter block delimited by
    ``---``. The frontmatter is stripped before rendering; retrieve it via
    :meth:`meta`.
    """

    __slots__ = ("_env",)

    def __init__(self, search_dirs: Sequence[Path]) -> None:
        dirs = [str(d) for d in search_dirs if d.is_dir()]
        loader: BaseLoader = FileSystemLoader(dirs) if dirs else FileSystemLoader([])
        self._env = Environment(
            loader=loader,
            autoescape=False,
            keep_trailing_newline=False,
            trim_blocks=True,
            lstrip_blocks=True,
        )

    # ── Public API ────────────────────────────────────────────────────

    def render(self, name: str, /, **vars: object) -> str:
        """Render a named template with *vars*. Frontmatter is stripped."""
        source = self._raw_source(name)
        if source is None:
            return ""
        _, body = self.parse_frontmatter(source)
        return self._env.from_string(body).render(**vars).strip()

    def meta(self, name: str) -> dict[str, object]:
        """Return the YAML frontmatter dict of a named template (empty if absent)."""
        source = self._raw_source(name)
        if source is None:
            return {}
        m, _ = self.parse_frontmatter(source)
        return m

    def has(self, name: str) -> bool:
        """Check whether a template exists in any search directory."""
        tpl_name = name if name.endswith(".md") else f"{name}.md"
        try:
            self._env.loader.get_source(self._env, tpl_name)
            return True
        except TemplateNotFound:
            return False

    # ── Internals ─────────────────────────────────────────────────────

    def _raw_source(self, name: str) -> str | None:
        tpl_name = name if name.endswith(".md") else f"{name}.md"
        try:
            source, _, _ = self._env.loader.get_source(self._env, tpl_name)
            return source
        except TemplateNotFound:
            return None

    @staticmethod
    def parse_frontmatter(text: str) -> tuple[dict[str, object], str]:
        """Split YAML frontmatter from the template body.

        Returns ``(metadata_dict, body_text)``. If there is no frontmatter,
        returns ``({}, text)``.
        """
        if not text.startswith("---"):
            return {}, text
        # Find closing --- on its own line
        end = text.find("\n---", 3)
        if end < 0:
            return {}, text
        import yaml  # lazy — avoid import cost when no frontmatter

        raw_yaml = text[3:end].strip()
        meta = yaml.safe_load(raw_yaml) if raw_yaml else {}
        if not isinstance(meta, dict):
            meta = {}
        body = text[end + 4:]  # skip "\n---\n" or "\n---"
        return meta, body.lstrip("\r\n")


__all__ = ["PromptLoader"]
