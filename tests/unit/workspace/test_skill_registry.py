"""Tests for skill registry system."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from intent_claw.registry.base import RegistrySkillInfo, SkillRegistry
from intent_claw.registry.manager import RegistryManager


# ── Stub Registry ────────────────────────────────────────────────


class _StubRegistry(SkillRegistry):
    """In-memory registry for testing."""

    name = "stub"

    def __init__(self, skills: dict[str, RegistrySkillInfo] | None = None) -> None:
        self._skills = skills or {}

    async def search(self, query: str, limit: int = 10) -> list[RegistrySkillInfo]:
        return [s for s in self._skills.values() if query.lower() in s.slug.lower()][:limit]

    async def get(self, slug: str) -> RegistrySkillInfo | None:
        return self._skills.get(slug)

    async def download(self, slug: str, dest: Path, *, version: str | None = None) -> bool:
        if slug not in self._skills:
            return False
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "SKILL.md").write_text(
            f"---\nname: {slug}\ndescription: Stub skill\n---\n# {slug}\nStub skill content",
            "utf-8",
        )
        return True


# ── RegistryManager Tests ────────────────────────────────────────


class TestRegistryManager:
    @pytest.mark.asyncio
    async def test_search_merges_results(self):
        reg1 = _StubRegistry({
            "summarize": RegistrySkillInfo(slug="summarize", name="Summarize", score=0.9),
        })
        reg2 = _StubRegistry({
            "summarize-v2": RegistrySkillInfo(slug="summarize-v2", name="Summarize V2", score=0.8),
        })
        mgr = RegistryManager()
        mgr.add(reg1)
        mgr.add(reg2)
        results = await mgr.search("summarize")
        assert len(results) == 2
        assert results[0].slug == "summarize"  # higher score first
        assert results[1].slug == "summarize-v2"

    @pytest.mark.asyncio
    async def test_search_empty(self):
        mgr = RegistryManager()
        mgr.add(_StubRegistry({}))
        results = await mgr.search("nonexistent")
        assert results == []

    @pytest.mark.asyncio
    async def test_install_first_match(self, tmp_path):
        reg1 = _StubRegistry({})  # doesn't have it
        reg2 = _StubRegistry({
            "tool-x": RegistrySkillInfo(slug="tool-x", name="Tool X", version="1.0"),
        })
        mgr = RegistryManager()
        mgr.add(reg1)
        mgr.add(reg2)
        result = await mgr.install("tool-x", tmp_path)
        assert "Installed" in result
        assert "stub" in result

    @pytest.mark.asyncio
    async def test_install_writes_origin(self, tmp_path):
        reg = _StubRegistry({
            "my-skill": RegistrySkillInfo(slug="my-skill", name="My Skill", version="2.0"),
        })
        mgr = RegistryManager()
        mgr.add(reg)
        await mgr.install("my-skill", tmp_path)
        origin = json.loads((tmp_path / "skills" / "my-skill" / ".skill-origin.json").read_text())
        assert origin["slug"] == "my-skill"
        assert origin["version"] == "2.0"
        assert origin["registry"] == "stub"

    @pytest.mark.asyncio
    async def test_install_not_found(self, tmp_path):
        mgr = RegistryManager()
        mgr.add(_StubRegistry({}))
        result = await mgr.install("nonexistent", tmp_path)
        assert "not found" in result

    @pytest.mark.asyncio
    async def test_update_newer_version(self, tmp_path):
        # Install v1.0
        reg_v1 = _StubRegistry({
            "tool-x": RegistrySkillInfo(slug="tool-x", name="Tool X", version="1.0"),
        })
        mgr = RegistryManager()
        mgr.add(reg_v1)
        await mgr.install("tool-x", tmp_path)

        # Update with v2.0 available
        reg_v2 = _StubRegistry({
            "tool-x": RegistrySkillInfo(slug="tool-x", name="Tool X", version="2.0"),
        })
        mgr2 = RegistryManager()
        mgr2.add(reg_v2)
        result = await mgr2.update("tool-x", tmp_path)
        assert "Updated" in result
        assert "2.0" in result

        # Verify origin updated
        origin = json.loads((tmp_path / "skills" / "tool-x" / ".skill-origin.json").read_text())
        assert origin["version"] == "2.0"

    @pytest.mark.asyncio
    async def test_update_already_up_to_date(self, tmp_path):
        reg = _StubRegistry({
            "tool-x": RegistrySkillInfo(slug="tool-x", name="Tool X", version="1.0"),
        })
        mgr = RegistryManager()
        mgr.add(reg)
        await mgr.install("tool-x", tmp_path)

        result = await mgr.update("tool-x", tmp_path)
        assert "up-to-date" in result

    @pytest.mark.asyncio
    async def test_update_no_origin(self, tmp_path):
        # Create skill without origin metadata
        skill_dir = tmp_path / "skills" / "manual-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("# Manual", "utf-8")

        mgr = RegistryManager()
        mgr.add(_StubRegistry({}))
        result = await mgr.update("manual-skill", tmp_path)
        assert "no origin" in result.lower()

    @pytest.mark.asyncio
    async def test_update_all(self, tmp_path):
        reg = _StubRegistry({
            "a": RegistrySkillInfo(slug="a", name="A", version="1.0"),
            "b": RegistrySkillInfo(slug="b", name="B", version="1.0"),
        })
        mgr = RegistryManager()
        mgr.add(reg)
        await mgr.install("a", tmp_path)
        await mgr.install("b", tmp_path)

        results = await mgr.update_all(tmp_path)
        assert len(results) == 2
        assert all("up-to-date" in r for r in results)


# ── HttpRegistry Tests ───────────────────────────────────────────


class TestHttpRegistry:
    @pytest.mark.asyncio
    async def test_search(self):
        """ClawHub search returns {results: [ClawHubSearchItem]}."""
        from intent_claw.registry.http_registry import HttpRegistry

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "results": [
                {
                    "score": 0.95,
                    "slug": "test-skill",
                    "displayName": "Test Skill",
                    "summary": "A test skill",
                    "version": "1.0.0",
                },
            ],
        }
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        reg = HttpRegistry("https://hub.example.com", token="test-token")
        with patch("intent_claw.registry.http_registry.httpx.AsyncClient", return_value=mock_client):
            results = await reg.search("test")

        assert len(results) == 1
        assert results[0].slug == "test-skill"
        assert results[0].name == "Test Skill"
        assert results[0].description == "A test skill"
        assert results[0].score == 0.95
        assert results[0].registry == "http"
        # Verify auth header
        call_kwargs = mock_client.get.call_args
        assert call_kwargs.kwargs["headers"]["Authorization"] == "Bearer test-token"

    @pytest.mark.asyncio
    async def test_search_empty_results(self):
        """Empty results list is valid."""
        from intent_claw.registry.http_registry import HttpRegistry

        mock_response = MagicMock()
        mock_response.json.return_value = {"results": []}
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        reg = HttpRegistry("https://hub.example.com")
        with patch("intent_claw.registry.http_registry.httpx.AsyncClient", return_value=mock_client):
            results = await reg.search("nothing")

        assert results == []

    @pytest.mark.asyncio
    async def test_get(self):
        """ClawHub get returns {skill: ClawHubSkillDetail, latestVersion: ClawHubVersionInfo}."""
        from intent_claw.registry.http_registry import HttpRegistry

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "skill": {
                "slug": "github-cli",
                "displayName": "Github Cli",
                "summary": "Comprehensive GitHub CLI reference",
                "tags": {"latest": "1.0.0"},
            },
            "latestVersion": {"version": "1.0.0"},
        }
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        reg = HttpRegistry("https://hub.example.com")
        with patch("intent_claw.registry.http_registry.httpx.AsyncClient", return_value=mock_client):
            info = await reg.get("github-cli")

        assert info is not None
        assert info.slug == "github-cli"
        assert info.name == "Github Cli"
        assert info.description == "Comprehensive GitHub CLI reference"
        assert info.version == "1.0.0"
        assert info.registry == "http"

    @pytest.mark.asyncio
    async def test_get_version_from_tags(self):
        """When latestVersion is absent, fall back to tags.latest."""
        from intent_claw.registry.http_registry import HttpRegistry

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "skill": {
                "slug": "my-skill",
                "displayName": "My Skill",
                "summary": "Does things",
                "tags": {"latest": "2.1.0"},
            },
        }
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        reg = HttpRegistry("https://hub.example.com")
        with patch("intent_claw.registry.http_registry.httpx.AsyncClient", return_value=mock_client):
            info = await reg.get("my-skill")

        assert info is not None
        assert info.version == "2.1.0"

    @pytest.mark.asyncio
    async def test_get_not_found(self):
        """404 returns None."""
        from intent_claw.registry.http_registry import HttpRegistry

        mock_response = MagicMock()
        mock_response.status_code = 404

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        reg = HttpRegistry("https://hub.example.com")
        with patch("intent_claw.registry.http_registry.httpx.AsyncClient", return_value=mock_client):
            info = await reg.get("nonexistent")

        assert info is None

    @pytest.mark.asyncio
    async def test_download_extracts_zip(self, tmp_path):
        from intent_claw.registry.http_registry import HttpRegistry

        # Create a zip in memory
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("SKILL.md", "# Test\nHello")
        zip_bytes = buf.getvalue()

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.content = zip_bytes

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        reg = HttpRegistry("https://hub.example.com")
        dest = tmp_path / "extracted"
        dest.mkdir()
        with patch("intent_claw.registry.http_registry.httpx.AsyncClient", return_value=mock_client):
            ok = await reg.download("test-skill", dest)

        assert ok
        assert (dest / "SKILL.md").exists()
        assert "Hello" in (dest / "SKILL.md").read_text()


# ── GitRegistry Tests ────────────────────────────────────────────


class TestGitRegistry:
    @pytest.mark.asyncio
    async def test_search_local_skills(self, tmp_path):
        from intent_claw.registry.git_registry import GitRegistry

        # Set up mock local clone
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        (skills_dir / "summarize").mkdir()
        (skills_dir / "summarize" / "SKILL.md").write_text(
            "---\ndescription: Summarize text\n---\nContent", "utf-8",
        )
        (skills_dir / "translate").mkdir()
        (skills_dir / "translate" / "SKILL.md").write_text(
            "---\ndescription: Translate text\n---\nContent", "utf-8",
        )

        reg = GitRegistry("https://github.com/example/skills.git", tmp_path)
        results = await reg.search("summ")
        assert len(results) == 1
        assert results[0].slug == "summarize"

    @pytest.mark.asyncio
    async def test_download_copies_dir(self, tmp_path):
        from intent_claw.registry.git_registry import GitRegistry

        # Set up mock local clone
        skills_dir = tmp_path / "clone" / "skills"
        skills_dir.mkdir(parents=True)
        skill = skills_dir / "my-skill"
        skill.mkdir()
        (skill / "SKILL.md").write_text("# My Skill", "utf-8")
        (skill / "main.py").write_text("print('hello')", "utf-8")

        reg = GitRegistry("https://github.com/example/skills.git", tmp_path / "clone")
        dest = tmp_path / "workspace" / "skills" / "my-skill"
        ok = await reg.download("my-skill", dest)

        assert ok
        assert (dest / "SKILL.md").exists()
        assert (dest / "main.py").exists()

    @pytest.mark.asyncio
    async def test_get_nonexistent(self, tmp_path):
        from intent_claw.registry.git_registry import GitRegistry

        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()

        reg = GitRegistry("https://github.com/example/skills.git", tmp_path)
        result = await reg.get("nonexistent")
        assert result is None


# ── Registry Route Tests ─────────────────────────────────────────


class TestRegistryRoutes:
    def _make_app(self, registry=None) -> FastAPI:
        from intent_claw.gateway.routes.registry import registry_router

        app = FastAPI()
        mgr = MagicMock()
        mgr.skill_registry = registry
        from intent_claw.gateway.deps import AppDependencies
        app.state.deps = AppDependencies(
            workspace_manager=mgr,
            event_bus=MagicMock(),
            cron_scheduler=MagicMock(),
            channel_manager=MagicMock(),
        )
        app.include_router(registry_router)
        return app

    def test_search_no_registry(self):
        app = self._make_app(registry=None)
        client = TestClient(app)
        resp = client.get("/registry/search", params={"q": "test"})
        assert resp.status_code == 501

    def test_search_returns_results(self):
        reg = RegistryManager()
        reg.add(_StubRegistry({
            "test-skill": RegistrySkillInfo(slug="test-skill", name="Test", score=1.0),
        }))
        app = self._make_app(registry=reg)
        client = TestClient(app)
        resp = client.get("/registry/search", params={"q": "test"})
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["skills"]) == 1
        assert data["skills"][0]["slug"] == "test-skill"

    def test_install_no_registry(self):
        app = self._make_app(registry=None)
        client = TestClient(app)
        resp = client.post("/registry/install/test-skill", params={"workspace": "ws1"})
        assert resp.status_code == 501

    def test_get_skill_not_found(self):
        reg = RegistryManager()
        reg.add(_StubRegistry({}))
        app = self._make_app(registry=reg)
        client = TestClient(app)
        resp = client.get("/registry/skills/nonexistent")
        assert resp.status_code == 404
