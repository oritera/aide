"""
Oracle function - runtime wrapper around agent execution.

Contract:
- ``action()`` runs the LLM with free-text output (no pydantic schema).
  The LLM's free text becomes ``AgentResponse.message``.
- ``dialectics()`` delegates to ``action()`` with mode="dialectics" and
  eval-enrichment enabled, extracting ``route_target`` via reasoning. Tools
  are disabled for this pass; evaluation is a routing decision, not an action
  runtime.
- ``_summarize()`` and ``_extract_route()`` are the two post-action
  reasoning passes. The former fills ``title``/``summary``; the latter
  additionally extracts ``route_target`` into ``AgentResponse.data`` for
  eval nodes. Each is one template + one schema — no mode flag.
- ``reasoning()`` is the ONLY entry point that accepts a schema argument.
  Everywhere else in the runtime is schema-free.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from pydantic import BaseModel

from intent_core.executor import Executor as BaseAgent
from intent_core.models.agent import AgentResponse, TitleSummary
from intent_core.models.eval_state import EvalReasoned
from intent_core.models.prompt import Prompt
from intent_core.models.types import OutputSchema
from intent_core.runtime.instance_port import RuntimeInstance
from intent_core.prompt_loader import PromptLoader
from intent_core.runtime.system_prompt import runtime_context_text

if TYPE_CHECKING:
    from intent_core.models import ModelRequestEvent, ModelResponseEvent
    from intent_core.tracing.tracer import Tracer
    from mtp.infra.registry import Registry

__all__ = ["OracleFunction", "OracleRuntimeDeps"]

log = logging.getLogger(__name__)


class OracleRuntimeDeps:
    """Deps wrapper providing oracle + mtp instance for tool calls."""

    def __init__(self, instance: RuntimeInstance, oracle: "OracleFunction") -> None:
        self.instance = instance
        self.oracle = oracle
        self.session_id: str = ""
        self.user_messages: list[str] = []
        self.history: list["ModelRequestEvent | ModelResponseEvent"] = []
        self.registry: "Registry | None" = None
        self.mcp_url: str | None = None
        self.prefer_bound_runtime_tools: bool = False

    def for_reasoning(self) -> "OracleRuntimeDeps":
        """Create a fresh deps for independent reasoning calls (no history)."""
        fresh = OracleRuntimeDeps(self.instance, self.oracle)
        fresh.session_id = self.session_id
        fresh.registry = self.registry
        fresh.mcp_url = self.mcp_url
        return fresh


def make_recall_builtin(tracer: "Tracer") -> Callable[..., str]:
    """Create a ``recall`` builtin that lets the LLM query past execution records.

    Usage inside python_exec::

        # Retrieve all past successful executions for this graph
        result = recall()

        # Filter by node id
        result = recall(node_id="parse_input")

        # Limit results
        result = recall(limit=5)

        # Include failed executions
        result = recall(success=None)
    """

    def recall(
        *,
        node_id: str | None = None,
        success: bool | None = True,
        limit: int = 5,
    ) -> str:
        """Recall past execution records from previous runs of this graph.

        Args:
            node_id: Filter by specific node ID. None returns records from all nodes.
            success: True=only successful, False=only failed, None=all.
            limit: Maximum number of records to return (default 5).

        Returns:
            Formatted string of past execution records (code + output + result).
        """
        blocks = tracer.find_block(
            success=success,
            node_id=node_id,
            limit=limit,
        )
        if not blocks:
            return "No past execution records found."

        lines: list[str] = []
        for i, block in enumerate(blocks, 1):
            lines.append(f"--- Record {i} ---")
            lines.append(f"Code:")
            lines.append(block.code)
            if block.output.stdout and block.output.stdout.strip():
                lines.append(f"Output:")
                lines.append(block.output.stdout.strip())
            if block.output.result is not None:
                try:
                    result_str = json.dumps(
                        block.output.result,
                        ensure_ascii=False,
                        default=str,
                    )
                    if len(result_str) <= 500:
                        lines.append(f"Result: {result_str}")
                    else:
                        lines.append(f"Result: {result_str[:500]}...")
                except (TypeError, ValueError):
                    lines.append(f"Result: {block.output.result!r}"[:500])
            if block.output.traceback is not None:
                lines.append(f"Error: {block.output.traceback.exc_value}")
            lines.append("")
        return "\n".join(lines)

    return recall


class OracleFunction:
    """Runtime adapter between nodes and agents."""

    def __init__(self, agent: BaseAgent) -> None:
        self._agent = agent
        self._prompt_loader = PromptLoader(
            [Path(__file__).resolve().parent / "prompts"]
        )

    @property
    def agent(self) -> BaseAgent:
        return self._agent

    async def oracle(
        self,
        *,
        system_prompt: str | None,
        user_prompt: str,
        schema: OutputSchema = str,
        deps: OracleRuntimeDeps | None = None,
        allow_tools: bool = True,
    ) -> AgentResponse:
        """Execute the agent with optional per-run dependencies.

        *schema* defaults to ``str`` (free-form text, no output validation).
        Pass a Pydantic BaseModel subclass for structured output when needed.
        *allow_tools* gates tool exposure for this call; ``reasoning()`` uses
        ``False`` so enrichment is a pure text-to-structured transform.
        """
        return await self._agent.run(
            user_prompt,
            schema=schema,
            system=system_prompt,
            deps=deps,
            registry=deps.registry if deps else None,
            allow_tools=allow_tools,
            session_id=deps.session_id or None if deps else None,
        )

    async def action(
        self,
        *,
        role_prompt: str | None = None,
        user_prompt: str,
        system_prompt_override: str | None = None,
        deps: OracleRuntimeDeps | None = None,
        mode: str = "action",
        allow_tools: bool = True,
        eval_enrich: bool = False,
        eval_valid_targets: list[str] | None = None,
    ) -> AgentResponse:
        """Execute an ACTION, INTENTION, or EVALUATION node.

        The main LLM run is schema-free: it produces free text which lands
        in ``AgentResponse.message``. A secondary reasoning pass then fills
        structured fields: ``_summarize`` populates ``title``/``summary``
        for non-eval nodes; eval nodes (``eval_enrich=True``) call
        ``_extract_route`` with ``eval_valid_targets`` so ``route_target``
        is extracted from free text into ``response.data``.
        """
        response = await self.oracle(
            user_prompt=user_prompt,
            schema=str,
            system_prompt=self.resolve_system_prompt(
                role_prompt=role_prompt,
                system_prompt_override=system_prompt_override,
                mode=mode,
            ),
            deps=deps,
            allow_tools=allow_tools,
        )
        if eval_enrich:
            await self._extract_route(response, deps, eval_valid_targets or [])
        else:
            await self._summarize(response, deps)
        return response

    async def dialectics(
        self,
        *,
        role_prompt: str | None = None,
        user_prompt: str,
        system_prompt_override: str | None = None,
        deps: OracleRuntimeDeps | None = None,
        eval_valid_targets: list[str] | None = None,
    ) -> AgentResponse:
        """Execute an EVALUATION node — review output, extract route.

        Delegates to ``action()`` with mode="dialectics" and eval-enrichment
        enabled. The evaluator's route_target is extracted from free-text
        via reasoning, not via a tool call. The evaluator never receives
        runtime tools; any checkpoint or route side effects are runtime
        mechanisms outside the model turn.
        """
        return await self.action(
            role_prompt=role_prompt,
            user_prompt=user_prompt,
            system_prompt_override=system_prompt_override,
            deps=deps,
            mode="dialectics",
            allow_tools=False,
            eval_enrich=True,
            eval_valid_targets=eval_valid_targets,
        )

    async def reasoning(
        self,
        *,
        prompt: str,
        schema: OutputSchema = str,
        system_prompt: str | None = None,
        deps: OracleRuntimeDeps | None = None,
    ) -> AgentResponse:
        """Lightweight reasoning — no tools, independent context.

        This is the ONLY oracle entry point that accepts a schema. Use it
        for structured post-processing (e.g. ``TitleSummary``). Tools are
        disabled and conversation history is NOT inherited — the prompt
        must carry all necessary context.
        """
        reasoning_deps = deps.for_reasoning() if deps else None
        return await self.oracle(
            user_prompt=prompt,
            schema=schema,
            system_prompt=system_prompt
            or self._build_system_prompt(None, mode="action"),
            deps=reasoning_deps,
            allow_tools=False,
        )

    def resolve_system_prompt(
        self,
        *,
        role_prompt: str | None = None,
        system_prompt_override: str | None = None,
        mode: str,
    ) -> str | None:
        mode_prompt = self._build_system_prompt(role_prompt, mode=mode)
        if not system_prompt_override:
            return mode_prompt
        if not mode_prompt:
            return system_prompt_override
        return f"{system_prompt_override}\n\n{mode_prompt}"

    async def _summarize(
        self,
        response: AgentResponse,
        deps: OracleRuntimeDeps | None,
    ) -> None:
        """Populate ``title``/``summary`` via a reasoning pass (TitleSummary)."""
        text = response.message or response.raw_response or ""
        if not text or (response.title and response.summary):
            return
        try:
            resp = await self.reasoning(
                prompt=self._load_prompt("reasoning_summary").format(text=text[:4000]),
                schema=TitleSummary,
                deps=deps,
            )
        except Exception as exc:
            log.warning("summarize failed: %s", exc)
            return
        if isinstance(resp.data, TitleSummary):
            response.title = response.title or resp.data.title
            response.summary = response.summary or resp.data.summary

    async def _extract_route(
        self,
        response: AgentResponse,
        deps: OracleRuntimeDeps | None,
        valid_targets: list[str],
    ) -> None:
        """Populate ``title``/``summary``/``data`` with ``EvalReasoned``.

        ``valid_targets`` is rendered as a bullet list in the prompt so the
        LLM is constrained to the allowed node IDs.
        """
        text = response.message or response.raw_response or ""
        if not text:
            return
        parsed_route = self._parse_route_target(text, valid_targets)
        if parsed_route:
            response.data = EvalReasoned(route_target=parsed_route)
            return
        targets = "\n".join(f"- {t}" for t in sorted(set(valid_targets)))
        try:
            resp = await self.reasoning(
                prompt=self._load_prompt("reasoning_route").format(
                    text=text[:4000],
                    valid_targets=targets,
                ),
                schema=EvalReasoned,
                deps=deps,
            )
        except Exception as exc:
            log.warning("route extraction failed: %s", exc)
            return
        if isinstance(resp.data, EvalReasoned):
            response.title = response.title or resp.data.title
            response.summary = response.summary or resp.data.summary
            if resp.data.route_target:
                response.data = resp.data

    @staticmethod
    def _parse_route_target(text: str, valid_targets: list[str]) -> str:
        """Extract the explicit ``route_target: <id>`` line from eval text."""
        if not text or not valid_targets:
            return ""
        lookup = {target.lower(): target for target in valid_targets}
        for match in re.finditer(
            r"(?im)^\s*route_target\s*[:=]\s*[`\"']?([A-Za-z0-9_.:-]+)[`\"']?\s*$",
            text,
        ):
            candidate = match.group(1).strip().lower()
            target = lookup.get(candidate)
            if target:
                return target
        return ""

    def _build_system_prompt(
        self,
        role_prompt: str | None,
        *,
        mode: str,
    ) -> str | None:
        prompt = Prompt()
        system = prompt.add_group("system")
        mode_name = (
            mode
            if mode in {"action", "dialectics", "intention", "result"}
            else "action"
        )
        instructions = self._load_prompt(mode_name)
        if role_prompt:
            instructions = (
                f"{instructions}\n{role_prompt}" if instructions else role_prompt
            )
        prompt.add_child(system, "instructions", instructions)
        prompt.add_child(system, "runtime", self._runtime_context())
        return prompt.to_xml()

    @staticmethod
    def _runtime_context() -> str:
        return runtime_context_text(cwd=Path.cwd())

    def _load_prompt(self, name: str) -> str:
        return self._prompt_loader.render(name)
