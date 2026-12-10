"""Browser navigation toolset."""

from mtp.core.docgen import tool, toolset
from . import (
    _state, _ok, _err, _get_page, _resolve_page_id,
    _ensure_browser, _attach_page_listeners,
)


@toolset("browser")
class Navigate:
    """Navigate browser pages."""

    @tool
    async def go(self, url: str = "") -> str:
        """Navigate current page to a URL.

        Args:
            url: The URL to navigate to.
        """
        url = (url or "").strip()
        if not url:
            return _err("url required for go")
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            # Auto-start browser and open page if not running
            if not await _ensure_browser():
                return _err("Browser not started. Call start() first.")
            try:
                page = await _state["context"].new_page()
                from . import _next_page_id
                new_id = _next_page_id()
                _state["refs"][new_id] = {}
                _state["console_logs"][new_id] = []
                _state["network_requests"][new_id] = []
                _state["pending_dialogs"][new_id] = []
                _state["pending_file_choosers"][new_id] = []
                _attach_page_listeners(page, new_id)
                _state["pages"][new_id] = page
                _state["current_page_id"] = new_id
                page_id = new_id
            except Exception as e:
                return _err(f"Failed to create page: {e!s}")
        try:
            await page.goto(url)
            _state["current_page_id"] = page_id
            return _ok(f"Navigated to {url}", url=page.url)
        except Exception as e:
            return _err(f"Navigate failed: {e!s}")

    @tool
    async def back(self) -> str:
        """Go back to the previous page."""
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            await page.go_back()
            return _ok("Navigated back", url=page.url)
        except Exception as e:
            return _err(f"Navigate back failed: {e!s}")
