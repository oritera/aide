"""Browser lifecycle management toolset."""

import asyncio
import json
import logging
import subprocess
import sys

log = logging.getLogger(__name__)

from mtp.core.docgen import tool, toolset
from . import (
    _state, _ok, _err,
    _get_page, _resolve_page_id,
    _ensure_browser, _ensure_playwright_async,
    _attach_page_listeners, _attach_context_listeners,
    _next_page_id, _clear_state,
)


@toolset("browser")
class Manage:
    """Manage browser lifecycle."""

    @tool
    async def start(self, headed: bool = False) -> str:
        """Start browser (headless by default, headed=True for visible window).

        Args:
            headed: Launch visible browser window.
        """
        if _state["browser"] is not None:
            if headed and _state["headless"]:
                # Restart with headed mode
                try:
                    await _state["browser"].close()
                    if _state["playwright"] is not None:
                        await _state["playwright"].stop()
                except Exception as e:
                    log.debug("Browser close failed during restart: %s", e)
                finally:
                    _clear_state()
            else:
                return _ok("Browser already running")

        _state["headless"] = not headed
        try:
            async_playwright = _ensure_playwright_async()
        except ImportError as e:
            return _err(str(e))
        try:
            pw = await async_playwright().start()
            pw_browser = await pw.chromium.launch(headless=_state["headless"])
            context = await pw_browser.new_context()
            _attach_context_listeners(context)
            _state["playwright"] = pw
            _state["browser"] = pw_browser
            _state["context"] = context
            msg = "Browser started (visible window)" if not _state["headless"] else "Browser started"
            return _ok(msg)
        except Exception as e:
            return _err(f"Browser start failed: {e!s}")

    @tool
    async def stop(self) -> str:
        """Stop browser and release resources."""
        if _state["browser"] is None:
            return _ok("Browser not running")
        try:
            await _state["browser"].close()
            if _state["playwright"] is not None:
                await _state["playwright"].stop()
        except Exception as e:
            return _err(f"Browser stop failed: {e!s}")
        finally:
            _clear_state()
        return _ok("Browser stopped")

    @tool
    async def close_tab(self, page_id: str = "") -> str:
        """Close a browser tab.

        Args:
            page_id: The page_id to close (default: current tab).
        """
        page_id = _resolve_page_id(page_id)
        page = _get_page(page_id)
        if not page:
            return _err(f"Page '{page_id}' not found")
        try:
            await page.close()
            del _state["pages"][page_id]
            for key in ("refs", "refs_frame", "console_logs", "network_requests",
                        "pending_dialogs", "pending_file_choosers"):
                _state[key].pop(page_id, None)
            if _state.get("current_page_id") == page_id:
                remaining = list(_state["pages"].keys())
                _state["current_page_id"] = remaining[0] if remaining else None
            return _ok(f"Closed page '{page_id}'")
        except Exception as e:
            return _err(f"Close failed: {e!s}")

    @tool
    async def tabs(self, action: str = "list", index: int = -1) -> str:
        """List/new/close/select browser tabs.

        Args:
            action: 'list', 'new', 'close', or 'select'.
            index: Tab index for close/select (zero-based).
        """
        action = (action or "").strip().lower()
        if not action:
            return _err("action required (list, new, close, select)")

        pages = _state["pages"]
        page_ids = list(pages.keys())

        if action == "list":
            return json.dumps(
                {"ok": True, "tabs": page_ids, "count": len(page_ids)},
                ensure_ascii=False, indent=2,
            )

        if action == "new":
            if not _state["context"]:
                if not await _ensure_browser():
                    return _err("Browser not started")
            try:
                page = await _state["context"].new_page()
                new_id = _next_page_id()
                _state["refs"][new_id] = {}
                _state["console_logs"][new_id] = []
                _state["network_requests"][new_id] = []
                _state["pending_dialogs"][new_id] = []
                _state["pending_file_choosers"][new_id] = []
                _attach_page_listeners(page, new_id)
                _state["pages"][new_id] = page
                _state["current_page_id"] = new_id
                return json.dumps(
                    {"ok": True, "page_id": new_id, "tabs": list(_state["pages"].keys())},
                    ensure_ascii=False, indent=2,
                )
            except Exception as e:
                return _err(f"New tab failed: {e!s}")

        if action == "close":
            target_id = page_ids[index] if 0 <= index < len(page_ids) else _resolve_page_id("default")
            return await self.close_tab(target_id)

        if action == "select":
            if 0 <= index < len(page_ids):
                target_id = page_ids[index]
            else:
                return _err(f"Invalid tab index: {index}")
            _state["current_page_id"] = target_id
            return _ok(f"Switched to {target_id}", page_id=target_id)

        return _err(f"Unknown tab action: {action}")

    @tool
    async def resize(self, width: int = 1280, height: int = 720) -> str:
        """Resize browser viewport.

        Args:
            width: Viewport width in pixels.
            height: Viewport height in pixels.
        """
        if width <= 0 or height <= 0:
            return _err("width and height must be positive")
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            await page.set_viewport_size({"width": width, "height": height})
            return _ok(f"Resized to {width}x{height}")
        except Exception as e:
            return _err(f"Resize failed: {e!s}")

    @tool
    async def wait_for(
        self,
        time: float = 0,
        text: str = "",
        text_gone: str = "",
    ) -> str:
        """Wait for text appearance, disappearance, or fixed time.

        Args:
            time: Seconds to wait.
            text: Wait until this text appears on page.
            text_gone: Wait until this text disappears from page.
        """
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            if time and time > 0:
                await asyncio.sleep(time)
            text = (text or "").strip()
            text_gone = (text_gone or "").strip()
            if text:
                await page.get_by_text(text).wait_for(state="visible", timeout=30000)
            if text_gone:
                await page.get_by_text(text_gone).wait_for(state="hidden", timeout=30000)
            return _ok("Wait completed")
        except Exception as e:
            return _err(f"Wait failed: {e!s}")

    @tool
    async def save_pdf(self, path: str = "page.pdf") -> str:
        """Export current page as PDF.

        Args:
            path: File path for PDF output.
        """
        path = (path or "page.pdf").strip() or "page.pdf"
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            await page.pdf(path=path)
            return _ok(f"PDF saved to {path}", path=path)
        except Exception as e:
            return _err(f"PDF failed: {e!s}")

    @tool
    def install(self) -> str:
        """Install Playwright browser binaries."""
        try:
            subprocess.run(
                [sys.executable, "-m", "playwright", "install"],
                check=True, capture_output=True, text=True, timeout=120,
            )
            return _ok("Playwright browsers installed")
        except Exception as e:
            return _err(f"Install failed: {e!s}")
