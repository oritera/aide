"""Browser inspection toolset."""

import json
import time

from mtp.core.docgen import tool, toolset
from . import (
    _state, _ok, _err,
    _get_page, _get_root, _get_locator_by_ref, _resolve_page_id,
)
from ._snapshot import build_role_snapshot_from_aria


@toolset("browser")
class Inspect:
    """Inspect browser page content."""

    @tool
    async def snapshot(self, filename: str = "") -> str:
        """Capture accessibility snapshot with element refs.

        Returns a tree of ARIA roles with [ref=eN] annotations for interactive
        elements. Use these refs with click(), type(), etc.

        Args:
            filename: Optional path to save snapshot text.
        """
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            locator = page.locator(":root")
            raw = await locator.aria_snapshot()
            raw_str = str(raw) if raw is not None else ""
            snapshot_text, refs = build_role_snapshot_from_aria(
                raw_str, interactive=False, compact=False,
            )
            _state["refs"][page_id] = refs
            _state["refs_frame"][page_id] = ""
            out = {
                "ok": True,
                "snapshot": snapshot_text,
                "refs": list(refs.keys()),
                "url": page.url,
            }
            if filename and filename.strip():
                with open(filename.strip(), "w", encoding="utf-8") as f:
                    f.write(snapshot_text)
                out["filename"] = filename.strip()
            return json.dumps(out, ensure_ascii=False, indent=2)
        except Exception as e:
            return _err(f"Snapshot failed: {e!s}")

    @tool
    async def screenshot(
        self,
        path: str = "",
        full_page: bool = False,
        ref: str = "",
    ) -> str:
        """Take page or element screenshot.

        Args:
            path: File path to save screenshot (default: auto-generated).
            full_page: Capture full scrollable page.
            ref: Element ref to screenshot (instead of whole page).
        """
        path = (path or "").strip()
        if not path:
            path = f"page-{int(time.time())}.png"
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            if ref and ref.strip():
                locator = _get_locator_by_ref(page, page_id, ref.strip())
                if locator is None:
                    return _err(f"Unknown ref: {ref}")
                await locator.screenshot(path=path, type="png")
            else:
                await page.screenshot(path=path, full_page=full_page, type="png")
            return _ok(f"Screenshot saved to {path}", path=path)
        except Exception as e:
            return _err(f"Screenshot failed: {e!s}")

    @tool
    async def evaluate(self, code: str = "", ref: str = "") -> str:
        """Evaluate JavaScript in page or on element.

        Args:
            code: JavaScript code to evaluate.
            ref: Optional element ref to evaluate on.
        """
        code = (code or "").strip()
        if not code:
            return _err("code required for evaluate")
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            if ref and ref.strip():
                locator = _get_locator_by_ref(page, page_id, ref.strip())
                if locator is None:
                    return _err(f"Unknown ref: {ref}")
                result = await locator.evaluate(code)
            else:
                if code.startswith("(") or code.startswith("function"):
                    result = await page.evaluate(code)
                else:
                    result = await page.evaluate(f"() => {{ return ({code}); }}")
            try:
                out = json.dumps({"ok": True, "result": result}, ensure_ascii=False, indent=2)
            except TypeError:
                out = json.dumps({"ok": True, "result": str(result)}, ensure_ascii=False, indent=2)
            return out
        except Exception as e:
            return _err(f"Evaluate failed: {e!s}")

    @tool
    async def console_messages(self, level: str = "info") -> str:
        """Get browser console messages.

        Args:
            level: Minimum log level filter: 'error', 'warning', 'info', or 'debug'.
        """
        level = (level or "info").strip().lower()
        order = ("error", "warning", "info", "debug")
        idx = order.index(level) if level in order else 2
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        logs = _state["console_logs"].get(page_id, [])
        filtered = [m for m in logs if order.index(m["level"]) <= idx] if level in order else logs
        lines = [f"[{m['level']}] {m['text']}" for m in filtered]
        text = "\n".join(lines)
        return json.dumps(
            {"ok": True, "messages": filtered, "text": text},
            ensure_ascii=False, indent=2,
        )

    @tool
    async def network_requests(self, include_static: bool = False) -> str:
        """Get captured network requests.

        Args:
            include_static: Include static resources (images, stylesheets, fonts).
        """
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        requests = _state["network_requests"].get(page_id, [])
        if not include_static:
            static = ("image", "stylesheet", "font", "media")
            requests = [r for r in requests if r.get("resourceType") not in static]
        lines = [
            f"{r.get('method', '')} {r.get('url', '')} {r.get('status', '')}"
            for r in requests
        ]
        text = "\n".join(lines)
        return json.dumps(
            {"ok": True, "requests": requests, "text": text},
            ensure_ascii=False, indent=2,
        )
