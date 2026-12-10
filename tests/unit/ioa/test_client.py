from __future__ import annotations

import httpx
import pytest

from intent_claw.ioa.client import IOAClient


@pytest.mark.asyncio
async def test_read_treats_null_response_as_empty_list() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"null")

    client = IOAClient(
        "http://ioa.test",
        node_id="node-1",
        transport=httpx.MockTransport(handler),
    )
    try:
        assert await client.read("space-1", all=True) == []
    finally:
        await client.close()
