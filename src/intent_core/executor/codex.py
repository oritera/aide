"""Codex CLI executor implementation.

Runs ``codex exec --full-auto --json`` as a subprocess, converts JSONL
events to AOP format, and publishes through the shared AOPConsumer.

Requires the ``codex`` CLI to be installed and available in PATH.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from .base import Executor
from .aop_consumer import AOPConsumer
from intent_core.aop import AOPEmitter
from .mcp_registry import registry_signature
from intent_core.models.types import OutputSchema

if TYPE_CHECKING:
    from intent_core.models.agent import AgentResponse
    from intent_core.runtime.event import EventBus
    from intent_core.runtime.oracle_function import OracleRuntimeDeps
    from mtp.infra.registry import Registry

log = logging.getLogger(__name__)

DEFAULT_CODEX_MODEL = "gpt-5.4"


def _extract_tool_output(item: dict) -> object:
    output = item.get("output")
    if output is None:
        output = item.get("result", "")
    if isinstance(output, dict):
        structured = output.get("structured_content")
        if structured is not None:
            return structured
        content = output.get("content")
        if isinstance(content, list):
            text_parts = [
                block.get("text", "")
                for block in content
                if isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            ]
            if text_parts:
                return "\n".join(text_parts)
    return output


# ── Codex → AOP conversion ─────────────────────────────────────

def _codex_event_to_aop(event: dict, emitter: AOPEmitter) -> list[object]:
    """Convert a single Codex JSONL event to generated AOP events."""
    etype = event.get("type", "")

    if etype == "item.started":
        item = event.get("item", {})
        item_type = item.get("type", "")
        if item_type in ("command_execution", "function_call", "mcp_server_call", "mcp_tool_call"):
            if item_type == "command_execution":
                tool_name = "shell"
                args: object = {"command": item.get("command", "")}
            else:
                tool_name = item.get("name", item.get("tool", "mcp_tool"))
                raw_args = item.get("arguments", item.get("args", {}))
                if isinstance(raw_args, str):
                    args = json.loads(raw_args)
                else:
                    args = raw_args
                if not isinstance(args, dict):
                    raise ValueError(f"codex tool arguments must be a JSON object: {args!r}")
            return [emitter.tool_call(str(item.get("id", "")), str(tool_name), args)]

    elif etype == "item.completed":
        item = event.get("item", {})
        item_type = item.get("type", "")

        if item_type == "agent_message":
            text = item.get("text", "")
            if text:
                return [emitter.message(str(text))]

        elif item_type == "command_execution":
            output = item.get("aggregated_output", "")
            exit_code = item.get("exit_code")
            content = output
            if exit_code is not None and exit_code != 0:
                content = f"{output}\n[exit_code={exit_code}]"
            return [emitter.tool_result(str(item.get("id", "")), "shell", content, bool(exit_code))]

        elif item_type in ("function_call", "mcp_server_call", "mcp_tool_call"):
            tool_name = item.get("name", item.get("tool", "mcp_tool"))
            output = _extract_tool_output(item)
            return [emitter.tool_result(str(item.get("id", "")), str(tool_name), output or "")]

    elif etype == "turn.completed":
        data = event.get("usage", {})
        inp = int(data.get("input_tokens", 0))
        out = int(data.get("output_tokens", 0))
        cached = int(data.get("cached_input_tokens", 0))
        usage: dict = {
            "input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
        }
        if cached:
            usage["cache_read_tokens"] = cached
        return [emitter.usage(usage)]

    elif etype == "error":
        return [emitter.error(str(event.get("message", "codex error")))]

    elif etype == "turn.failed":
        return [emitter.error(str(event.get("error", {}).get("message", "codex turn failed")))]

    return []


class CodexExecutor(Executor):
    """Executor that shells out to the Codex CLI."""

    DEFAULT_MODEL = DEFAULT_CODEX_MODEL
    DEFAULT_SANDBOX = "danger-full-access"

    def __init__(
        self,
        model: str | None = DEFAULT_CODEX_MODEL,
        event_bus: "EventBus | None" = None,
        *,
        reasoning_effort: str | None = None,
        sandbox: str | None = DEFAULT_SANDBOX,
        cwd: str | None = None,
        ephemeral: bool = True,
        extra_args: list[str] | None = None,
        infra_paths: list[Path] | None = None,
        workspace: Path | None = None,
        mcp_url: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
    ):
        super().__init__(model, event_bus)
        self.model_name = model
        self.reasoning_effort = reasoning_effort
        self.sandbox = sandbox
        self.cwd = cwd
        self.ephemeral = ephemeral
        self.extra_args = list(extra_args or [])
        self.infra_paths: list[Path] = list(infra_paths or [])
        self.mcp_registry_urls: dict[str, str] = {}
        self._api_key = api_key
        self._base_url = base_url
        self._provider_env_key = "AIDE_CODEX_API_KEY"
        self.bind_workspace(workspace)
        self.mcp_url = mcp_url

    def clone(self) -> "CodexExecutor":
        clone = CodexExecutor(
            model=self.model_name, event_bus=self.event_bus,
            reasoning_effort=self.reasoning_effort, sandbox=self.sandbox,
            cwd=self.cwd, ephemeral=self.ephemeral,
            extra_args=list(self.extra_args), infra_paths=list(self.infra_paths),
            api_key=self._api_key, base_url=self._base_url,
        )
        clone.mcp_registry_urls = dict(self.mcp_registry_urls)
        return self._copy_runtime_bindings_to(clone)

    def clone_for_template(self, *, template: str | None, infra_paths: Sequence[Path]) -> "CodexExecutor":
        _ = template
        target = list(infra_paths)
        if target == self.infra_paths:
            return self
        clone = self.clone()
        clone.infra_paths = target
        return clone

    # ── Command building (preserved from original) ────────────────

    def _live_registry_mcp_config_args(self, registry: "Registry") -> tuple[list[str], list[Path]] | None:
        if not self.mcp_registry_urls:
            return None
        url = self.mcp_registry_urls.get(registry_signature(registry))
        if not url:
            return None
        return ["-c", f"mcp_servers.mtp.url={json.dumps(url)}"], []

    def _mcp_config_args(self, *, registry: "Registry | None" = None, mcp_url: str | None = None) -> tuple[list[str], list[Path]]:
        if registry is not None:
            live = self._live_registry_mcp_config_args(registry)
            if live is not None:
                return live
        effective_mcp_url = mcp_url or self.mcp_url
        if effective_mcp_url:
            return ["-c", f"mcp_servers.mtp.url={json.dumps(effective_mcp_url)}"], []
        if self.workspace is not None:
            raise RuntimeError(f"No MCP server bound for workspace {self.workspace}.")
        return [], []

    def _build_cmd(
        self, prompt: str, system: str | None, schema: OutputSchema | None = None,
        *, registry: "Registry | None" = None, mcp_url: str | None = None, allow_tools: bool = True,
    ) -> tuple[list[str], str, list[Path]]:
        cmd = ["codex", "exec", "--json", "--dangerously-bypass-approvals-and-sandbox"]
        cleanup_paths: list[Path] = []
        if self.ephemeral:
            cmd.append("--ephemeral")
        if self.model_name:
            cmd.extend(["-m", self.model_name])
        if self.reasoning_effort:
            cmd.extend(["-c", f"model_reasoning_effort={json.dumps(self.reasoning_effort)}"])
        if self.sandbox:
            cmd.extend(["-s", self.sandbox])
        if self.cwd:
            cmd.extend(["-C", self.cwd])
        if self._base_url:
            provider_id = "aide_provider"
            env_key = "AIDE_CODEX_API_KEY"
            self._provider_env_key = env_key
            cmd.extend([
                "-c", f'model_provider="{provider_id}"',
                "-c", f'model_providers.{provider_id}.name="aide"',
                "-c", f'model_providers.{provider_id}.base_url={json.dumps(self._base_url)}',
                "-c", f'model_providers.{provider_id}.wire_api="responses"',
                "-c", f'model_providers.{provider_id}.supports_websockets=false',
                "-c", f'model_providers.{provider_id}.env_key="{env_key}"',
            ])
        if allow_tools:
            mcp_args, mcp_cleanup = self._mcp_config_args(registry=registry, mcp_url=mcp_url)
            cmd.extend(mcp_args)
            cleanup_paths.extend(mcp_cleanup)
        cmd.extend(self.extra_args)
        stdin_text = f"<system-instructions>\n{system}\n</system-instructions>\n\n{prompt}" if system else prompt
        return cmd, stdin_text, cleanup_paths

    # ── Execution (AOP-based) ─────────────────────────────────────

    async def run(
        self, prompt: str, *,
        schema: OutputSchema | None = None,
        system: str | None = None,
        deps: "OracleRuntimeDeps | None" = None,
        registry: "Registry | None" = None,
        allow_tools: bool = True,
        session_id: str | None = None,
    ) -> "AgentResponse":
        turn_id = self._make_turn_id()
        agent_name = self.__class__.__name__
        owns_session = session_id is None
        aop_session_id = session_id or uuid4().hex
        consumer = AOPConsumer(self.event_bus)
        emitter = AOPEmitter(aop_session_id, agent_name, turn_id, self.event_bus)
        started = emitter.session_started(self.model_name or "")
        if started is not None:
            consumer.handle(started)
        consumer.handle(emitter.turn_started())
        consumer.handle(emitter.message(prompt, role="user", message_id=f"{turn_id}:input"))

        self._publish_turn_start(turn_id, agent_name, prompt, system)
        cmd, stdin_text, cleanup_paths = self._build_cmd(
            prompt, system, schema,
            registry=registry,
            mcp_url=deps.mcp_url if deps is not None else None,
            allow_tools=allow_tools,
        )
        log.info("CodexExecutor: running %s", " ".join(cmd[:6]))

        exe = self._resolve_exe(cmd[0])
        cmd[0] = exe

        try:
            env = self._executor_env()
            if self._base_url and self._api_key:
                env[self._provider_env_key] = self._api_key
            elif self._api_key:
                env["OPENAI_API_KEY"] = self._api_key

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.PIPE,
                env=env, limit=4 * 1024 * 1024,
            )

            assert proc.stdin is not None
            try:
                proc.stdin.write(stdin_text.encode("utf-8"))
                await proc.stdin.drain()
            except BrokenPipeError:
                log.debug("CodexExecutor: stdin pipe broke — process likely exited early")
            finally:
                try:
                    proc.stdin.close()
                    await proc.stdin.wait_closed()
                except BrokenPipeError:
                    pass

            error_message: str | None = None
            assert proc.stdout is not None
            async for raw_line in proc.stdout:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue

                for aop_ev in _codex_event_to_aop(event, emitter):
                    if aop_ev.WhichOneof("payload") == "error":
                        error_message = aop_ev.error.message or "codex error"
                    consumer.handle(aop_ev)

            stderr_bytes = await proc.stderr.read() if proc.stderr else b""
            await proc.wait()

            if error_message:
                log.warning("CodexExecutor: %s", error_message)

            if proc.returncode and proc.returncode != 0 and not consumer.text_parts:
                stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"codex exec failed (rc={proc.returncode}): {error_message or stderr_text}")

            reason = "error" if error_message else "completed"
            consumer.handle(emitter.turn_ended(reason, error_message or ""))
            if owns_session:
                ended = emitter.session_ended(reason)
                if ended is not None:
                    consumer.handle(ended)

            self._publish_turn_complete(turn_id, agent_name, consumer.count, consumer.usage)
            return self._build_agent_response(consumer.final_text, consumer.final_text, consumer.usage)
        finally:
            for path in cleanup_paths:
                path.unlink(missing_ok=True)

    @staticmethod
    def _resolve_exe(name: str) -> str:
        if sys.platform == "win32":
            resolved = shutil.which(name)
            if resolved:
                return resolved
        return name
