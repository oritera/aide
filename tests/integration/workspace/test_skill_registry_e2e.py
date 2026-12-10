"""E2E test: registry install → skill discovery → prompt injection."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from intent_claw.registry.base import RegistrySkillInfo, SkillRegistry
from intent_claw.registry.manager import RegistryManager


# ── Stub registry producing a realistic SKILL.md ────────────────


class _RealisticStubRegistry(SkillRegistry):
    """Registry that produces a realistic skill with frontmatter."""

    name = "stub"

    SKILL_MD = (
        "---\n"
        "name: summarize\n"
        "description: Summarize URLs, podcasts, and local files\n"
        "always: false\n"
        "requires:\n"
        "  bins: [curl]\n"
        "---\n"
        "# Summarize\n\n"
        "Use `curl` to fetch content and summarize it.\n\n"
        "## Quick Start\n\n"
        "```bash\n"
        "curl -s <url> | summarize\n"
        "```\n"
    )

    EXTRA_FILE = "## Reference\n\nAdditional reference documentation.\n"

    async def search(self, query: str, limit: int = 10) -> list[RegistrySkillInfo]:
        if "summ" in query.lower():
            return [
                RegistrySkillInfo(
                    slug="summarize",
                    name="Summarize",
                    description="Summarize URLs, podcasts, and local files",
                    version="1.2.0",
                    score=0.95,
                    registry="stub",
                )
            ]
        return []

    async def get(self, slug: str) -> RegistrySkillInfo | None:
        if slug == "summarize":
            return RegistrySkillInfo(
                slug="summarize",
                name="Summarize",
                description="Summarize URLs, podcasts, and local files",
                version="1.2.0",
                registry="stub",
            )
        return None

    async def download(self, slug: str, dest: Path, *, version: str | None = None) -> bool:
        if slug != "summarize":
            return False
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "SKILL.md").write_text(self.SKILL_MD, "utf-8")
        ref_dir = dest / "references"
        ref_dir.mkdir()
        (ref_dir / "guide.md").write_text(self.EXTRA_FILE, "utf-8")
        return True


# ── Tests ───────────────────────────────────────────────────────


class TestRegistryToPromptE2E:
    """Full flow: install from registry → discover → inject into prompt."""

    @pytest.mark.asyncio
    async def test_install_discover_inject(self, tmp_path: Path):
        # ── Step 1: Install skill from registry ──
        mgr = RegistryManager()
        mgr.add(_RealisticStubRegistry())
        result = await mgr.install("summarize", tmp_path)
        assert "Installed" in result

        # Verify filesystem
        skill_dir = tmp_path / "skills" / "summarize"
        assert (skill_dir / "SKILL.md").exists()
        assert (skill_dir / "references" / "guide.md").exists()

        # Verify origin metadata
        origin = json.loads((skill_dir / ".skill-origin.json").read_text())
        assert origin["slug"] == "summarize"
        assert origin["version"] == "1.2.0"
        assert origin["registry"] == "stub"

        # ── Step 2: Discover via SkillsLoader ──
        from intent_claw.skills.loader import SkillsLoader

        loader = SkillsLoader(tmp_path)
        loader.discover()

        assert "summarize" in loader.skills
        skill = loader.skills["summarize"]
        assert skill.name == "summarize"
        assert skill.description == "Summarize URLs, podcasts, and local files"
        assert skill.always is False
        assert "references/guide.md" in skill.files

        # ── Step 3: Verify SkillResolver works ──
        from intent_core.runtime.skills import SkillResolver

        resolver = SkillResolver(tmp_path)
        items = resolver.list_skills(["summarize"])
        assert len(items) == 1
        assert items[0]["name"] == "summarize"
        assert items[0]["available"] is True  # curl is usually available

        content = resolver.get_skill_content("summarize")
        assert content is not None
        assert "Quick Start" in content

        sub = resolver.read_skill_file("summarize", "references/guide.md")
        assert sub is not None
        assert "Reference" in sub

        # ── Step 4: Verify prompt injection text ──
        from intent_claw.tools.skill_tools import build_skill_context

        prompt_text = build_skill_context(resolver, ["summarize"])
        assert "summarize" in prompt_text
        assert "Summarize URLs" in prompt_text
        assert "dir:" in prompt_text
        assert "references/guide.md" in prompt_text

    @pytest.mark.asyncio
    async def test_install_then_update(self, tmp_path: Path):
        """Install v1, then update to v2."""

        class _V2Registry(_RealisticStubRegistry):
            async def get(self, slug: str) -> RegistrySkillInfo | None:
                if slug == "summarize":
                    return RegistrySkillInfo(
                        slug="summarize", name="Summarize", version="2.0.0", registry="stub",
                    )
                return None

            async def download(self, slug: str, dest: Path, *, version: str | None = None) -> bool:
                if slug != "summarize":
                    return False
                dest.mkdir(parents=True, exist_ok=True)
                (dest / "SKILL.md").write_text(
                    self.SKILL_MD.replace("1.2.0", "2.0.0"),
                    "utf-8",
                )
                return True

        # Install v1
        mgr1 = RegistryManager()
        mgr1.add(_RealisticStubRegistry())
        await mgr1.install("summarize", tmp_path)

        origin = json.loads((tmp_path / "skills" / "summarize" / ".skill-origin.json").read_text())
        assert origin["version"] == "1.2.0"

        # Update to v2
        mgr2 = RegistryManager()
        mgr2.add(_V2Registry())
        result = await mgr2.update("summarize", tmp_path)
        assert "Updated" in result
        assert "2.0.0" in result

        origin = json.loads((tmp_path / "skills" / "summarize" / ".skill-origin.json").read_text())
        assert origin["version"] == "2.0.0"

        # Skill still discoverable after update
        from intent_claw.skills.loader import SkillsLoader

        loader = SkillsLoader(tmp_path)
        loader.discover()
        assert "summarize" in loader.skills

    @pytest.mark.asyncio
    async def test_search_produces_valid_info(self, tmp_path: Path):
        mgr = RegistryManager()
        mgr.add(_RealisticStubRegistry())
        results = await mgr.search("summarize")
        assert len(results) == 1
        r = results[0]
        assert r.slug == "summarize"
        assert r.name == "Summarize"
        assert r.version == "1.2.0"
        assert r.score == 0.95

    @pytest.mark.asyncio
    async def test_origin_tracks_registry_source(self, tmp_path: Path):
        """Installed skills always have .skill-origin.json for update tracking."""
        mgr = RegistryManager()
        mgr.add(_RealisticStubRegistry())
        await mgr.install("summarize", tmp_path)

        origin_path = tmp_path / "skills" / "summarize" / ".skill-origin.json"
        assert origin_path.exists()
        origin = json.loads(origin_path.read_text())
        assert set(origin.keys()) == {"registry", "slug", "version"}
