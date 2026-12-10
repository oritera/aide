from __future__ import annotations

import pytest

from intent_core.runtime.state import flush_event_bus_safely


class _TimeoutBus:
    input_channel = None

    def create_input_channel(self, maxsize: int = 100):  # pragma: no cover - protocol stub
        raise NotImplementedError

    def subscribe(self, event_type, handler) -> None:  # pragma: no cover - protocol stub
        raise NotImplementedError

    def unsubscribe(self, event_type, handler) -> None:  # pragma: no cover - protocol stub
        raise NotImplementedError

    def subscribe_all(self, handler) -> None:  # pragma: no cover - protocol stub
        raise NotImplementedError

    def unsubscribe_all(self, handler) -> None:  # pragma: no cover - protocol stub
        raise NotImplementedError

    async def flush(self, timeout: float = 5.0, poll_interval: float = 0.01) -> None:
        raise TimeoutError("simulated timeout")


@pytest.mark.asyncio
async def test_flush_event_bus_safely_swallows_timeout() -> None:
    drained = await flush_event_bus_safely(_TimeoutBus(), context="unit-test")

    assert drained is False
