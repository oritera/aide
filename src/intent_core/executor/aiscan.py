"""Run the AIScan executor over protobuf AOP Envelope JSONL."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

from google.protobuf.json_format import MessageToJson
from pydantic import BaseModel

from intent_core.aop import (
    chat_pb2,
    content_pb2,
    parse_json_envelope,
    protocol_pb2,
    unwrap_core,
    wrap,
)
from intent_core.models.types import OutputSchema

from .aop_consumer import AOPConsumer
from .base import Executor

if TYPE_CHECKING:
    from intent_core.models.agent import AgentResponse
    from intent_core.runtime.event import EventBus
    from intent_core.runtime.oracle_function import OracleRuntimeDeps
    from mtp.infra.registry import Registry


class AiscanExecutor(Executor):
    """One process, generated AOP requests, and generated AOP events."""

    DEFAULT_MODEL = ""

    def __init__(
        self,
        model: str | None = None,
        event_bus: "EventBus | None" = None,
        *,
        workspace: Path | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
    ):
        super().__init__(model, event_bus)
        self.model_name = model or ""
        self._api_key = api_key
        self._base_url = base_url
        self.bind_workspace(workspace)

    def clone(self) -> "AiscanExecutor":
        clone = AiscanExecutor(
            model=self.model_name,
            event_bus=self.event_bus,
            api_key=self._api_key,
            base_url=self._base_url,
        )
        self._copy_runtime_bindings_to(clone)
        return clone

    def _build_cmd(self) -> list[str]:
        cmd = ["aiscan", "agent", "--transport", "stdio"]
        if self.model_name:
            cmd.extend(["--model", self.model_name])
        if self._base_url:
            cmd.extend(["--base-url", self._base_url])
        return cmd

    @staticmethod
    def _build_input(
        turn_id: str,
        prompt: str,
        system: str | None,
        schema: OutputSchema | None,
        session_id: str | None,
    ) -> bytes:
        logical_session = session_id or turn_id
        text = AiscanExecutor._build_prompt(prompt, system, schema)
        open_frame = wrap(
            f"open:{logical_session}",
            protocol_pb2.ProtocolMessage(
                open_session_request=chat_pb2.OpenSessionRequest(
                    session_id=logical_session
                ),
            ),
        )
        run_frame = wrap(
            turn_id,
            protocol_pb2.ProtocolMessage(
                run_turn_request=chat_pb2.RunTurnRequest(
                    session_id=logical_session,
                    turn_id=turn_id,
                    input=content_pb2.Message(
                        id=f"{turn_id}:input",
                        role="user",
                        content=[
                            content_pb2.Content(text=content_pb2.TextContent(text=text))
                        ],
                    ),
                ),
            ),
        )
        lines = [
            MessageToJson(open_frame, preserving_proto_field_name=False, indent=None),
            MessageToJson(run_frame, preserving_proto_field_name=False, indent=None),
        ]
        return ("\n".join(lines) + "\n").encode()

    async def run(
        self,
        prompt: str,
        *,
        schema: OutputSchema | None = None,
        system: str | None = None,
        deps: "OracleRuntimeDeps | None" = None,
        registry: "Registry | None" = None,
        allow_tools: bool = True,
        session_id: str | None = None,
    ) -> "AgentResponse":
        turn_id = self._make_turn_id()
        consumer = AOPConsumer(self.event_bus)

        self._publish_turn_start(turn_id, "aiscan", prompt, system)
        cmd = self._build_cmd()
        env = self._executor_env()
        if self._api_key:
            env["AISCAN_API_KEY"] = self._api_key

        proc: asyncio.subprocess.Process | None = None
        stderr_task: asyncio.Task[bytes] | None = None
        try:
            proc = await self._spawn_process(cmd, env)

            assert proc.stdin is not None
            assert proc.stdout is not None
            assert proc.stderr is not None
            stderr_task = asyncio.create_task(self._drain_stderr(proc.stderr))
            try:
                proc.stdin.write(
                    self._build_input(turn_id, prompt, system, schema, session_id)
                )
                await proc.stdin.drain()
            finally:
                proc.stdin.close()
                await proc.stdin.wait_closed()

            completed = False
            protocol_errors: list[str] = []
            async for raw_line in proc.stdout:
                if not raw_line.strip():
                    continue
                try:
                    envelope = parse_json_envelope(raw_line)
                    message = unwrap_core(envelope)
                except Exception as exc:
                    raise RuntimeError(
                        "aiscan emitted invalid AOP Envelope JSON stdout"
                    ) from exc
                payload = message.WhichOneof("message")
                if payload == "event":
                    consumer.handle(message.event)
                    if (
                        message.event.WhichOneof("payload") == "turn_ended"
                        and message.event.turn_id == turn_id
                    ):
                        completed = True
                elif (
                    payload == "run_turn_response"
                    and message.run_turn_response.HasField("rejected")
                ):
                    protocol_errors.append(message.run_turn_response.rejected.message)
                elif payload == "protocol_error":
                    protocol_errors.append(message.protocol_error.message)

            await proc.wait()
            stderr = await stderr_task
            errors = list(dict.fromkeys([*consumer.errors, *protocol_errors]))
            if errors:
                raise RuntimeError(f"aiscan failed: {'; '.join(errors)}")
            if proc.returncode:
                raise RuntimeError(
                    f"aiscan failed (rc={proc.returncode}): "
                    f"{stderr.decode('utf-8', errors='replace').strip()}"
                )

            if not completed:
                raise RuntimeError("aiscan completed without a turn_ended event")

            completed_text = consumer.final_text
            output: object = completed_text
            model_schema = self._model_schema(schema)
            if model_schema is not None:
                output = model_schema.model_validate_json(completed_text)

            self._publish_turn_complete(
                turn_id, "aiscan", consumer.count, consumer.usage
            )
            return self._build_agent_response(output, completed_text, consumer.usage)
        except BaseException:
            if proc is not None and proc.returncode is None:
                await self._stop_process(proc)
            if stderr_task is not None:
                await stderr_task
            raise

    @staticmethod
    async def _stop_process(proc: asyncio.subprocess.Process) -> None:
        if os.name == "nt":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()

    async def _spawn_process(
        self,
        cmd: list[str],
        env: dict[str, str],
    ) -> asyncio.subprocess.Process:
        cwd = str(self.workspace) if self.workspace is not None else None
        if os.name == "nt":
            return await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=cwd,
                limit=4 * 1024 * 1024,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        return await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=cwd,
            limit=4 * 1024 * 1024,
            start_new_session=True,
        )

    @staticmethod
    def _build_prompt(
        prompt: str, system: str | None, schema: OutputSchema | None
    ) -> str:
        parts: list[str] = []
        if system:
            parts.append(f"<system-instructions>\n{system}\n</system-instructions>")
        model_schema = AiscanExecutor._model_schema(schema)
        if model_schema is not None:
            encoded_schema = json.dumps(
                model_schema.model_json_schema(),
                ensure_ascii=False,
                separators=(",", ":"),
            )
            parts.append(
                "<output-schema>\n"
                "Return only one JSON value that validates against this JSON Schema. "
                "Do not use Markdown fences or add explanatory text.\n"
                f"{encoded_schema}\n"
                "</output-schema>"
            )
        parts.append(prompt)
        return "\n\n".join(parts)

    @staticmethod
    def _model_schema(schema: OutputSchema | None) -> type[BaseModel] | None:
        if schema is None or schema is str:
            return None
        if not issubclass(schema, BaseModel):
            raise TypeError("aiscan output schema must be a Pydantic model or str")
        return cast(type[BaseModel], schema)

    @staticmethod
    async def _drain_stderr(
        stream: asyncio.StreamReader,
        *,
        limit: int = 64 * 1024,
    ) -> bytes:
        tail = bytearray()
        while chunk := await stream.read(8192):
            tail.extend(chunk)
            if len(tail) > limit:
                del tail[:-limit]
        return bytes(tail)
