"""Desktop screenshot toolset."""

import json
import os
import platform
import subprocess
import tempfile
import time

from mtp.core.docgen import tool, toolset


def _result(ok: bool, **kwargs) -> str:
    return json.dumps({"ok": ok, **kwargs}, ensure_ascii=False, indent=2)


def _ok(message: str, **extra) -> str:
    return _result(True, message=message, **extra)


def _err(error: str) -> str:
    return _result(False, error=error)


@toolset("screen")
class Screen:
    """Desktop screen capture."""

    @tool(name="desktop_screenshot")
    def screenshot(self, path: str = "", capture_window: bool = False) -> str:
        """Capture desktop screenshot (all monitors).

        Uses the mss library for cross-platform full-screen capture.
        On macOS with capture_window=True, uses screencapture for window selection.

        Args:
            path: File path to save screenshot. Auto-generated if empty.
            capture_window: macOS only: click a window to capture just that window.
        """
        path = (path or "").strip()
        if not path:
            path = os.path.join(
                tempfile.gettempdir(),
                f"desktop_screenshot_{int(time.time())}.png",
            )
        if not path.lower().endswith(".png"):
            path = path.rstrip("/\\") + ".png"

        system = platform.system()

        # macOS: optional window selection
        if system == "Darwin" and capture_window:
            return self._capture_macos_screencapture(path)

        # Full-screen on all platforms via mss
        return self._capture_mss(path)

    @staticmethod
    def _capture_mss(path: str) -> str:
        try:
            import mss
        except ImportError:
            return _err(
                "Desktop screenshot requires the 'mss' package. "
                "Install with: pip install mss"
            )
        try:
            with mss.mss() as sct:
                sct.shot(mon=0, output=path)
            if not os.path.isfile(path):
                return _err("mss reported success but file was not created")
            return _ok(f"Desktop screenshot saved to {path}", path=os.path.abspath(path))
        except Exception as e:
            return _err(f"Desktop screenshot (mss) failed: {e!s}")

    @staticmethod
    def _capture_macos_screencapture(path: str) -> str:
        cmd = ["screencapture", "-x", "-w", path]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=30, check=False,
            )
            if result.returncode != 0:
                stderr = (result.stderr or "").strip() or "Unknown error"
                return _err(f"screencapture failed: {stderr}")
            if not os.path.isfile(path):
                return _err("screencapture reported success but file was not created")
            return _ok(f"Desktop screenshot saved to {path}", path=os.path.abspath(path))
        except subprocess.TimeoutExpired:
            return _err("screencapture timed out")
        except Exception as e:
            return _err(f"Desktop screenshot failed: {e!s}")
