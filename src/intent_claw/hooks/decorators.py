"""@hookable decorator — declarative hook dispatch for async methods."""

from __future__ import annotations

import functools
import inspect
from typing import Any, Callable

from intent_claw.models.hooks import HookAction, HookEvent, HookResult


def hookable(
    *,
    before: HookEvent | None = None,
    after: HookEvent | None = None,
    payload: Callable[..., dict],
    modify: dict[str, str] | None = None,
    after_payload: Callable[..., dict] | None = None,
    hooks_attr: str = "hooks",
):
    """Parameterized decorator that auto-dispatches before/after hooks.

    - ``payload``: ``(self, *args, **kwargs) -> dict`` builds the before payload.
    - ``modify``: ``{hook_data_key: param_name}`` maps hook data to kwargs.
    - ``after_payload``: ``(result, self, *args, **kwargs) -> dict`` builds after payload.
    """

    def decorator(fn: Callable) -> Callable:
        sig = inspect.signature(fn)
        param_names = [p for p in sig.parameters if p != "self"]

        @functools.wraps(fn)
        async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            # Bind args to param names for modify mapping
            bound = dict(zip(param_names, args))
            bound.update(kwargs)

            hooks = getattr(self, hooks_attr, None)

            # --- before ---
            if before is not None and hooks is not None:
                bp = payload(self, **bound)
                hr: HookResult = await hooks.dispatch(before, bp)
                if hr.action == HookAction.BLOCK:
                    return f"Blocked: {hr.reason}"
                if hr.action == HookAction.MODIFY and modify:
                    for data_key, param_name in modify.items():
                        if data_key in hr.data:
                            bound[param_name] = hr.data[data_key]

            # --- call original ---
            result = await fn(self, **bound)

            # --- after ---
            if after is not None and hooks is not None and after_payload is not None:
                ap = after_payload(result, self, **bound)
                await hooks.dispatch(after, ap)

            return result

        return wrapper
    return decorator
