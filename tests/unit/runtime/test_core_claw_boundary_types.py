from __future__ import annotations

from pathlib import Path

import pytest

from intent_core.models.event import ExecutionGraphEvent
from intent_core.models.node import Node, NodeType
from intent_core.runtime.event import EventBus
from intent_core.runtime.node_emitter import NodeEventEmitter
from intent_core.runtime.skills import SkillResolver
from intent_core.runtime.telemetry import activate_execution, publish_execution_graph_event
from intent_claw.agent.types import ClawContext
from intent_claw.models.binding import BindingMeta


def _write_skill(root: Path, name: str, content: str) -> None:
    skill_dir = root / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")


def test_claw_context_prefers_concrete_binding_meta_fields() -> None:
    ctx = ClawContext(
        request_metadata={
            "context_scope": "shared",
            "binding_required": False,
        },
        binding_meta=BindingMeta(
            context_scope="direct",
            binding_required=True,
        ),
    )

    assert ctx.context_scope == "direct"
    assert ctx.binding_required is True


@pytest.mark.asyncio
async def test_publish_execution_graph_event_uses_event_bus_contract() -> None:
    bus = EventBus()
    observed: list[ExecutionGraphEvent] = []
    bus.subscribe_all(
        lambda event: observed.append(event)
        if isinstance(event, ExecutionGraphEvent)
        else None
    )

    with activate_execution("exec-1"):
        publish_execution_graph_event(
            bus,
            kind="node",
            phase="started",
            entity_id="node-1",
            label="Node 1",
            status="running",
            data={"step": 1},
        )

    await bus.flush()

    assert len(observed) == 1
    assert observed[0].execution_id == "exec-1"
    assert observed[0].event_name == "node.started"
    assert observed[0].data["step"] == 1


@pytest.mark.asyncio
async def test_node_event_emitter_skill_events_use_core_skill_resolver(tmp_path: Path) -> None:
    _write_skill(
        tmp_path,
        "demo-skill",
        "---\nname: demo-skill\ndescription: Demo skill\n---\nBody.",
    )
    resolver = SkillResolver(tmp_path)

    bus = EventBus()
    observed: list[ExecutionGraphEvent] = []
    bus.subscribe_all(
        lambda event: observed.append(event)
        if isinstance(event, ExecutionGraphEvent)
        else None
    )

    emitter = NodeEventEmitter(bus)
    node = Node(
        id="node-1",
        name="Demo Node",
        type=NodeType.ACTION,
        prompt="do work",
    )

    with activate_execution("exec-2"):
        emitter.skill_events(node, ["demo-skill"], resolver)

    await bus.flush()

    completed = [
        event for event in observed
        if event.kind == "skill" and event.phase == "completed"
    ]
    assert len(completed) == 1
    assert completed[0].data["skill_name"] == "demo-skill"
    assert completed[0].data["description"] == "Demo skill"
    assert completed[0].data["available"] is True
