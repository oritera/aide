"""
Prompt builders for XML.
"""

from __future__ import annotations

from typing import Iterable
from xml.etree.ElementTree import Element, SubElement

from intent_core.utils import format_xml
from intent_core.models.types import RuntimeMap
from pydantic import BaseModel, Field


class Prompt:
    """Simple XML prompt builder."""

    def __init__(self) -> None:
        self._root = Element("prompt")

    @property
    def root(self) -> Element:
        return self._root

    def add(self, tag: str, text: str) -> None:
        elem = SubElement(self._root, tag)
        elem.text = text

    def add_optional(self, tag: str, text: str | None) -> None:
        if text:
            self.add(tag, text)

    def add_lines(self, tag: str, lines: Iterable[str], default: str | None = None) -> None:
        text = "\n".join(line for line in lines if line is not None)
        if not text:
            if default is None:
                return
            text = default
        self.add(tag, text)

    def add_group(self, tag: str) -> Element:
        return SubElement(self._root, tag)

    def add_child(self, parent: Element, tag: str, text: str | None = None) -> Element:
        elem = SubElement(parent, tag)
        if text is not None:
            elem.text = text
        return elem


    def to_xml(self) -> str:
        return format_xml(self._root)


class IntentPrompt(BaseModel):
    """Structured intent prompt model."""

    node_name: str = Field(..., description="Readable node name for the current step.")
    goal: str = Field(..., description="Primary goal description for the node.")
    rule: str | None = Field(default=None, description="Operational rules and constraints.")
    guardrail: str | None = Field(default=None, description="Safety or behavior guardrails that must not be violated.")
    fallback: str | None = Field(default=None, description="Fallback strategy when normal execution fails.")
    user_intent: str | None = Field(default=None, description="End-user natural language intent.")
    context: list[str] = Field(default_factory=list, description="Runtime context keys available in heap.")
    input_models: dict[str, str] = Field(default_factory=dict, description="Input parameter names mapped to model names.")
    output_models: dict[str, str] = Field(default_factory=dict, description="Output parameter names mapped to model names.")
    input_codes: dict[str, str] = Field(default_factory=dict, description="Model code snippets for input types.")
    output_codes: dict[str, str] = Field(default_factory=dict, description="Model code snippets for output types.")
    input_data: RuntimeMap = Field(default_factory=dict, description="Actual input data values from heap.")
    input_hint: str | None = Field(default=None, description="Additional intent for constructing input parameters.")
    examples: list[str] = Field(default_factory=list, description="Input/output examples for the node.")
    history: list[str] = Field(default_factory=list, description="Recent successful execution history for the node.")
    dialectics: list[str] = Field(default_factory=list, description="Evaluation reasoning or dialectics notes.")
    branches: list[str] = Field(default_factory=list, description="Branching rules for routing decisions.")
    def to_xml(self) -> str:
        prompt = Prompt()
        prompt.add("node-name", self.node_name)
        if self.goal:
            prompt.add("goal", self.goal)
        if self.rule:
            prompt.add("rules", self.rule)
        if self.guardrail:
            prompt.add("guardrail", self.guardrail)
        if self.fallback:
            prompt.add("fallback", self.fallback)
        prompt.add_optional("user-intent", self.user_intent)
        if self.context:
            prompt.add_lines("context", [f"- {item}" for item in self.context])
        if self.input_models:
            lines = []
            if self.input_hint:
                lines.append(f"Intent: {self.input_hint}")
                lines.append("Build inputs that satisfy the parameter models.")
            lines.extend(self._render_io(self.input_models, self.input_codes, self.input_data))
            prompt.add_lines("input", lines)
        if self.output_models:
            prompt.add_lines("output", self._render_io(self.output_models, self.output_codes))
        if self.examples:
            prompt.add_lines("examples", [f"- {item}" for item in self.examples])
        if self.history:
            prompt.add_lines("history", self.history)
        if self.dialectics:
            prompt.add_lines("dialectics", self.dialectics)
        if self.branches:
            prompt.add_lines("branches", self.branches)
        return prompt.to_xml()

    @staticmethod
    def _render_io(
        mapping: dict[str, str],
        codes: dict[str, str],
        data: RuntimeMap | None = None,
    ) -> list[str]:
        import json
        lines: list[str] = ["Models:"]
        for key, model_name in mapping.items():
            lines.append(f"- {key}: {model_name}")
            # Include actual data value if available
            if data and key in data:
                value = data[key]
                if isinstance(value, BaseModel):
                    value = value.model_dump()
                try:
                    json_str = json.dumps(value, ensure_ascii=False, indent=2)
                    lines.append(f"Current value of {key}:")
                    lines.append(json_str)
                except (TypeError, ValueError):
                    lines.append(f"Current value of {key}: {value}")
            code = codes.get(model_name)
            if code:
                lines.append(f"Model code for {model_name}:")
                lines.append(code)
        return lines

