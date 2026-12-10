"""Non-live integration coverage for realistic prompt generation."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from intent_core.config.manager import AideConfig
from intent_core.executor.base import Executor
from intent_core.models.agent import AgentResponse
from intent_core.models.event import NodeInputEvent
from intent_core.runtime.event import EventBus
from intent_claw.agent.loop import AgentLoop
from intent_claw.models.execution import ExecutionRequest, PatternExecutionSpec
from intent_claw.models.hooks import HookAction, HookEvent, HookResult
from intent_claw.patterns.executor import PatternExecutor
from mtp.infra.models import CmdInfra, CmdTool, InfraManager, save_infra

pytestmark = pytest.mark.integration


PROMPT_PATTERN = """\
name: probe
description: prompt probe
metadata:
  skills: [graph_skill]
nodes:
- id: start
  type: intention
  name: Start
  prompt: |
    Understand the goal.
  edge:
  - to: act
    condition: always
- id: act
  type: action
  name: Act
  prompt: |
    Do the work.
  metadata:
    skills: [node_skill]
  edge:
  - to: done
    condition: always
- id: done
  type: result
  name: Done
  prompt: |
    Return the result.
"""


HOOK_PATTERN = """\
name: hook_probe
description: hook probe
nodes:
- id: start
  type: intention
  name: Start
  prompt: Understand the goal.
  edge:
  - to: done
    condition: always
- id: done
  type: result
  name: Done
  prompt: Return the result.
"""


INFRA_PATTERN = """\
name: infra_probe
description: infra probe
infra: tools/infra.yaml
nodes:
- id: start
  type: intention
  name: Start
  prompt: Understand the goal.
  edge:
  - to: done
    condition: always
- id: done
  type: result
  name: Done
  prompt: Return the result.
"""


SKILL_TEMPLATE = """\
---
name: {name}
description: {description}
---

{name} body.
"""


class _CapturingExecutor(Executor):
    def __init__(self) -> None:
        super().__init__(model=None, event_bus=None)
        self.calls: list[dict[str, object]] = []
        self.registry_namespaces: list[list[str]] = []

    async def run(  # type: ignore[override]
        self,
        prompt: str,
        *,
        schema=None,
        system=None,
        deps=None,
        registry=None,
        allow_tools: bool = True,
        session_id: str | None = None,
    ) -> AgentResponse:
        if prompt.startswith("Summarize the node output below"):
            return AgentResponse(
                title="Summary",
                summary="Runtime summary",
                data={"title": "Summary", "summary": "Runtime summary"},
                raw_response="summary",
                usage={},
            )
        if prompt.startswith("## Evaluation"):
            match = re.search(r"- `([^`]+)`", prompt)
            route_target = match.group(1) if match else "done"
            return AgentResponse(
                message=f"route_target: {route_target}",
                raw_response=f"route_target: {route_target}",
                usage={},
            )
        self.calls.append(
            {
                "prompt": prompt,
                "system": system,
                "schema": schema,
                "allow_tools": allow_tools,
                "session_id": session_id,
                "user_messages": (
                    list(getattr(deps, "user_messages", [])) if deps else []
                ),
            }
        )
        namespaces = (
            sorted(self._registry.list_namespaces())
            if getattr(self, "_registry", None)
            else []
        )
        self.registry_namespaces.append(namespaces)
        if _extract_node_name(prompt) == "Done":
            return AgentResponse(data={"final": "ok"}, raw_response="done", usage={})
        return AgentResponse(data={"step": "ok"}, raw_response="ok", usage={})


def _setup_workspace(tmp_path: Path) -> Path:
    (tmp_path / "memory").mkdir()
    (tmp_path / ".aide" / "sessions").mkdir(parents=True, exist_ok=True)
    (tmp_path / "patterns").mkdir()
    return tmp_path


def _write_skill(base: Path, name: str, description: str) -> None:
    skill_dir = base / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        SKILL_TEMPLATE.format(name=name, description=description),
        encoding="utf-8",
    )


def _extract_node_name(prompt: str) -> str:
    match = re.search(r"# node\s*\n\s*(.*?)(?:\n|$)", prompt)
    if match:
        return match.group(1).strip()
    raise AssertionError(f"node section not found in prompt:\n{prompt}")


class TestPromptGenerationIntegration:
    async def test_run_pattern_uses_real_prompt_chain(self, tmp_path: Path) -> None:
        ws = _setup_workspace(tmp_path)
        (ws / "patterns" / "probe.yaml").write_text(PROMPT_PATTERN, encoding="utf-8")
        (ws / "AGENTS.md").write_text(
            "Workspace bootstrap instructions.", encoding="utf-8"
        )
        _write_skill(ws, "graph_skill", "Graph skill")
        _write_skill(ws, "node_skill", "Node skill")

        executor = _CapturingExecutor()
        loop = AgentLoop(
            config=AideConfig(claw={"workspace": str(ws)}),
            executor=executor,
            workspace=ws,
        )

        result = await loop.handle(
            ExecutionRequest(
                source="session",
                channel="cli",
                session_id="prompt",
                content="inspect prompt",
                execution=PatternExecutionSpec(pattern="probe"),
                metadata={"sender_id": "user"},
            )
        )

        assert result.data == {"final": "ok"}
        assert len(executor.calls) == 3

        systems = [str(call["system"]) for call in executor.calls]
        assert len(set(systems)) == 3
        assert all("# identity" in system for system in systems)
        assert all("# environment" in system for system in systems)
        assert all("# workspace-files" not in system for system in systems)
        assert all("# patterns" not in system for system in systems)
        assert "entry planner" in systems[0]
        assert "persistent execution environment" in systems[1]
        assert "final response" in systems[2]

        prompts = [str(call["prompt"]) for call in executor.calls]
        assert "# workspace-files" in prompts[0]
        assert "Workspace bootstrap instructions." in prompts[0]
        assert "graph_skill" in prompts[0]
        assert "# node" in prompts[0] and "Start" in prompts[0]
        assert "# turn-context" in prompts[0]
        assert "# user-intent\n\ninspect prompt" in prompts[0]
        assert re.search(r"- graph_skill:.*\n\s+dir:", prompts[0])
        assert not re.search(r"- node_skill:.*\n\s+dir:", prompts[0])

        assert "# node" in prompts[1] and "Act" in prompts[1]
        assert "# heap" in prompts[1]
        assert "- start: (dict)" in prompts[1]
        assert "graph_skill" in prompts[1]
        assert re.search(r"- node_skill:.*\n\s+dir:", prompts[1])

        assert "# node" in prompts[2] and "Done" in prompts[2]
        assert "- act: (dict)" in prompts[2]
        assert "graph_skill" in prompts[2]
        assert not re.search(r"- node_skill:.*\n\s+dir:", prompts[2])

    async def test_node_input_event_matches_prompt_after_hook_modification(
        self, tmp_path: Path
    ) -> None:
        ws = _setup_workspace(tmp_path)
        (ws / "patterns" / "hook_probe.yaml").write_text(HOOK_PATTERN, encoding="utf-8")

        executor = _CapturingExecutor()
        event_bus = EventBus()
        loop = AgentLoop(
            config=AideConfig(claw={"workspace": str(ws)}),
            executor=executor,
            workspace=ws,
            event_bus=event_bus,
        )

        @loop.hooks.on(HookEvent.BEFORE_NODE)
        async def _inject_prompt(event: str, payload: dict) -> HookResult:
            return HookResult(
                action=HookAction.MODIFY,
                data={"prompt": payload["prompt"] + "\nHOOK_APPEND"},
            )

        await loop.handle(
            ExecutionRequest(
                source="session",
                channel="cli",
                session_id="hook",
                content="inspect hook",
                execution=PatternExecutionSpec(pattern="hook_probe"),
                metadata={"sender_id": "user"},
            )
        )
        await event_bus.shutdown()

        prompts = [str(call["prompt"]) for call in executor.calls]
        assert len(prompts) == 2
        assert all("HOOK_APPEND" in prompt for prompt in prompts)

    async def test_pattern_relative_infra_path_resolves_from_pattern_directory(
        self, tmp_path: Path
    ) -> None:
        ws = _setup_workspace(tmp_path)
        pattern_dir = ws / "patterns"
        tools_dir = pattern_dir / "tools"
        tools_dir.mkdir(parents=True, exist_ok=True)
        (pattern_dir / "infra_probe.yaml").write_text(INFRA_PATTERN, encoding="utf-8")
        save_infra(
            InfraManager(
                infras=[
                    CmdInfra(
                        type="cmd",
                        name="hello_cmd",
                        tools=[CmdTool(name="hello_cmd", command="echo", args=["ok"])],
                    )
                ]
            ),
            tools_dir / "infra.yaml",
        )

        executor = _CapturingExecutor()
        pattern_executor = PatternExecutor(
            name="infra_probe",
            graph_path=pattern_dir / "infra_probe.yaml",
        )

        data = await pattern_executor.execute(
            "inspect infra",
            executor=executor,
            workspace_path=ws,
            system_prompt="# identity\n\nworkspace",
        )

        assert data.data == {"final": "ok"}
        assert executor.registry_namespaces
        assert "hello_cmd" in executor.registry_namespaces[0]
