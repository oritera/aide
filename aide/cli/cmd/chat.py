"""Chat command — interactive and one-shot chat modes."""

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from intent_claw.models.execution import ExecutionRequest

if TYPE_CHECKING:
    from intent_core.executor.base import Executor


def chat_command(
    workspace: str,
    executor: str,
    *,
    intent: bool = False,
    session: str | None = None,
    jsonl: str | None = None,
    message: str | None = None,
    message_file: str | None = None,
    output: str | None = None,
) -> None:
    if intent:
        asyncio.run(_intent_loop(executor))
        return

    from aide.cli.cmd._workspace import auto_detect_workspace

    workspace = auto_detect_workspace(workspace)

    # One-shot mode: --message or --message-file provided
    if message is not None or message_file is not None:
        asyncio.run(
            _chat_oneshot(
                workspace,
                executor,
                message=message,
                message_file=message_file,
                output=output,
                session=session,
                jsonl=jsonl,
            )
        )
    else:
        asyncio.run(
            _chat_loop(workspace, executor_name=executor, session=session, jsonl=jsonl)
        )


def _normalize_cli_session(session: str | None) -> tuple[str, str | None]:
    """Return the CLI thread key and optional conversation id to resume from."""
    if not session:
        return "cli", None
    if ":" in session:
        _, thread_key = session.split(":", 1)
        return thread_key or "cli", session
    return session, f"cli:{session}"


def _resume_metadata(*, session: str | None = None, jsonl: str | None = None) -> dict:
    metadata: dict = {"sender_id": "user"}
    if session:
        metadata["resume_from_session"] = session
    if jsonl:
        metadata["resume_from_jsonl"] = jsonl
    return metadata


async def _chat_loop(
    workspace_str: str,
    executor_name: str = "",
    *,
    executor: "Executor | None" = None,
    session: str | None = None,
    jsonl: str | None = None,
) -> None:
    from aide.cli.cmd._bootstrap import SingleWorkspaceRuntime
    from intent_core.models.event import ClawOutboundEvent, OutboundKind
    from intent_claw.channels.cli import CLIChannel

    runtime = SingleWorkspaceRuntime.bootstrap(
        workspace_str,
        executor=executor,
        executor_name=executor_name or None,
    )
    ctx = await runtime.start()
    gateway = ctx.gateway
    cli_channel = CLIChannel()

    ws = Path(ctx.data_root)
    config_root = ctx.config_root

    print(f"aide claw v0.1.0 | workspace: {ws}")
    if config_root and config_root != ws:
        print(f"  config: {config_root}")
    print("Type /new to start fresh, /quit to exit.\n")

    first_turn = session is not None or jsonl is not None
    active_session_id, resume_session_id = _normalize_cli_session(session)
    pending_final: asyncio.Future[str] | None = None
    waiting_session_id: str | None = None
    saw_outbound = False

    async def _on_outbound(event: ClawOutboundEvent) -> None:
        nonlocal pending_final, saw_outbound
        if event.channel != "cli" or event.session_id != waiting_session_id:
            return
        saw_outbound = True
        await cli_channel.send(event)
        if (
            event.kind == OutboundKind.FINAL
            and pending_final is not None
            and not pending_final.done()
        ):
            pending_final.set_result(event.content)

    ctx.event_bus.subscribe(ClawOutboundEvent, _on_outbound)

    try:
        while True:
            try:
                user_input = input("You> ").strip()
            except EOFError:
                break
            if not user_input:
                continue
            if user_input in ("/quit", "/exit"):
                break
            waiting_session_id = active_session_id
            pending_final = asyncio.get_running_loop().create_future()
            saw_outbound = False
            if first_turn:
                response = await gateway.deliver(
                    ExecutionRequest(
                        source="cli",
                        channel="cli",
                        session_id=active_session_id,
                        content=user_input,
                        publish_outbound=True,
                        metadata=_resume_metadata(
                            session=resume_session_id, jsonl=jsonl
                        ),
                    ),
                    workspace=ctx.workspace_name,
                )
                first_turn = False
            else:
                response = await gateway.deliver(
                    ExecutionRequest(
                        source="cli",
                        channel="cli",
                        session_id=active_session_id,
                        content=user_input,
                        publish_outbound=True,
                    ),
                    workspace=ctx.workspace_name,
                )
            try:
                await asyncio.wait_for(asyncio.shield(pending_final), timeout=1.0)
            except asyncio.TimeoutError:
                if not saw_outbound and response is not None:
                    print(f"\nAssistant> {response}\n")
            finally:
                pending_final = None
                waiting_session_id = None
    except KeyboardInterrupt:
        pass
    finally:
        ctx.event_bus.unsubscribe(ClawOutboundEvent, _on_outbound)
        await runtime.shutdown()
        print("\nGoodbye.")


async def _chat_oneshot(
    workspace_str: str,
    executor_name: str = "",
    *,
    message: str | None = None,
    message_file: str | None = None,
    output: str | None = None,
    session: str | None = None,
    jsonl: str | None = None,
) -> None:
    """Non-interactive one-shot mode: process a single message and exit."""
    from aide.cli.cmd._bootstrap import SingleWorkspaceRuntime

    # Resolve message content
    if message_file is not None:
        msg = Path(message_file).read_text(encoding="utf-8").strip()
    else:
        msg = (message or "").strip()

    if not msg:
        print("Error: empty message (--message or --message-file required)")
        raise typer.Exit(1)

    runtime = SingleWorkspaceRuntime.bootstrap(
        workspace_str,
        executor_name=executor_name or None,
    )
    ctx = await runtime.start()
    active_session_id, resume_session_id = _normalize_cli_session(session)

    try:
        if session is not None or jsonl is not None:
            response = await ctx.gateway.deliver(
                ExecutionRequest(
                    source="cli",
                    channel="cli",
                    session_id=active_session_id,
                    content=msg,
                    metadata=_resume_metadata(session=resume_session_id, jsonl=jsonl),
                ),
                workspace=ctx.workspace_name,
            )
        else:
            response = await ctx.gateway.deliver(
                ExecutionRequest(
                    source="cli",
                    channel="cli",
                    session_id="cli",
                    content=msg,
                ),
                workspace=ctx.workspace_name,
            )

        if output:
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_text(response, encoding="utf-8")
        else:
            print(response)
    finally:
        await runtime.shutdown()


async def _intent_loop(executor: str) -> None:
    """Interactive REPL for intent-lang goal-driven execution."""
    from intent_core import EventBus, IntentContext, config_manager

    try:
        from intent_lang import Intent, State, configure
        from intent_lang.runtime import get_runtime
    except ImportError:
        raise SystemExit(
            "intent-lang DSL is not installed. "
            "Install it with: pip install -e '.[experimental]'"
        )
    from intent_core.executor.factory import create_executor_from_config

    config = config_manager.reload()
    event_bus = EventBus()
    executor_name = executor or None
    if executor_name == "pydantic":
        executor_name = None
    agent = create_executor_from_config(
        config,
        executor_name=executor_name,
        event_bus=event_bus,
    )

    print("aide intent-lang REPL | Type /quit to exit.\n")

    try:
        while True:
            try:
                prompt = input("Intent> ").strip()
            except EOFError:
                break
            if not prompt:
                continue
            if prompt in ("/quit", "/exit"):
                break

            configure(
                agent=agent,
                event_bus=event_bus,
                name="intent",
                context=IntentContext(user_intent=prompt),
            )
            runtime = get_runtime()
            try:
                goal = State(intent=prompt)
                state = State(data={"user_input": prompt})
                step = 0
                while (goal - state).facts:
                    missing = sorted((goal - state).facts)
                    target = missing[0]
                    state = Intent(
                        intent=f"Goal: {prompt}\nSub-task: {target}\nRemaining: {missing}",
                        id=f"step_{step}",
                        produces=set(),
                        rule=f"Return dict: '{target}' = True, plus artifacts.",
                    )(state)
                    step += 1
                    if not state.ok:
                        break
                runtime.complete_execution(
                    success=state.ok,
                    error_message=state.error if not state.ok else None,
                )
                status = "OK" if state.ok else f"FAILED: {state.error}"
                print(f"\n[Result] {status}\n")
            except Exception as exc:
                try:
                    runtime.complete_execution(success=False, error_message=str(exc))
                except Exception:
                    pass
                print(f"\n[Error] {exc}\n")
    except KeyboardInterrupt:
        pass
    finally:
        print("\nGoodbye.")
