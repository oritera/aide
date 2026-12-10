import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai import FunctionToolset

from intent_core.aop.event_pb2 import Event as AOPEvent
from intent_core.executor.pydantic import PydanticExecutor
from intent_core.models import (
    ConversationTurnCompleteEvent,
    ConversationTurnStartEvent,
    ModelRequestEvent,
    ModelResponseEvent,
    UserPromptPartEvent,
)


class EventCollector:
    def __init__(self):
        self.events: list[Any] = []

    def publish(self, event: Any):
        self.events.append(event)

    def of_type(self, cls):
        return [e for e in self.events if isinstance(e, cls)]


class _FakeRunResult:
    output = "Hello world"

    def usage(self):
        return SimpleNamespace(input_tokens=10, output_tokens=5, total_tokens=15)

    def new_messages(self):
        return [
            ModelRequest(parts=[UserPromptPart(content="Say hello")]),
            ModelResponse(
                parts=[TextPart(content="Hello world")],
                model_name="test-model",
            ),
        ]


@pytest.mark.asyncio
async def test_pydantic_executor_publishes_message_events_top_level():
    event_bus = EventCollector()
    model = MagicMock()
    model.model_name = "deepseek-v4-pro"
    executor = PydanticExecutor(model=model, event_bus=event_bus)

    with patch.object(executor, "_create_agent", return_value=MagicMock()):
        with patch.object(
            executor, "_run_agent", AsyncMock(return_value=_FakeRunResult())
        ):
            result = await executor.run("Say hello")

    assert result.message == "Hello world"
    assert event_bus.of_type(ConversationTurnStartEvent)
    assert event_bus.of_type(ConversationTurnCompleteEvent)
    assert event_bus.of_type(UserPromptPartEvent)

    request_events = event_bus.of_type(ModelRequestEvent)
    response_events = event_bus.of_type(ModelResponseEvent)
    assert len(request_events) == 1
    assert len(response_events) == 1

    turn_complete = event_bus.of_type(ConversationTurnCompleteEvent)[0]
    assert turn_complete.total_messages == 2
    session_started = next(
        event
        for event in event_bus.of_type(AOPEvent)
        if event.WhichOneof("payload") == "session_started"
    )
    assert session_started.session_started.model == "deepseek-v4-pro"


@pytest.mark.asyncio
async def test_pydantic_executor_passes_bound_runtime_preference_to_create_agent() -> (
    None
):
    executor = PydanticExecutor(model=MagicMock(), event_bus=None)
    deps = SimpleNamespace(
        instance=MagicMock(),
        history=None,
        user_messages=[],
        mcp_url="http://example.test/mcp",
        prefer_bound_runtime_tools=True,
    )

    with patch.object(
        executor, "_create_agent", return_value=MagicMock()
    ) as create_agent:
        with patch.object(
            executor, "_run_agent", AsyncMock(return_value=_FakeRunResult())
        ):
            await executor.run("Say hello", deps=deps)

    assert create_agent.call_args is not None
    assert create_agent.call_args.kwargs["prefer_bound_runtime_tools"] is True


def test_create_agent_prefers_bound_runtime_tools_over_mcp() -> None:
    executor = PydanticExecutor(model=MagicMock(), event_bus=None)
    captured: dict[str, Any] = {}

    class FakeMCPServer:
        def __init__(self, *, url: str) -> None:
            self.url = url

    def _fake_agent_ctor(**kwargs: Any) -> MagicMock:
        captured.update(kwargs)
        return MagicMock()

    fake_mcp_module = SimpleNamespace(MCPServerStreamableHTTP=FakeMCPServer)
    with patch.dict(sys.modules, {"pydantic_ai.mcp": fake_mcp_module}):
        with patch(
            "intent_core.executor.pydantic.PydanticAIAgent",
            side_effect=_fake_agent_ctor,
        ):
            executor._create_agent(
                schema=None,
                system=None,
                allow_tools=True,
                instance=MagicMock(),
                mcp_url="http://example.test/mcp",
                prefer_bound_runtime_tools=True,
            )

    toolsets = captured["toolsets"]
    assert len(toolsets) == 1
    assert isinstance(toolsets[0], FunctionToolset)


def test_create_agent_uses_bound_instance_tools_even_when_mcp_url_exists() -> None:
    executor = PydanticExecutor(model=MagicMock(), event_bus=None)
    captured: dict[str, Any] = {}

    class FakeMCPServer:
        def __init__(self, *, url: str) -> None:
            self.url = url

    def _fake_agent_ctor(**kwargs: Any) -> MagicMock:
        captured.update(kwargs)
        return MagicMock()

    fake_mcp_module = SimpleNamespace(MCPServerStreamableHTTP=FakeMCPServer)
    with patch.dict(sys.modules, {"pydantic_ai.mcp": fake_mcp_module}):
        with patch(
            "intent_core.executor.pydantic.PydanticAIAgent",
            side_effect=_fake_agent_ctor,
        ):
            executor._create_agent(
                schema=None,
                system=None,
                allow_tools=True,
                instance=MagicMock(),
                mcp_url="http://example.test/mcp",
                prefer_bound_runtime_tools=False,
            )

    toolsets = captured["toolsets"]
    assert len(toolsets) == 1
    assert isinstance(toolsets[0], FunctionToolset)
