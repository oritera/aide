"""
Node event emitter — publishes node lifecycle events to an EventBus.

Extracted from SupervisorState to decouple event publishing from execution
state management.  Every method takes explicit parameters; the emitter holds
no mutable execution state (step counters, results, etc.).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel

from intent_core.models.agent import AgentResponse
from intent_core.models.node import Node
from intent_core.models.types import RuntimeMap
from intent_core.runtime.event import EventBusLike
from intent_core.runtime.skills import SkillResolver
from intent_core.runtime.telemetry import get_execution_id, publish_execution_graph_event


# ---------------------------------------------------------------------------
# Prompt-dump helpers (module-level)
# ---------------------------------------------------------------------------

_PROMPT_DUMP_SAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def _prompt_dump_root(metadata: RuntimeMap) -> Path | None:
    raw = metadata.get("prompt_dump_dir")
    if not isinstance(raw, str) or not raw.strip():
        from intent_config import ConfigManager

        raw = ConfigManager().config.claw.prompt_dump.dir
    if not isinstance(raw, str) or not raw.strip():
        return None
    return Path(raw).expanduser().resolve()


def _prompt_dump_run_label(metadata: RuntimeMap) -> str:
    raw = metadata.get("prompt_dump_run_label")
    if not isinstance(raw, str) or not raw.strip():
        from intent_config import ConfigManager

        raw = ConfigManager().config.claw.prompt_dump.run_label
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return "run"


def _safe_prompt_dump_name(value: str) -> str:
    cleaned = _PROMPT_DUMP_SAFE_CHARS.sub("-", value.strip()).strip("-.")
    return cleaned or "node"


# ---------------------------------------------------------------------------
# NodeEventEmitter
# ---------------------------------------------------------------------------

class NodeEventEmitter:
    """Stateless publisher for node lifecycle events.

    Holds only a reference to the event bus — all contextual data (current
    step, total steps, etc.) is passed explicitly to each method call.
    """

    def __init__(self, bus: EventBusLike) -> None:
        self._bus = bus

    # -- Simple node events (NodeStartEvent / NodeInputEvent / NodeOutputEvent)

    def node_start(
        self,
        node_id: str,
        node_name: str,
        node_type: str,
        step: int,
        total: int,
        prev_node: str | None = None,
        next_node: str | None = None,
    ) -> None:
        """Publish a :class:`NodeStartEvent`."""
        from intent_core.models import NodeStartEvent

        self._bus.publish(
            NodeStartEvent(
                node_id=node_id,
                node_name=node_name,
                node_type=node_type,
                step=step,
                total=total,
                prev_node=prev_node,
                next_node=next_node,
            )
        )

    def node_input(self, node_id: str, prompt: str) -> None:
        """Publish a :class:`NodeInputEvent`."""
        from intent_core.models import NodeInputEvent

        self._bus.publish(
            NodeInputEvent(
                node_id=node_id,
                prompt=prompt,
            )
        )

    def node_output(self, node_id: str, output: AgentResponse) -> None:
        """Publish a :class:`NodeOutputEvent`."""
        from intent_core.models import NodeOutputEvent

        self._bus.publish(
            NodeOutputEvent(
                node_id=node_id,
                output=output,
            )
        )

    # -- Execution-graph events (for the frontend timeline)

    @staticmethod
    def _node_graph_payload(agent_response: AgentResponse) -> RuntimeMap:
        """Extract a compact payload dict from an AgentResponse."""
        payload: RuntimeMap = {
            "title": agent_response.title or "",
            "summary": agent_response.summary or "",
            "message": agent_response.message or "",
            "error": agent_response.error or "",
        }
        if isinstance(agent_response.data, dict):
            payload["data"] = agent_response.data
        elif agent_response.data is not None:
            payload["raw_data"] = agent_response.data
        return payload

    def node_graph_started(
        self,
        node: Node,
        step: int,
        total: int,
        prev_node: str | None = None,
        next_node: str | None = None,
    ) -> None:
        """Publish an ``ExecutionGraphEvent`` for node start."""
        publish_execution_graph_event(
            self._bus,
            kind="node",
            phase="started",
            entity_id=node.id,
            parent_id=get_execution_id(),
            node_id=node.id,
            label=node.name,
            status="running",
            data={
                "node_name": node.name,
                "node_type": node.type.value,
                "step": step,
                "total": total,
                "prev_node": prev_node or "",
                "next_node": next_node or "",
            },
        )

    def node_graph_completed(
        self,
        node: Node,
        response: AgentResponse,
    ) -> None:
        """Publish an ``ExecutionGraphEvent`` for node completion."""
        publish_execution_graph_event(
            self._bus,
            kind="node",
            phase="completed",
            entity_id=node.id,
            parent_id=get_execution_id(),
            node_id=node.id,
            label=node.name,
            status="error" if response.error else "completed",
            data=self._node_graph_payload(response),
        )

    # -- Intent node events

    def intent_node_start(self, user_intent: str) -> None:
        """Publish an :class:`IntentNodeStartEvent`."""
        from intent_core.models import IntentNodeStartEvent

        self._bus.publish(IntentNodeStartEvent(user_intent=user_intent))

    def intent_node_result(
        self,
        success: bool,
        params: RuntimeMap,
        reasoning: str,
        error_message: str | None = None,
    ) -> None:
        """Publish an :class:`IntentNodeResultEvent`."""
        from intent_core.models import IntentNodeResultEvent

        self._bus.publish(
            IntentNodeResultEvent(
                success=success,
                params=params,
                reasoning=reasoning,
                error_message=error_message,
            )
        )

    # -- Skill events

    def skill_events(
        self,
        node: Node,
        skill_names: list[str],
        skill_resolver: SkillResolver | None,
    ) -> None:
        """Publish start+completed ``ExecutionGraphEvent`` pairs for each skill.

        When ``skill_resolver`` is absent, a synthetic ``available=True`` stub
        is used for every name.
        """
        if not skill_names:
            return

        if skill_resolver is None:
            resolved_skills = [
                {"name": name, "description": "", "available": True, "missing": [], "files": []}
                for name in skill_names
            ]
        else:
            resolved_skills = skill_resolver.list_skills(skill_names)

        skills_by_name = {
            str(skill.get("name") or ""): skill
            for skill in resolved_skills
            if str(skill.get("name") or "")
        }

        for skill_name in skill_names:
            skill = skills_by_name.get(skill_name, {
                "name": skill_name,
                "description": "",
                "available": False,
                "missing": [],
                "files": [],
            })

            publish_execution_graph_event(
                self._bus,
                kind="skill",
                phase="started",
                entity_id=f"{node.id}:skill:{skill_name}",
                parent_id=node.id,
                node_id=node.id,
                label=skill_name,
                status="running",
                data={
                    "skill_name": skill_name,
                },
            )

            available = bool(skill.get("available", True))
            publish_execution_graph_event(
                self._bus,
                kind="skill",
                phase="completed",
                entity_id=f"{node.id}:skill:{skill_name}",
                parent_id=node.id,
                node_id=node.id,
                label=skill_name,
                status="completed" if available else "error",
                data={
                    "skill_name": skill_name,
                    "description": str(skill.get("description") or ""),
                    "available": available,
                    "missing": list(skill.get("missing") or []),
                    "files": list(skill.get("files") or []),
                },
            )

    # -- Prompt dump (debug aid)

    def dump_llm_prompt(
        self,
        *,
        metadata: RuntimeMap,
        node: Node,
        prompt: str,
        system_prompt: str | None,
        role_prompt: str | None,
        user_messages: list[str],
        mode: str,
        graph_name: str,
        step: int,
    ) -> None:
        """Write the compiled LLM prompt to disk for offline debugging.

        Only writes when ``metadata["prompt_dump_dir"]`` or
        ``config.claw.prompt_dump.dir`` resolves to a non-empty directory.
        """
        dump_root = _prompt_dump_root(metadata)
        if dump_root is None:
            return

        run_dir = dump_root / _safe_prompt_dump_name(_prompt_dump_run_label(metadata))
        run_dir.mkdir(parents=True, exist_ok=True)

        stem = f"{step:03d}_{_safe_prompt_dump_name(node.id)}"
        payload = {
            "graph_name": graph_name,
            "node_id": node.id,
            "node_name": node.name,
            "node_type": node.type.value,
            "step": step,
            "mode": mode,
            "channel": str(metadata.get("channel") or ""),
            "session_id": str(metadata.get("session_id") or ""),
            "task_id": str(metadata.get("task_id") or ""),
            "task_name": str(metadata.get("task_name") or ""),
            "trigger": str(metadata.get("trigger") or ""),
            "role_prompt": role_prompt or "",
            "user_messages": user_messages,
        }
        (run_dir / f"{stem}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (run_dir / f"{stem}.user.txt").write_text(prompt, encoding="utf-8")
        if system_prompt:
            (run_dir / f"{stem}.system.xml").write_text(system_prompt, encoding="utf-8")
