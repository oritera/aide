"""Tests for SkillsLoader and PatternExecutor."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from intent_claw.paths import RESOURCES_DIR
from intent_claw.models.execution import PatternExecutionSpec
from intent_claw.patterns.executor import PatternExecutor
from intent_claw.skills.loader import Skill, SkillsLoader
from intent_claw.models.workspace import PatternEntry
from intent_core.models.agent import AgentResponse

def _count_default_skills() -> int:
    """Count skills discovered by a loader pointed at a non-existent workspace dir."""
    loader = SkillsLoader(Path("/nonexistent"))
    loader.discover()
    return len(loader.skills)

_DEFAULT_SKILL_COUNT = _count_default_skills()


# ── SkillsLoader ─────────────────────────────────────────────────────

class TestSkillsLoader:
    def _write_skill(self, skills_dir: Path, name: str, content: str) -> None:
        d = skills_dir / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(content, encoding="utf-8")

    def test_discover_single_skill(self, tmp_path):
        self._write_skill(tmp_path / "skills", "greet", (
            "---\nname: greet\ndescription: Say hello\nalways: true\n---\n"
            "You greet the user warmly."
        ))
        loader = SkillsLoader(tmp_path)
        loader.discover()

        assert "greet" in loader.skills
        s = loader.skills["greet"]
        assert s.name == "greet"
        assert s.description == "Say hello"
        assert s.always is True
        assert "greet the user" in s.content

    def test_discover_multiple(self, tmp_path):
        self._write_skill(tmp_path / "skills", "a", "---\nname: alpha\n---\nBody A")
        self._write_skill(tmp_path / "skills", "b", "---\nname: beta\nalways: true\n---\nBody B")
        loader = SkillsLoader(tmp_path)
        loader.discover()
        assert "a" in loader.skills
        assert "b" in loader.skills
        assert len(loader.skills) == _DEFAULT_SKILL_COUNT + 2

    def test_get_always_skills(self, tmp_path):
        self._write_skill(tmp_path / "skills", "a", "---\nname: a\nalways: true\n---\nA")
        self._write_skill(tmp_path / "skills", "b", "---\nname: b\nalways: false\n---\nB")
        self._write_skill(tmp_path / "skills", "c", "---\nname: c\nalways: true\n---\nC")
        loader = SkillsLoader(tmp_path)
        loader.discover()

        always = loader.get_always_skills()
        names = {s.name for s in always}
        assert {"a", "c"}.issubset(names)

    def test_discover_populates_files(self, tmp_path):
        skills_dir = tmp_path / "skills" / "x"
        skills_dir.mkdir(parents=True)
        (skills_dir / "SKILL.md").write_text("---\nname: x\n---\nX", encoding="utf-8")
        (skills_dir / "extra.txt").write_text("extra", encoding="utf-8")
        loader = SkillsLoader(tmp_path)
        loader.discover()

        assert "extra.txt" in loader.skills["x"].files

    def test_get_skill_content(self, tmp_path):
        self._write_skill(tmp_path / "skills", "s1", "---\nname: s1\n---\nThe body text.")
        loader = SkillsLoader(tmp_path)
        loader.discover()

        assert "The body text." in loader.get_skill_content("s1")
        assert loader.get_skill_content("nonexistent") is None

    def test_frontmatter_with_requirements(self, tmp_path):
        self._write_skill(tmp_path / "skills", "r", (
            "---\nname: r\nrequirements:\n  - numpy\n  - pandas\n---\nBody"
        ))
        loader = SkillsLoader(tmp_path)
        loader.discover()
        assert loader.skills["r"].requirements == ["numpy", "pandas"]

    def test_no_frontmatter(self, tmp_path):
        self._write_skill(tmp_path / "skills", "plain", "Just plain markdown, no frontmatter.")
        loader = SkillsLoader(tmp_path)
        loader.discover()

        s = loader.skills["plain"]
        assert s.name == "plain"  # falls back to directory name
        assert "plain markdown" in s.content

    def test_rediscover_clears(self, tmp_path):
        self._write_skill(tmp_path / "skills", "a", "---\nname: a\n---\nA")
        loader = SkillsLoader(tmp_path)
        loader.discover()
        assert "a" in loader.skills
        assert len(loader.skills) == _DEFAULT_SKILL_COUNT + 1

        # Remove skill dir and rediscover
        import shutil
        shutil.rmtree(tmp_path / "skills" / "a")
        loader.discover()
        assert "a" not in loader.skills
        assert len(loader.skills) == _DEFAULT_SKILL_COUNT

    async def test_skill_directory_is_not_executable_via_run(self, tmp_path):
        skill_dir = tmp_path / "skills" / "echo_skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: echo_skill\ndescription: Echo prompt skill\n---\nEcho briefly.",
            encoding="utf-8",
        )
        (skill_dir / "graph.yaml").write_text("name: ignored\nnodes: []\n", encoding="utf-8")
        (tmp_path / "memory").mkdir()
        (tmp_path / ".aide" / "sessions").mkdir(parents=True, exist_ok=True)

        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop

        executor = MagicMock()
        loop = AgentLoop(
            config=AideConfig(claw={"workspace": str(tmp_path)}),
            executor=executor,
            workspace=tmp_path,
        )

        with pytest.raises(ValueError, match="Pattern 'echo_skill' not found"):
            await loop.execute_pattern_by_name("echo_skill", "hi")
        executor.run.assert_not_called()


# ── PatternExecutor ──────────────────────────────────────────────────

MINIMAL_GRAPH_YAML = """\
name: test_graph
description: minimal test graph

nodes:
- id: start
  type: intention
  name: Start
  prompt: "Echo the user intent back."
  edge:
  - to: done
    condition: always

- id: done
  type: action
  name: Done
  prompt: "Return the result."
"""


class TestPatternExecutor:
    def _write_graph(self, tmp_path: Path) -> Path:
        p = tmp_path / "test_graph.yaml"
        p.write_text(MINIMAL_GRAPH_YAML, encoding="utf-8")
        return p

    def _mock_executor(self) -> MagicMock:
        executor = MagicMock()
        executor.infra_paths = []
        executor.clone_for_template.return_value = executor
        return executor

    async def test_execute_calls_intent_executor(self, tmp_path):
        """Verify PatternExecutor wires PatternParser -> GraphRunner -> execute correctly."""
        p = self._write_graph(tmp_path)
        executor = PatternExecutor(name="test", graph_path=p)

        mock_executor = self._mock_executor()
        mock_response = AgentResponse(data={"result": "hello"}, raw_response='{"result":"hello"}', usage={})

        with patch("intent_core.GraphRunner") as MockIE:
            instance = MockIE.return_value
            instance.execute = AsyncMock(return_value=mock_response)

            result = await executor.execute("say hello", executor=mock_executor)

        # GraphRunner was created with parsed graph + executor
        MockIE.assert_called_once()
        call_kwargs = MockIE.call_args
        assert call_kwargs.kwargs.get("agent") is mock_executor or call_kwargs[1].get("agent") is mock_executor

        # execute was called with IntentInput
        instance.execute.assert_awaited_once()
        assert result.data == {"result": "hello"}

    async def test_execute_passes_event_bus(self, tmp_path):
        """Verify event_bus is forwarded to GraphRunner."""
        p = self._write_graph(tmp_path)
        executor = PatternExecutor(name="test", graph_path=p)

        mock_executor = self._mock_executor()
        mock_eb = MagicMock()
        mock_response = MagicMock()
        mock_response.data = "ok"

        with patch("intent_core.GraphRunner") as MockIE:
            instance = MockIE.return_value
            instance.execute = AsyncMock(return_value=mock_response)

            await executor.execute("test", executor=mock_executor, event_bus=mock_eb)

        call_kwargs = MockIE.call_args
        assert call_kwargs.kwargs.get("event_bus") is mock_eb or call_kwargs[1].get("event_bus") is mock_eb

    async def test_execute_parses_graph_file(self, tmp_path):
        """Verify PatternParser.parse_file is called with the correct path."""
        p = self._write_graph(tmp_path)
        executor = PatternExecutor(name="test", graph_path=p)

        mock_executor = self._mock_executor()
        mock_response = MagicMock()
        mock_response.data = None

        with patch("intent_core.PatternParser") as MockParser, \
             patch("intent_core.GraphRunner") as MockIE:
            MockParser.parse_file.return_value = MagicMock()
            instance = MockIE.return_value
            instance.execute = AsyncMock(return_value=mock_response)

            await executor.execute("test", executor=mock_executor)

        MockParser.parse_file.assert_called_once_with(p)

    async def test_execute_forwards_workspace_and_system_prompt(self, tmp_path):
        """Workspace-aware pattern execution forwards compiler context wiring."""
        p = self._write_graph(tmp_path)
        executor = PatternExecutor(name="test", graph_path=p)

        mock_executor = self._mock_executor()
        mock_response = MagicMock()
        mock_response.data = {"ok": True}
        system_prompt = "<prompt><identity>workspace prompt</identity></prompt>"

        with patch("intent_core.GraphRunner") as MockIE:
            instance = MockIE.return_value
            instance.execute = AsyncMock(return_value=mock_response)

            await executor.execute(
                "test",
                executor=mock_executor,
                workspace_path=tmp_path,
                system_prompt=system_prompt,
            )

        call_kwargs = MockIE.call_args
        assert call_kwargs.kwargs.get("workspace_path") == tmp_path
        assert call_kwargs.kwargs.get("system_prompt") == system_prompt

    async def test_execute_passes_claw_skill_resolver(self, tmp_path):
        """Selected builtin skills must resolve through the claw skill catalog."""
        p = self._write_graph(tmp_path)
        executor = PatternExecutor(name="test", graph_path=p)

        mock_executor = self._mock_executor()
        mock_response = MagicMock()
        mock_response.data = {"ok": True}

        with patch("intent_core.GraphRunner") as MockIE:
            instance = MockIE.return_value
            instance.execute = AsyncMock(return_value=mock_response)

            await executor.execute(
                "test",
                executor=mock_executor,
                workspace_path=tmp_path,
                execution=PatternExecutionSpec(skills=["team"]),
            )

        resolver = MockIE.call_args.kwargs["skill_resolver"]
        items = resolver.list_skills(["team"])
        assert len(items) == 1
        assert items[0]["name"] == "team"
        assert items[0]["available"] is True

    async def test_execute_forwards_graph_base_path(self, tmp_path):
        """Relative infra paths should resolve from the pattern directory."""
        p = self._write_graph(tmp_path)
        executor = PatternExecutor(name="test", graph_path=p)

        mock_executor = self._mock_executor()
        mock_response = MagicMock()
        mock_response.data = {"ok": True}

        with patch("intent_core.GraphRunner") as MockIE:
            instance = MockIE.return_value
            instance.execute = AsyncMock(return_value=mock_response)

            await executor.execute("test", executor=mock_executor)

        call_kwargs = MockIE.call_args
        assert call_kwargs.kwargs.get("graph_base_path") == p.parent


class TestAgentLoopPatternPrompt:
    async def test_execute_pattern_uses_claw_system_prompt(self, tmp_path):
        from intent_core.config.manager import AideConfig
        from intent_claw.agent.loop import AgentLoop

        (tmp_path / "memory").mkdir()
        (tmp_path / ".aide" / "sessions").mkdir(parents=True, exist_ok=True)
        loop = AgentLoop(
            config=AideConfig(claw={"workspace": str(tmp_path)}),
            executor=MagicMock(),
            workspace=tmp_path,
        )
        loop.context_builder.build_system_prompt = AsyncMock(
            return_value="<prompt><identity>workspace</identity></prompt>",
        )
        pattern = PatternEntry(name="demo", description="demo", path=tmp_path / "demo.yaml")

        with patch("intent_claw.patterns.executor.PatternExecutor.execute", new_callable=AsyncMock) as execute_mock:
            execute_mock.return_value = AgentResponse(data={"ok": True}, usage={})
            result = await loop._execute_pattern(pattern, "run demo")

        assert result.data == {"ok": True}
        loop.context_builder.build_system_prompt.assert_awaited_once()
        kwargs = execute_mock.await_args.kwargs
        assert kwargs["system_prompt"] == "<prompt><identity>workspace</identity></prompt>"
        assert kwargs["workspace_path"] == loop.config_root

