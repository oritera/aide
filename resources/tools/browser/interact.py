"""Browser interaction toolset."""

import asyncio

from mtp.core.docgen import tool, toolset
from . import (
    _state, _ok, _err, _parse_json_param,
    _get_page, _get_refs, _get_root, _get_locator_by_ref,
    _resolve_page_id,
)


@toolset("browser")
class Interact:
    """Interact with browser page elements."""

    @tool
    async def click(
        self,
        ref: str = "",
        selector: str = "",
        wait: int = 0,
        double_click: bool = False,
        button: str = "left",
        modifiers: str = "",
        frame_selector: str = "",
    ) -> str:
        """Click element by ref (from snapshot) or CSS selector.

        Args:
            ref: Element ref from snapshot output (e.g. 'e1').
            selector: CSS selector (fallback if ref not provided).
            wait: Milliseconds to wait before clicking.
            double_click: Whether to double-click.
            button: Mouse button: 'left', 'right', or 'middle'.
            modifiers: JSON array of modifier keys, e.g. '["Shift","Control"]'.
            frame_selector: iframe selector if operating inside an iframe.
        """
        ref = (ref or "").strip()
        selector = (selector or "").strip()
        if not ref and not selector:
            return _err("ref or selector required for click")
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            if wait > 0:
                await asyncio.sleep(wait / 1000.0)
            mods = _parse_json_param(modifiers, [])
            if not isinstance(mods, list):
                mods = []
            kwargs = {"button": button if button in ("left", "right", "middle") else "left"}
            if mods:
                kwargs["modifiers"] = [
                    m for m in mods
                    if m in ("Alt", "Control", "ControlOrMeta", "Meta", "Shift")
                ]
            if ref:
                locator = _get_locator_by_ref(page, page_id, ref, frame_selector)
                if locator is None:
                    return _err(f"Unknown ref: {ref}")
                if double_click:
                    await locator.dblclick(**kwargs)
                else:
                    await locator.click(**kwargs)
            else:
                root = _get_root(page, page_id, frame_selector)
                locator = root.locator(selector).first
                if double_click:
                    await locator.dblclick(**kwargs)
                else:
                    await locator.click(**kwargs)
            return _ok(f"Clicked {ref or selector}")
        except Exception as e:
            return _err(f"Click failed: {e!s}")

    @tool
    async def type(
        self,
        ref: str = "",
        selector: str = "",
        text: str = "",
        submit: bool = False,
        slowly: bool = False,
        frame_selector: str = "",
    ) -> str:
        """Type text into element.

        Args:
            ref: Element ref from snapshot.
            selector: CSS selector (fallback).
            text: Text to type.
            submit: Press Enter after typing.
            slowly: Type character by character.
            frame_selector: iframe selector.
        """
        ref = (ref or "").strip()
        selector = (selector or "").strip()
        if not ref and not selector:
            return _err("ref or selector required for type")
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            if ref:
                locator = _get_locator_by_ref(page, page_id, ref, frame_selector)
                if locator is None:
                    return _err(f"Unknown ref: {ref}")
                if slowly:
                    await locator.press_sequentially(text or "")
                else:
                    await locator.fill(text or "")
                if submit:
                    await locator.press("Enter")
            else:
                root = _get_root(page, page_id, frame_selector)
                loc = root.locator(selector).first
                if slowly:
                    await loc.press_sequentially(text or "")
                else:
                    await loc.fill(text or "")
                if submit:
                    await loc.press("Enter")
            return _ok(f"Typed into {ref or selector}")
        except Exception as e:
            return _err(f"Type failed: {e!s}")

    @tool
    async def hover(
        self,
        ref: str = "",
        selector: str = "",
        frame_selector: str = "",
    ) -> str:
        """Hover over element.

        Args:
            ref: Element ref from snapshot.
            selector: CSS selector (fallback).
            frame_selector: iframe selector.
        """
        ref = (ref or "").strip()
        selector = (selector or "").strip()
        if not ref and not selector:
            return _err("ref or selector required for hover")
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            if ref:
                locator = _get_locator_by_ref(page, page_id, ref, frame_selector)
                if locator is None:
                    return _err(f"Unknown ref: {ref}")
            else:
                root = _get_root(page, page_id, frame_selector)
                locator = root.locator(selector).first
            await locator.hover()
            return _ok(f"Hovered {ref or selector}")
        except Exception as e:
            return _err(f"Hover failed: {e!s}")

    @tool
    async def drag(
        self,
        start_ref: str = "",
        end_ref: str = "",
        start_selector: str = "",
        end_selector: str = "",
        frame_selector: str = "",
    ) -> str:
        """Drag from one element to another.

        Args:
            start_ref: Drag start element ref.
            end_ref: Drag end element ref.
            start_selector: Drag start CSS selector.
            end_selector: Drag end CSS selector.
            frame_selector: iframe selector.
        """
        start_ref = (start_ref or "").strip()
        end_ref = (end_ref or "").strip()
        start_selector = (start_selector or "").strip()
        end_selector = (end_selector or "").strip()
        use_refs = bool(start_ref and end_ref)
        use_selectors = bool(start_selector and end_selector)
        if not use_refs and not use_selectors:
            return _err("drag needs (start_ref, end_ref) or (start_selector, end_selector)")
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            if use_refs:
                start_locator = _get_locator_by_ref(page, page_id, start_ref, frame_selector)
                end_locator = _get_locator_by_ref(page, page_id, end_ref, frame_selector)
                if start_locator is None or end_locator is None:
                    return _err("Unknown ref for drag")
            else:
                root = _get_root(page, page_id, frame_selector)
                start_locator = root.locator(start_selector).first
                end_locator = root.locator(end_selector).first
            await start_locator.drag_to(end_locator)
            return _ok("Drag completed")
        except Exception as e:
            return _err(f"Drag failed: {e!s}")

    @tool
    async def press_key(self, key: str = "") -> str:
        """Press keyboard key (e.g. Enter, Control+a).

        Args:
            key: Key name or combination.
        """
        key = (key or "").strip()
        if not key:
            return _err("key required for press_key")
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            await page.keyboard.press(key)
            return _ok(f"Pressed key {key}")
        except Exception as e:
            return _err(f"Press key failed: {e!s}")

    @tool
    async def select_option(
        self,
        ref: str = "",
        values: str = "",
        frame_selector: str = "",
    ) -> str:
        """Select dropdown option.

        Args:
            ref: Element ref from snapshot.
            values: JSON array of option values, or comma-separated values.
            frame_selector: iframe selector.
        """
        ref = (ref or "").strip()
        parsed_values = _parse_json_param(values, [])
        if not isinstance(parsed_values, list):
            parsed_values = [parsed_values] if parsed_values is not None else []
        if not ref:
            return _err("ref required for select_option")
        if not parsed_values:
            return _err("values required (JSON array or comma-separated)")
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        try:
            locator = _get_locator_by_ref(page, page_id, ref, frame_selector)
            if locator is None:
                return _err(f"Unknown ref: {ref}")
            await locator.select_option(value=parsed_values)
            return _ok(f"Selected {parsed_values}")
        except Exception as e:
            return _err(f"Select option failed: {e!s}")

    @tool
    async def fill_form(self, fields: str = "") -> str:
        """Fill multiple form fields.

        Args:
            fields: JSON array of objects with 'ref', 'value', and optional 'type'.
                    Example: '[{"ref":"e1","value":"hello"},{"ref":"e2","value":true,"type":"checkbox"}]'
        """
        parsed_fields = _parse_json_param(fields, [])
        if not isinstance(parsed_fields, list) or not parsed_fields:
            return _err("fields required (JSON array)")
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        refs = _get_refs(page_id)
        frame = _state["refs_frame"].get(page_id, "")
        try:
            for f in parsed_fields:
                ref = (f.get("ref") or "").strip()
                if not ref or ref not in refs:
                    continue
                locator = _get_locator_by_ref(page, page_id, ref, frame)
                if locator is None:
                    continue
                field_type = (f.get("type") or "textbox").lower()
                value = f.get("value")
                if field_type == "checkbox":
                    if isinstance(value, str):
                        value = value.strip().lower() in ("true", "1", "yes")
                    await locator.set_checked(bool(value))
                elif field_type == "radio":
                    await locator.set_checked(True)
                elif field_type == "combobox":
                    await locator.select_option(
                        label=value if isinstance(value, str) else None,
                        value=value,
                    )
                elif field_type == "slider":
                    await locator.fill(str(value))
                else:
                    await locator.fill(str(value) if value is not None else "")
            return _ok(f"Filled {len(parsed_fields)} field(s)")
        except Exception as e:
            return _err(f"Fill form failed: {e!s}")

    @tool
    async def upload_file(self, paths: str = "") -> str:
        """Upload files to pending file chooser.

        Args:
            paths: JSON array of file paths, or comma-separated paths.
        """
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        parsed_paths = _parse_json_param(paths, [])
        if not isinstance(parsed_paths, list):
            parsed_paths = []
        try:
            choosers = _state["pending_file_choosers"].get(page_id, [])
            if not choosers:
                return _err("No pending file chooser. Click upload button first.")
            chooser = choosers.pop(0)
            if parsed_paths:
                await chooser.set_files(parsed_paths)
                return _ok(f"Uploaded {len(parsed_paths)} file(s)")
            await chooser.set_files([])
            return _ok("File chooser cancelled")
        except Exception as e:
            return _err(f"File upload failed: {e!s}")

    @tool
    async def handle_dialog(self, accept: bool = True, prompt_text: str = "") -> str:
        """Accept or dismiss browser dialog.

        Args:
            accept: True to accept, False to dismiss.
            prompt_text: Input text for prompt dialogs.
        """
        page_id = _resolve_page_id("default")
        page = _get_page(page_id)
        if not page:
            return _err("No active page")
        dialogs = _state["pending_dialogs"].get(page_id, [])
        if not dialogs:
            return _err("No pending dialog")
        try:
            dialog = dialogs.pop(0)
            if accept:
                if prompt_text and hasattr(dialog, "accept"):
                    await dialog.accept(prompt_text)
                else:
                    await dialog.accept()
            else:
                await dialog.dismiss()
            return _ok("Dialog handled")
        except Exception as e:
            return _err(f"Handle dialog failed: {e!s}")
