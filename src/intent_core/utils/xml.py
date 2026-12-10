"""
Minimal XML formatting utilities (no escaping).
"""

from xml.etree.ElementTree import Element


def format_xml(root: Element) -> str:
    """Render XML tags without escaping."""
    lines: list[str] = []

    def render(elem: Element, indent: int) -> None:
        pad = "  " * indent
        children = list(elem)
        text = (elem.text or "").strip()
        if not children and not text:
            lines.append(f"{pad}<{elem.tag}></{elem.tag}>")
            return

        lines.append(f"{pad}<{elem.tag}>")
        if text:
            lines.append(f"{pad}  {text}")
        for child in children:
            render(child, indent + 1)
        lines.append(f"{pad}</{elem.tag}>")

    render(root, 0)
    return "\n".join(lines)
