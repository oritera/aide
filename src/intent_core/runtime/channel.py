"""Thread-safe async channel for cross-thread communication.

Provides a channel primitive where ``put()`` is callable from any thread
(non-blocking) and ``get()`` properly suspends an asyncio coroutine without
occupying an executor thread.  Internally uses the same notification
mechanism as *janus* (``call_soon_threadsafe`` via the event-loop self-pipe)
but is **not** bound to a single event loop — each waiting coroutine carries
its own ``(Future, loop)`` reference.

Typical usage::

    channel: ThreadSafeChannel[str] = ThreadSafeChannel()

    # Any thread:
    channel.put("hello")

    # Async consumer:
    msg = await channel.get()
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from typing import Generic, TypeVar

__all__ = [
    "ThreadSafeChannel",
    "ChannelClosed",
    "ChannelFull",
]

T = TypeVar("T")


class ChannelClosed(Exception):
    """Raised when operating on a closed channel."""


class ChannelFull(Exception):
    """Raised when a bounded channel's buffer is full."""


class ThreadSafeChannel(Generic[T]):
    """Thread-safe single-consumer async channel.

    * ``put()`` — non-blocking, callable from **any** thread.
      If a coroutine is waiting in ``get()``, the item is delivered directly
      via ``call_soon_threadsafe``; otherwise it is buffered in a ``deque``.
    * ``get()`` — suspends the calling coroutine (via ``asyncio.Future``)
      until an item is available.  No executor thread is occupied.
    * ``close()`` — thread-safe.  Wakes all waiting ``get()`` callers with
      :class:`ChannelClosed`.

    The internal ``threading.Lock`` is held only for pointer-level operations
    (microsecond scale) and never during I/O.
    """

    __slots__ = ("_lock", "_buffer", "_maxsize", "_waiters", "_closed")

    def __init__(self, maxsize: int = 0) -> None:
        self._lock = threading.Lock()
        self._buffer: deque[T] = deque()
        self._maxsize = maxsize  # 0 = unlimited
        self._waiters: deque[tuple[asyncio.Future[T], asyncio.AbstractEventLoop]] = (
            deque()
        )
        self._closed = False

    # ── Producer API (any thread) ─────────────────────────────────────

    def put(self, item: T) -> None:
        """Enqueue *item*.  Thread-safe and non-blocking.

        If a coroutine is suspended in :meth:`get`, the item is delivered
        directly (fast-path).  Otherwise it is appended to the internal
        buffer.

        Raises:
            ChannelClosed: The channel has been closed.
            ChannelFull: The buffer has reached *maxsize* (bounded mode).
        """
        with self._lock:
            if self._closed:
                raise ChannelClosed("channel is closed")

            # Fast-path: deliver directly to a waiting consumer.
            while self._waiters:
                future, loop = self._waiters.popleft()
                if future.done():
                    continue  # waiter was cancelled
                # Schedule result delivery on the waiter's event loop.
                loop.call_soon_threadsafe(future.set_result, item)
                return

            # Slow-path: buffer the item.
            if 0 < self._maxsize <= len(self._buffer):
                raise ChannelFull("channel buffer is full")
            self._buffer.append(item)

    # ── Consumer API (event-loop coroutines) ──────────────────────────

    async def get(self) -> T:
        """Return the next item, suspending until one is available.

        Raises:
            ChannelClosed: The channel was closed while waiting.
        """
        with self._lock:
            # Immediate return if data is already buffered.
            if self._buffer:
                return self._buffer.popleft()
            if self._closed:
                raise ChannelClosed("channel is closed")

            # Register as a waiter.
            loop = asyncio.get_running_loop()
            future: asyncio.Future[T] = loop.create_future()
            self._waiters.append((future, loop))

        # Await *outside* the lock so ``put()`` is never blocked.
        return await future

    def try_get(self) -> T | None:
        """Non-blocking get.  Returns ``None`` when the buffer is empty."""
        with self._lock:
            if self._buffer:
                return self._buffer.popleft()
            return None

    # ── Lifecycle ─────────────────────────────────────────────────────

    def close(self) -> None:
        """Close the channel, waking all pending :meth:`get` callers.

        Thread-safe.  Idempotent.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
            while self._waiters:
                future, loop = self._waiters.popleft()
                if not future.done():
                    loop.call_soon_threadsafe(
                        future.set_exception,
                        ChannelClosed("channel closed"),
                    )

    # ── Introspection ─────────────────────────────────────────────────

    @property
    def closed(self) -> bool:
        return self._closed

    def __len__(self) -> int:
        """Number of items currently buffered."""
        with self._lock:
            return len(self._buffer)

    def __repr__(self) -> str:
        return (
            f"ThreadSafeChannel(buffered={len(self)}, "
            f"waiters={len(self._waiters)}, closed={self.closed})"
        )
