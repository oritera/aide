"""Shared async/sync bridge for application runtime code.

Delegates to ``mtp.core.aio`` which maintains a single background daemon
event loop.  This module re-exports the canonical bridge so that callers
within ``intent_core`` / ``intent_claw`` do not need a direct ``mtp``
import.

Historical note: this module previously maintained its own anyio
BlockingPortal that *rejected* calls from an active event loop.  That
design caused deadlocks and ``SyncAsyncBridgeError`` crashes whenever
sync-to-async bridging was attempted from pattern execution or sandbox
code.  The unified ``mtp.core.aio`` implementation handles all contexts
safely by routing coroutines to a background loop.
"""

from __future__ import annotations

from mtp.core.aio import is_async_callable, run_in_threadpool, run_sync

__all__ = [
    "run_sync",
    "run_in_threadpool",
    "is_async_callable",
    "SyncAsyncBridgeError",
]


class SyncAsyncBridgeError(RuntimeError):
    """Retained for backward compatibility — no longer raised by run_sync."""
