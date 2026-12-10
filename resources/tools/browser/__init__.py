"""Browser automation tools for the ``mtp/browser`` toolset."""

import json
import logging
from typing import Any

from mtp.core.docgen import namespace
from mtp.runtime import get_instance

namespace("mtp")

logger = logging.getLogger(__name__)


def _result(ok: bool, **kwargs) -> str:
    return json.dumps({"ok": ok, **kwargs}, ensure_ascii=False, indent=2)


def _ok(message: str, **extra) -> str:
    return _result(True, message=message, **extra)


def _err(error: str) -> str:
    return _result(False, error=error)


def _parse_json_param(value: str, default: Any = None):
    """Parse optional JSON string param (e.g. fields, paths, values)."""
    if not value or not isinstance(value, str):
        return default
    value = value.strip()
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        if "," in value:
            return [x.strip() for x in value.split(",")]
        return default


def _ensure_playwright_async():
    """Import async_playwright; raise ImportError with hint if missing."""
    try:
        from playwright.async_api import async_playwright
        return async_playwright
    except ImportError as exc:
        raise ImportError(
            "Playwright not installed. Install with: "
            "pip install playwright && python -m playwright install",
        ) from exc


class BrowserState(dict):
    """Browser state dict with async cleanup for Instance.aclose() auto-discovery."""

    async def aclose(self) -> None:
        browser = self.get("browser")
        playwright = self.get("playwright")
        try:
            if browser is not None:
                await browser.close()
        except Exception:
            logger.debug("Browser close failed during runtime cleanup", exc_info=True)
        try:
            if playwright is not None:
                await playwright.stop()
        except Exception:
            logger.debug("Playwright stop failed during runtime cleanup", exc_info=True)
        self.clear()
        self.update(_make_defaults())


def _make_defaults() -> dict[str, Any]:
    return {
        "playwright": None,
        "browser": None,
        "context": None,
        "pages": {},
        "refs": {},
        "refs_frame": {},
        "console_logs": {},
        "network_requests": {},
        "pending_dialogs": {},
        "pending_file_choosers": {},
        "headless": True,
        "current_page_id": None,
        "page_counter": 0,
    }


def _current_state() -> BrowserState:
    """Get or create browser state in the current Instance's shell namespace."""
    instance = get_instance()
    if instance is None:
        raise RuntimeError("No active MTP instance for browser tool state")
    ns = instance._shell.user_ns
    state = ns.get("browser_state")
    if not isinstance(state, BrowserState):
        state = BrowserState(_make_defaults())
        ns["browser_state"] = state
    return state


class _BrowserStateProxy:
    """Thin proxy that binds browser state to the current MTP instance."""

    def __getitem__(self, key: str) -> Any:
        return _current_state()[key]

    def __setitem__(self, key: str, value: Any) -> None:
        _current_state()[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return _current_state().get(key, default)


_state = _BrowserStateProxy()


def _get_page(page_id: str):
    """Return page for page_id or None if not found."""
    return _state["pages"].get(page_id)


def _get_refs(page_id: str) -> dict[str, dict]:
    """Return refs map for page_id (ref -> {role, name?, nth?})."""
    return _state["refs"].setdefault(page_id, {})


def _get_root(page, _page_id: str, frame_selector: str = ""):
    """Return page or frame for frame_selector."""
    if not (frame_selector and frame_selector.strip()):
        return page
    return page.frame_locator(frame_selector.strip())


def _get_locator_by_ref(page, page_id: str, ref: str, frame_selector: str = ""):
    """Resolve snapshot ref to locator."""
    refs = _get_refs(page_id)
    info = refs.get(ref)
    if not info:
        return None
    role = info.get("role", "generic")
    name = info.get("name")
    nth = info.get("nth", 0)
    root = _get_root(page, page_id, frame_selector)
    locator = root.get_by_role(role, name=name or None)
    if nth is not None and nth > 0:
        locator = locator.nth(nth)
    return locator


def _resolve_page_id(page_id: str) -> str:
    """Resolve 'default' to current active page_id."""
    page_id = (page_id or "default").strip() or "default"
    current = _state.get("current_page_id")
    pages = _state.get("pages") or {}
    if page_id == "default" and current and current in pages:
        page_id = current
    return page_id


def _attach_page_listeners(page, page_id: str) -> None:
    """Attach console and request listeners for a page."""
    logs = _state["console_logs"].setdefault(page_id, [])

    def on_console(msg):
        logs.append({"level": msg.type, "text": msg.text})

    page.on("console", on_console)
    requests_list = _state["network_requests"].setdefault(page_id, [])

    def on_request(req):
        requests_list.append({
            "url": req.url,
            "method": req.method,
            "resourceType": getattr(req, "resource_type", None),
        })

    def on_response(res):
        for request in requests_list:
            if request.get("url") == res.url and "status" not in request:
                request["status"] = res.status
                break

    page.on("request", on_request)
    page.on("response", on_response)
    dialogs = _state["pending_dialogs"].setdefault(page_id, [])

    def on_dialog(dialog):
        dialogs.append(dialog)

    page.on("dialog", on_dialog)
    choosers = _state["pending_file_choosers"].setdefault(page_id, [])

    def on_filechooser(chooser):
        choosers.append(chooser)

    page.on("filechooser", on_filechooser)


def _next_page_id() -> str:
    """Return a unique page_id (page_N)."""
    _state["page_counter"] = _state.get("page_counter", 0) + 1
    return f"page_{_state['page_counter']}"


def _attach_context_listeners(context) -> None:
    """Register new tabs opened by pages."""

    def on_page(page):
        new_id = _next_page_id()
        _state["refs"][new_id] = {}
        _state["console_logs"][new_id] = []
        _state["network_requests"][new_id] = []
        _state["pending_dialogs"][new_id] = []
        _state["pending_file_choosers"][new_id] = []
        _attach_page_listeners(page, new_id)
        _state["pages"][new_id] = page
        _state["current_page_id"] = new_id

    context.on("page", on_page)


async def _ensure_browser() -> bool:
    """Start browser if not running. Return True if ready."""
    if _state["browser"] is not None and _state["context"] is not None:
        return True
    try:
        async_playwright = _ensure_playwright_async()
        pw = await async_playwright().start()
        pw_browser = await pw.chromium.launch(headless=_state["headless"])
        context = await pw_browser.new_context()
        _attach_context_listeners(context)
        _state["playwright"] = pw
        _state["browser"] = pw_browser
        _state["context"] = context
        return True
    except Exception as e:
        logger.warning("Browser launch failed: %s", e)
        return False


def _clear_state() -> None:
    """Reset browser state for the current instance."""
    state = _current_state()
    state.clear()
    state.update(_make_defaults())


# Import toolsets to trigger registration
from . import navigate  # noqa: E402, F401
from . import interact  # noqa: E402, F401
from . import inspect   # noqa: E402, F401
from . import manage    # noqa: E402, F401
