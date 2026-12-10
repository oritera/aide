"""
Tests for user input direct injection into executor message_history,
bypassing the PromptCompiler.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from intent_core.runtime.oracle_function import OracleRuntimeDeps, OracleFunction
from intent_core.runtime.context import IntentContext
from intent_core.executor.pydantic import PydanticExecutor
from pydantic_ai.messages import ModelRequest, UserPromptPart

# ---------------------------------------------------------------------------
# 1. OracleRuntimeDeps.user_messages field
# ---------------------------------------------------------------------------


class TestOracleRuntimeDepsField:
    def test_user_messages_default_empty(self):
        """OracleRuntimeDeps should have an empty user_messages list by default."""
        instance = MagicMock()
        oracle = MagicMock()
        deps = OracleRuntimeDeps(instance=instance, oracle=oracle)
        assert deps.user_messages == []

    def test_user_messages_assignable(self):
        """user_messages should be assignable."""
        instance = MagicMock()
        oracle = MagicMock()
        deps = OracleRuntimeDeps(instance=instance, oracle=oracle)
        deps.user_messages = ["hello", "world"]
        assert deps.user_messages == ["hello", "world"]

    def test_reasoning_deps_preserve_session_id(self):
        instance = MagicMock()
        oracle = MagicMock()
        deps = OracleRuntimeDeps(instance=instance, oracle=oracle)
        deps.session_id = "task-session"

        assert deps.for_reasoning().session_id == "task-session"


@pytest.mark.asyncio
async def test_oracle_forwards_runtime_session_id_to_executor():
    executor = AsyncMock()
    executor.run.return_value = MagicMock()
    oracle = OracleFunction(executor)
    deps = OracleRuntimeDeps(instance=MagicMock(), oracle=oracle)
    deps.session_id = "task-session"

    await oracle.oracle(
        system_prompt=None,
        user_prompt="hello",
        deps=deps,
    )

    assert executor.run.await_args.kwargs["session_id"] == "task-session"


# ---------------------------------------------------------------------------
# 2. User input bypasses compiler (take_pending_inputs called before compile)
# ---------------------------------------------------------------------------


class TestUserInputBypassesCompiler:
    def test_take_pending_inputs_clears_context(self):
        """After take_pending_inputs, compiler's call should get empty list."""
        ctx = IntentContext()
        ctx.add_user_input("fix the bug")
        ctx.add_user_input("also add logging")

        # Simulate the intercept: first take drains all inputs
        injected = ctx.take_pending_inputs()
        assert injected == ["fix the bug", "also add logging"]

        # Compiler's subsequent call gets nothing
        compiler_inputs = ctx.take_pending_inputs()
        assert compiler_inputs == []

    @pytest.mark.asyncio
    async def test_no_user_input_tag_in_compiled_prompt(self):
        """When inputs are intercepted, compiled prompt has no <user-input>."""
        from intent_core.runtime.compiler import create_node_compiler
        from intent_core.prompting import PromptCompileContext
        from intent_core.models.node import Node, NodeType

        ctx = IntentContext()
        ctx.add_user_input("user says hello")

        # Intercept before compile (mimics _run_node logic)
        injected = ctx.take_pending_inputs()
        assert injected == ["user says hello"]

        compiler = create_node_compiler()
        node = Node(
            id="n1", name="test_node", type=NodeType.ACTION, prompt="do something"
        )

        prompt = await compiler.compile(
            PromptCompileContext(
                mode="user",
                node=node,
                edges=[],
                graph=None,
                intent_context=ctx,
            )
        )
        assert "<user-input>" not in prompt


# ---------------------------------------------------------------------------
# 3. PydanticExecutor injects user_messages into message_history
# ---------------------------------------------------------------------------


class TestExecutorUserMessageInjection:
    @pytest.mark.asyncio
    async def test_user_messages_become_model_requests(self):
        """user_messages on deps should appear as ModelRequest in message_history."""
        captured_history = {}

        original_run_stream_events = None

        class FakeAgent:
            async def run_stream_events(
                self, prompt, *, deps=None, message_history=None
            ):
                captured_history["value"] = message_history
                # Yield a minimal result event
                return
                yield  # make it an async generator

        # Patch _create_agent to return our fake
        executor = PydanticExecutor(model=MagicMock(), event_bus=None)

        fake_agent = FakeAgent()
        with patch.object(executor, "_create_agent", return_value=fake_agent):
            deps = MagicMock()
            deps.history = None
            deps.user_messages = ["hello from user", "second message"]

            try:
                await executor.run("system prompt", deps=deps)
            except (RuntimeError, StopIteration):
                pass  # "No result from agent" is expected

        history = captured_history.get("value")
        assert history is not None
        assert len(history) == 2

        for i, msg in enumerate(history):
            assert isinstance(msg, ModelRequest)
            assert len(msg.parts) == 1
            assert isinstance(msg.parts[0], UserPromptPart)

        assert history[0].parts[0].content == "hello from user"
        assert history[1].parts[0].content == "second message"

    @pytest.mark.asyncio
    async def test_no_user_messages_leaves_history_none(self):
        """When user_messages is empty, message_history stays None."""
        captured_history = {}

        class FakeAgent:
            async def run_stream_events(
                self, prompt, *, deps=None, message_history=None
            ):
                captured_history["value"] = message_history
                return
                yield

        executor = PydanticExecutor(model=MagicMock(), event_bus=None)

        with patch.object(executor, "_create_agent", return_value=FakeAgent()):
            deps = MagicMock()
            deps.history = None
            deps.user_messages = []

            try:
                await executor.run("prompt", deps=deps)
            except (RuntimeError, StopIteration):
                pass

        assert captured_history.get("value") is None

    @pytest.mark.asyncio
    async def test_user_messages_appended_to_existing_history(self):
        """user_messages should be appended after existing conversation history."""
        captured_history = {}

        class FakeAgent:
            async def run_stream_events(
                self, prompt, *, deps=None, message_history=None
            ):
                captured_history["value"] = message_history
                return
                yield

        executor = PydanticExecutor(model=MagicMock(), event_bus=None)

        # Create a fake existing history entry
        existing_msg = ModelRequest(parts=[UserPromptPart(content="old message")])

        with patch.object(executor, "_create_agent", return_value=FakeAgent()):
            with patch(
                "intent_core.tracing.history.events_to_pydantic_history",
                return_value=[existing_msg],
            ):
                deps = MagicMock()
                deps.history = [MagicMock()]  # non-empty triggers conversion
                deps.user_messages = ["new input"]

                try:
                    await executor.run("prompt", deps=deps)
                except (RuntimeError, StopIteration):
                    pass

        history = captured_history.get("value")
        assert history is not None
        assert len(history) == 2
        # First entry is the existing history
        assert history[0].parts[0].content == "old message"
        # Second entry is the injected user message
        assert history[1].parts[0].content == "new input"
