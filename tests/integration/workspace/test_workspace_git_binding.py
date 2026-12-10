"""Tests for unified git-backed workspace architecture.

Covers:
- Data model (project_root, template fields — path field removed)
- WorkspaceManager path resolution (resolve_config_root, resolve_data_root)
- WorkspaceManager create_workspace (always git-backed, requires project_root)
- Agent context config_root awareness
- Shell tool cwd uses project_root
- API E2E: create/get/update workspace
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from intent_claw.store import init_global_db, reset_engines, set_global_root


# ══════════════════════════════════════════════════════════════════════
# Fixtures
# ══════════════════════════════════════════════════════════════════════


@pytest.fixture(autouse=True)
def _setup_db(tmp_path):
    """Initialize a fresh global DB for each test, clean up after."""
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()
    yield
    reset_engines()


@pytest.fixture
def project_dir(tmp_path):
    """Simulate a git project directory with an initial commit."""
    project = tmp_path / "my-project"
    project.mkdir()
    subprocess.run(
        ["git", "init"], cwd=str(project),
        capture_output=True, check=True,
    )
    (project / "src").mkdir()
    (project / "README.md").write_text("# My Project\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "."], cwd=str(project),
        capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "initial"], cwd=str(project),
        capture_output=True, check=True,
    )
    return project


def _make_manager(tmp_path):
    """Create a WorkspaceManager with test-friendly paths."""
    from intent_core.config.manager import AideConfig
    from intent_core.runtime.event import EventBus
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.workspace.manager import WorkspaceManager

    config = AideConfig(claw={"workspace": str(tmp_path)})
    executor = MagicMock()
    executor.run = AsyncMock()
    executor.disconnect = AsyncMock()
    event_bus = EventBus()
    cron = CronScheduler()

    return WorkspaceManager(
        config=config, executor=executor,
        event_bus=event_bus, cron_scheduler=cron,
    )


def _register_template(mgr, name: str) -> None:
    """Register a dummy template so create_workspace doesn't fail validation."""
    from intent_claw.models.workspace import WorkspaceTemplateBody
    mgr.put_global_template(name, WorkspaceTemplateBody(description=f"Test template: {name}"), force=True)


def _init_git(path):
    """Initialize a git repo with an initial commit at *path*."""
    subprocess.run(["git", "init"], cwd=str(path), capture_output=True, check=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "initial"],
                   cwd=str(path), capture_output=True, check=True)


# ══════════════════════════════════════════════════════════════════════
# 1. Data Model Unit Tests
# ══════════════════════════════════════════════════════════════════════


class TestRecordToInfo:
    """_record_to_info correctly maps new fields."""

    def test_maps_project_root_and_template(self, tmp_path):
        from intent_claw.workspace.manager import WorkspaceManager
        from intent_claw.workspace.store import WorkspaceRecord

        mgr = _make_manager(tmp_path)
        rec = WorkspaceRecord(
            name="test",
            project_root="/path/to/repo",
            template="code-review",
        )
        info = mgr._record_to_info(rec)
        assert info.project_root == "/path/to/repo"
        assert info.template == "code-review"

# ══════════════════════════════════════════════════════════════════════
# 2. WorkspaceManager Path Resolution Tests
# ══════════════════════════════════════════════════════════════════════


class TestPathResolution:
    """Test resolve_config_root / resolve_data_root / resolve_project_root."""

    def test_resolve_config_root(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        mgr.create_workspace("attached", project_root=str(project_dir))

        config_root = mgr.resolve_config_root("attached")
        assert config_root == project_dir / ".aide"
        assert config_root.exists()

    def test_resolve_project_root(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        mgr.create_workspace("attached", project_root=str(project_dir))

        root = mgr.resolve_project_root("attached")
        assert root == project_dir.resolve()

    def test_resolve_config_root_not_found(self, tmp_path):
        mgr = _make_manager(tmp_path)
        with pytest.raises(ValueError, match="not found"):
            mgr.resolve_config_root("nonexistent")

    def test_create_requires_project_root(self, tmp_path):
        mgr = _make_manager(tmp_path)
        with pytest.raises(ValueError, match="project_root is required"):
            mgr.create_workspace("no-root")


# ══════════════════════════════════════════════════════════════════════
# 3. Workspace Creation Tests
# ══════════════════════════════════════════════════════════════════════


class TestCreateWorkspace:
    """Test create_workspace always creates .aide/ (git-backed)."""

    def test_creates_workspace_dir(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        info = mgr.create_workspace("my-project", project_root=str(project_dir))

        ws_dir = project_dir / ".aide"
        assert ws_dir.exists()
        assert ws_dir.is_dir()
        assert info.project_root == str(project_dir)

    def test_creates_config_subdirs(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        mgr.create_workspace("my-project", project_root=str(project_dir))

        ws_dir = project_dir / ".aide"
        for subdir in ("skills", "patterns", "connectors", "tools", "prompts"):
            assert (ws_dir / subdir).exists(), f"Missing config subdir: {subdir}"

    def test_creates_agents_md(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        mgr.create_workspace("my-project", project_root=str(project_dir))

        agents_md = project_dir / ".aide" / "AGENTS.md"
        assert agents_md.exists()
        content = agents_md.read_text(encoding="utf-8")
        assert "my-project" in content
        assert "AI assistant" in content

    def test_create_requires_existing_project_root_dir(self, tmp_path):
        mgr = _make_manager(tmp_path)
        missing = tmp_path / "missing-project"

        with pytest.raises(ValueError, match="project_root does not exist"):
            mgr.create_workspace("missing-ws", project_root=str(missing))

    def test_does_not_touch_project_files(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        mgr.create_workspace("my-project", project_root=str(project_dir))

        assert (project_dir / "README.md").read_text(encoding="utf-8") == "# My Project\n"
        assert (project_dir / "src").exists()
        assert (project_dir / ".git").exists()

    def test_duplicate_name_same_root_idempotent(self, tmp_path, project_dir):
        """Creating workspace twice with same name+root is idempotent."""
        mgr = _make_manager(tmp_path)
        info1 = mgr.create_workspace("dup", project_root=str(project_dir))
        info2 = mgr.create_workspace("dup", project_root=str(project_dir))
        assert info1.name == info2.name
        assert info1.project_root == info2.project_root

    def test_duplicate_name_different_root_raises(self, tmp_path, project_dir):
        """Creating workspace with same name but different root raises ValueError."""
        mgr = _make_manager(tmp_path)
        mgr.create_workspace("dup", project_root=str(project_dir))

        other_project = tmp_path / "other-project"
        other_project.mkdir()
        subprocess.run(["git", "init"], cwd=str(other_project), capture_output=True, check=True)
        with pytest.raises(ValueError, match="already exists with different project_root"):
            mgr.create_workspace("dup", project_root=str(other_project))

    def test_template_field_stored(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        _register_template(mgr, "code-review")
        info = mgr.create_workspace(
            "tpl-ws",
            project_root=str(project_dir),
            template="code-review",
        )
        assert info.template == "code-review"

        loaded = mgr.get_workspace("tpl-ws")
        assert loaded is not None
        assert loaded.template == "code-review"
        assert loaded.project_root == str(project_dir)

    def test_template_creates_agents_md_with_template_info(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        _register_template(mgr, "code-review")
        mgr.create_workspace(
            "tpl-ws",
            project_root=str(project_dir),
            template="code-review",
        )

        agents_md = project_dir / ".aide" / "AGENTS.md"
        assert agents_md.exists()
        content = agents_md.read_text(encoding="utf-8")
        assert "code-review" in content

    def test_agents_md_not_overwritten(self, tmp_path, project_dir):
        """Pre-existing AGENTS.md should not be overwritten."""
        ws_dir = project_dir / ".aide"
        ws_dir.mkdir()
        (ws_dir / "AGENTS.md").write_text("Custom identity\n", encoding="utf-8")

        # Now create_workspace won't create the .aide/ dir
        # but the AGENTS.md check should still protect it.
        mgr = _make_manager(tmp_path)
        # Need a different project dir since .aide already exists
        project2 = tmp_path / "project2"
        project2.mkdir()
        subprocess.run(["git", "init"], cwd=str(project2), capture_output=True, check=True)
        subprocess.run(["git", "commit", "--allow-empty", "-m", "initial"],
                       cwd=str(project2), capture_output=True, check=True)
        (project2 / ".aide").mkdir()
        (project2 / ".aide" / "AGENTS.md").write_text("Custom identity\n", encoding="utf-8")

        mgr.create_workspace("preexist", project_root=str(project2))

        content = (project2 / ".aide" / "AGENTS.md").read_text(encoding="utf-8")
        assert content == "Custom identity\n"

    def test_update_workspace_github_identity_uses_bundled_loader(self, tmp_path, project_dir, monkeypatch):
        mgr = _make_manager(tmp_path)
        load_calls: list[str] = []

        monkeypatch.setattr("intent_claw.workspace.github.detect", lambda project_root: True)

        def _fake_load_yaml():
            load_calls.append("called")
            return {
                "agents_md": "GitHub identity\n",
                "description": "GitHub workspace",
                "connector": "# connector",
            }

        monkeypatch.setattr("intent_claw.workspace.github.load_yaml", _fake_load_yaml)

        mgr.create_workspace("gh-ws", project_root=str(project_dir))
        _register_template(mgr, "code-review")
        updated = mgr.update_workspace("gh-ws", template="code-review")

        assert updated is not None
        assert updated.template == "code-review"
        assert len(load_calls) >= 2
        assert (project_dir / ".aide" / "AGENTS.md").exists()

# ══════════════════════════════════════════════════════════════════════
# 4. WorkspaceManager CRUD Tests with New Fields
# ══════════════════════════════════════════════════════════════════════


class TestWorkspaceCRUD:
    """CRUD operations handle project_root and template correctly."""

    def test_list_includes_new_fields(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        _register_template(mgr, "tpl1")
        mgr.create_workspace(
            "ws1",
            project_root=str(project_dir),
            template="tpl1",
        )

        workspaces = mgr.list_workspaces()
        by_name = {w.name: w for w in workspaces}

        assert by_name["ws1"].project_root == str(project_dir)
        assert by_name["ws1"].template == "tpl1"

    def test_update_project_root(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        mgr.create_workspace("ws", project_root=str(project_dir))

        new_project = tmp_path / "new-project"
        new_project.mkdir()
        updated = mgr.update_workspace("ws", project_root=str(new_project))
        assert updated is not None
        assert updated.project_root == str(new_project)

    def test_update_project_root_rejects_empty(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        mgr.create_workspace("ws", project_root=str(project_dir))

        with pytest.raises(ValueError, match="must have a non-empty project_root"):
            mgr.update_workspace("ws", project_root="")

    def test_update_template(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        mgr.create_workspace("ws", project_root=str(project_dir))

        _register_template(mgr, "new-template")
        updated = mgr.update_workspace("ws", template="new-template")
        assert updated is not None
        assert updated.template == "new-template"

    def test_update_none_does_not_clear(self, tmp_path, project_dir):
        mgr = _make_manager(tmp_path)
        _register_template(mgr, "tpl")
        mgr.create_workspace("ws", project_root=str(project_dir), template="tpl")

        updated = mgr.update_workspace("ws", description="new desc")
        assert updated is not None
        assert updated.project_root == str(project_dir)
        assert updated.template == "tpl"


# ══════════════════════════════════════════════════════════════════════
# 5. Agent Context Tests
# ══════════════════════════════════════════════════════════════════════


class TestPromptContext:
    """PromptCompileContext config_root and project_root awareness."""

    def test_prompt_context_has_config_root(self):
        from intent_core.prompting import PromptCompileContext

        ctx = PromptCompileContext(
            workspace=Path("/ws/.aide"),
            config_root=Path("/ws/.aide"),
            project_root=Path("/ws"),
        )
        assert ctx.config_root == Path("/ws/.aide")
        assert ctx.project_root == Path("/ws")

    def test_identity_section_with_project_root(self):
        from intent_core.prompting import PromptCompileContext
        from intent_claw.agent.context import EnvironmentSection

        ctx = PromptCompileContext(
            workspace=Path("/project/.aide"),
            config_root=Path("/project/.aide"),
            project_root=Path("/project"),
        )
        section = EnvironmentSection()
        text = section.build(ctx)
        assert "Project Root:" in text
        assert "/project" in text or "\\project" in text
        assert ".aide" in text


class TestContextBuilder:
    """ContextBuilder passes config_root to PromptCompileContext."""

    def test_config_root_parameter(self):
        from intent_claw.agent.context import ContextBuilder

        memory = MagicMock()
        memory_loader = MagicMock()
        config = MagicMock()

        builder = ContextBuilder(
            workspace=Path("/project/.aide"),
            config_root=Path("/project/.aide"),
            memory=memory,
            memory_loader=memory_loader,
            config=config,
            project_root=Path("/project"),
        )
        assert builder.config_root == Path("/project/.aide")
        assert builder.project_root == Path("/project")


# ══════════════════════════════════════════════════════════════════════
# 6. Tool Context Tests (project_root awareness)
# ══════════════════════════════════════════════════════════════════════


class TestToolProjectRoot:
    """_get_project_root, _get_fs_root, and shell tool cwd."""

    def test_get_fs_root_returns_explicit(self, tmp_path):
        from intent_claw.tools import _get_fs_root
        from intent_claw.tools.context import WorkspaceContext

        project = tmp_path / "project"
        project.mkdir()
        ws = project / ".aide"
        ws.mkdir()

        ctx = WorkspaceContext(workspace=ws, project_root=project)
        token = ctx.apply()
        try:
            assert _get_fs_root() == project
        finally:
            WorkspaceContext.restore(token)

    def test_get_fs_root_falls_back_to_workspace(self, tmp_path):
        from intent_claw.tools import _get_fs_root
        from intent_claw.tools.context import WorkspaceContext

        ws = tmp_path / "standalone-ws"
        ws.mkdir()

        ctx = WorkspaceContext(workspace=ws, project_root=None)
        token = ctx.apply()
        try:
            assert _get_fs_root() == ws
        finally:
            WorkspaceContext.restore(token)


class TestToolManagerActivation:
    """WorkspaceToolManager.activate() sets _current_project_root."""

    def test_activate_sets_project_root_for_attached(self, tmp_path):
        from intent_claw.tools import _current_project_root

        project = tmp_path / "project"
        project.mkdir()
        ws = project / ".aide"
        ws.mkdir()

        from intent_core.config.manager import AideConfig
        from intent_claw.tool_manager import WorkspaceToolManager

        config = AideConfig(claw={"workspace": str(ws)})
        tm = WorkspaceToolManager(ws, config, config_root=ws)

        with tm.activate():
            root = _current_project_root.get()
            assert root == project

    def test_activate_no_project_root_for_standalone(self, tmp_path):
        from intent_claw.tools import _current_project_root

        ws = tmp_path / "standalone-ws"
        ws.mkdir()

        from intent_core.config.manager import AideConfig
        from intent_claw.tool_manager import WorkspaceToolManager

        config = AideConfig(claw={"workspace": str(ws)})
        tm = WorkspaceToolManager(ws, config)

        with tm.activate():
            root = _current_project_root.get()
            assert root is None

    def test_activate_sets_python_exec_cwd_for_attached(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        (project / "README.md").write_text("# Attached Repo\n", encoding="utf-8")
        (project / "sample_module.py").write_text("VALUE = 'attached'\n", encoding="utf-8")
        ws = project / ".aide"
        ws.mkdir()

        from intent_core.config.manager import AideConfig
        from intent_claw.tool_manager import WorkspaceToolManager

        config = AideConfig(claw={"workspace": str(ws)})
        tm = WorkspaceToolManager(ws, config, config_root=ws)

        with tm.activate():
            output = tm.instance.exec_sync(
                code=(
                    "from pathlib import Path\n"
                    "import os\n"
                    "import sample_module\n"
                    "import json\n"
                    "print(json.dumps({\n"
                    "    'cwd': str(Path.cwd()),\n"
                    "    'os_cwd': os.getcwd(),\n"
                    "    'readme_exists': Path('README.md').exists(),\n"
                    "    'module_value': sample_module.VALUE,\n"
                    "}))\n"
                )
            )

        assert output.traceback is None
        assert json.loads(output.stdout.strip()) == {
            "cwd": str(project),
            "os_cwd": str(project),
            "readme_exists": True,
            "module_value": "attached",
        }


# ══════════════════════════════════════════════════════════════════════
# 7. API E2E Tests
# ══════════════════════════════════════════════════════════════════════


def _make_app(tmp_path: Path):
    """Create a FastAPI test app with workspace manager."""
    from intent_core.config.manager import AideConfig
    from intent_core.runtime.event import EventBus
    from intent_claw.ingress.channel_manager import ChannelManager
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.gateway.app import create_app
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.ingress.store import ChannelStore
    from intent_claw.workspace.manager import WorkspaceManager

    config = AideConfig(claw={"workspace": str(tmp_path)})
    executor = MagicMock()
    executor.run = AsyncMock()
    executor.disconnect = AsyncMock()
    eb = EventBus()
    cron = CronScheduler()

    workspace_manager = WorkspaceManager(
        config=config, executor=executor, event_bus=eb, cron_scheduler=cron,
    )

    gateway = ExecutionGateway(workspace_manager)
    cron.bind(gateway)
    workspace_manager.set_gateway(gateway)
    channel_store = ChannelStore()
    channel_manager = ChannelManager(eb, gateway)

    app = create_app(
        workspace_manager=workspace_manager, event_bus=eb,
        cron_scheduler=cron, channel_manager=channel_manager,
        gateway=gateway, channel_store=channel_store,
    )
    return app, cron, executor, workspace_manager


class TestWorkspaceAPI:
    """API E2E: workspace CRUD with project_root and template."""

    @pytest.fixture
    async def client(self, tmp_path):
        from httpx import ASGITransport, AsyncClient

        app, cron, executor, workspace_manager = _make_app(tmp_path)
        await cron.start()
        self._workspace_manager = workspace_manager
        self._tmp_path = tmp_path
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", timeout=60) as c:
            yield c
        await cron.stop()

    async def test_create_workspace_with_project_root(self, client, tmp_path):
        project = tmp_path / "api-project"
        project.mkdir()
        _init_git(project)
        _register_template(self._workspace_manager, "code-review")

        r = await client.post("/workspaces", json={
            "name": "api-ws",
            "project_root": str(project),
            "template": "code-review",
        })
        assert r.status_code == 201
        data = r.json()
        assert data["project_root"] == str(project)
        assert data["template"] == "code-review"
        assert data["name"] == "api-ws"

        # .aide/ should exist
        assert (project / ".aide").exists()
        assert (project / ".aide" / "AGENTS.md").exists()

    async def test_create_without_project_root_fails(self, client):
        r = await client.post("/workspaces", json={
            "name": "standalone-ws",
        })
        assert r.status_code == 409  # ValueError mapped to 409

    async def test_get_workspace_returns_fields(self, client, tmp_path):
        project = tmp_path / "get-project"
        project.mkdir()
        _init_git(project)
        _register_template(self._workspace_manager, "tpl")

        await client.post("/workspaces", json={
            "name": "get-ws",
            "project_root": str(project),
            "template": "tpl",
        })

        r = await client.get("/workspaces/get-ws")
        assert r.status_code == 200
        data = r.json()
        assert data["project_root"] == str(project)
        assert data["template"] == "tpl"
        assert "path" not in data

    async def test_list_workspaces_includes_fields(self, client, tmp_path):
        project = tmp_path / "list-project"
        project.mkdir()
        _init_git(project)

        await client.post("/workspaces", json={
            "name": "listed-ws",
            "project_root": str(project),
        })

        r = await client.get("/workspaces")
        assert r.status_code == 200
        workspaces = r.json()["workspaces"]
        ws = next(w for w in workspaces if w["name"] == "listed-ws")
        assert ws["project_root"] == str(project)

    async def test_update_workspace_project_root(self, client, tmp_path):
        project = tmp_path / "update-project"
        project.mkdir()
        _init_git(project)

        await client.post("/workspaces", json={
            "name": "upd-ws",
            "project_root": str(project),
        })

        new_project = tmp_path / "new-project"
        new_project.mkdir()
        r = await client.put("/workspaces/upd-ws", json={
            "project_root": str(new_project),
        })
        assert r.status_code == 200
        assert r.json()["project_root"] == str(new_project)

    async def test_update_workspace_project_root_empty_returns_409(self, client, tmp_path):
        project = tmp_path / "update-project-empty"
        project.mkdir()
        _init_git(project)

        await client.post("/workspaces", json={
            "name": "upd-ws-empty",
            "project_root": str(project),
        })

        r = await client.put("/workspaces/upd-ws-empty", json={
            "project_root": "",
        })
        assert r.status_code == 409

    async def test_create_duplicate_same_root_idempotent(self, client, tmp_path):
        project = tmp_path / "dup-project"
        project.mkdir()
        _init_git(project)

        r1 = await client.post("/workspaces", json={
            "name": "dup-ws",
            "project_root": str(project),
        })
        assert r1.status_code == 201
        r2 = await client.post("/workspaces", json={
            "name": "dup-ws",
            "project_root": str(project),
        })
        # Idempotent: same project_root returns 201
        assert r2.status_code == 201
        assert r2.json()["name"] == "dup-ws"

    async def test_create_duplicate_different_root_returns_409(self, client, tmp_path):
        project = tmp_path / "dup-project2"
        project.mkdir()
        _init_git(project)

        await client.post("/workspaces", json={
            "name": "dup-ws2",
            "project_root": str(project),
        })
        other = tmp_path / "other-project"
        other.mkdir()
        r = await client.post("/workspaces", json={
            "name": "dup-ws2",
            "project_root": str(other),
        })
        assert r.status_code == 409

    async def test_skill_put_lands_in_workspace_dir(self, client, tmp_path):
        project = tmp_path / "skill-project"
        project.mkdir()
        _init_git(project)

        await client.post("/workspaces", json={
            "name": "skill-ws",
            "project_root": str(project),
        })

        r = await client.put("/workspaces/skill-ws/skills/analyzer", json={
            "content": "You are an expert analyzer.",
            "description": "Analyzes text",
        })
        assert r.status_code == 200

        skill_file = project / ".aide" / "skills" / "analyzer" / "SKILL.md"
        assert skill_file.exists()
        content = skill_file.read_text(encoding="utf-8")
        assert "analyzer" in content

