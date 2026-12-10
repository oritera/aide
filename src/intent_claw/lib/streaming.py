from __future__ import annotations

import asyncio

from starlette.responses import StreamingResponse
from starlette.types import Receive


class DisconnectSafeStreamingResponse(StreamingResponse):
    """Treat disconnect-side cancellation as a normal client close.

    On older ASGI spec versions Starlette runs a separate task that waits for
    ``http.disconnect`` while the response body streams. Under Uvicorn on
    Windows, client disconnects can surface as ``asyncio.CancelledError``
    instead. Swallow that cancellation so SSE endpoints do not log it as an
    application error.
    """

    async def listen_for_disconnect(self, receive: Receive) -> None:
        try:
            await super().listen_for_disconnect(receive)
        except asyncio.CancelledError:
            return
