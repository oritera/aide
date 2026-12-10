"""HookDispatcher — dispatches events to registered hook handlers."""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Callable

from intent_claw.models.hooks import (
    MODIFYING_EVENTS, HookAction, HookEntry, HookEvent, HookResult,
)
from intent_core.models.types import RuntimeMap

log = logging.getLogger(__name__)


class HookDispatcher:
    def __init__(self) -> None:
        self._handlers: dict[HookEvent, list[HookEntry]] = {}

    def register(self, entry: HookEntry) -> None:
        for ev in entry.events:
            self._handlers.setdefault(ev, []).append(entry)

    def on(self, *events: HookEvent) -> Callable:
        """Register a Python function as a hook handler."""
        def decorator(fn: Callable) -> Callable:
            entry = HookEntry(
                name=fn.__name__,
                events=list(events),
                func=fn,
            )
            self.register(entry)
            return fn
        return decorator

    async def dispatch(self, event: HookEvent, payload: RuntimeMap) -> HookResult:
        """Dispatch with common envelope: handlers receive { hook_event_name, ...payload }."""
        handlers = self._handlers.get(event, [])
        if not handlers:
            return HookResult()

        effective: RuntimeMap = {"hook_event_name": event.value, **payload}
        if event in MODIFYING_EVENTS:
            return await self._dispatch_sequential(handlers, event, effective)
        return await self._dispatch_parallel(handlers, event, effective)

    async def _dispatch_sequential(
        self, handlers: list[HookEntry], event: HookEvent, payload: RuntimeMap,
    ) -> HookResult:
        last_modify = HookResult()
        for entry in handlers:
            result = await self._run_one(entry, event, payload)
            if result.action == HookAction.BLOCK:
                return result
            if result.action == HookAction.MODIFY:
                last_modify = result
                payload = {**payload, **result.data}
        return last_modify

    async def _dispatch_parallel(
        self, handlers: list[HookEntry], event: HookEvent, payload: RuntimeMap,
    ) -> HookResult:
        await asyncio.gather(
            *(self._run_one(entry, event, payload) for entry in handlers),
            return_exceptions=True,
        )
        return HookResult()

    async def _run_one(
        self, entry: HookEntry, event: HookEvent, payload: RuntimeMap,
    ) -> HookResult:
        try:
            ret = entry.func(event.value, payload)
            if inspect.isawaitable(ret):
                ret = await ret
            return self._normalize(ret)
        except Exception as e:
            log.warning("Hook '%s' error: %s", entry.name, e)
            return HookResult()

    @staticmethod
    def _normalize(ret: object) -> HookResult:
        """Normalize a Python hook return value to HookResult."""
        if ret is None:
            return HookResult()
        if isinstance(ret, HookResult):
            return ret
        if isinstance(ret, dict):
            return HookResult(action=HookAction.MODIFY, data=ret)
        return HookResult()

    def make_exec_hook(self) -> "Callable[[str, RuntimeMap], RuntimeMap | None]":
        """Create an async callback for MTP Instance.exec_hook (async-first)."""
        async def _hook(event: str, payload: RuntimeMap) -> RuntimeMap | None:
            ev = HookEvent(event)
            result = await self.dispatch(ev, payload)
            if result.action == HookAction.BLOCK:
                return {"action": "block", "reason": result.reason}
            if result.action == HookAction.MODIFY:
                return result.data
            return None
        return _hook
