"""
Intent docstring parser for intent-lang.
"""

from __future__ import annotations

import inspect
import re
from typing import NamedTuple, Optional, List, Set


class IntentDoc(NamedTuple):
    """IntentLang standard doc structure."""

    prompt: str
    rule: Optional[str]
    guardrail: Optional[str]
    fallback: Optional[str]
    examples: List[str]
    produces: Set[str] = set()


class IntentDocParser:
    """Safe parser based on inspect.cleandoc."""

    _SECTION_MAP = {
        "rule": "rule",
        "rules": "rule",
        "constraint": "rule",
        "constraints": "rule",
        "guardrail": "guardrail",
        "guardrails": "guardrail",
        "fallback": "fallback",
        "recovery": "fallback",
        "example": "examples",
        "examples": "examples",
        "deliverable": "facts",
        "deliverables": "facts",
        "fact": "facts",
        "facts": "facts",
        "goal": "facts",
        "goals": "facts",
    }

    _HEADER_RE = re.compile(
        r"^(?P<header>" + "|".join(_SECTION_MAP.keys()) + r"):\s*$",
        re.MULTILINE | re.IGNORECASE,
    )

    @classmethod
    def parse(cls, text: str | None) -> IntentDoc:
        if not text:
            return IntentDoc("", None, None, None, [], set())

        text = inspect.cleandoc(text)
        matches = list(cls._HEADER_RE.finditer(text))
        if not matches:
            return IntentDoc(text.strip(), None, None, None, [], set())

        prompt = text[:matches[0].start()].strip()
        chunks = {
            "rule": [],
            "guardrail": [],
            "fallback": [],
            "examples": [],
            "facts": [],
        }

        for index, match in enumerate(matches):
            header = match.group("header").lower()
            key = cls._SECTION_MAP[header]

            start = match.end()
            end = matches[index + 1].start() if index < len(matches) - 1 else len(text)
            content = inspect.cleandoc(text[start:end])
            if content:
                # For facts, split by lines and strip bullets
                if key == "facts":
                    facts = [
                        line.lstrip("-*• ").strip()
                        for line in content.splitlines()
                        if line.strip()
                    ]
                    chunks[key].extend(facts)
                else:
                    chunks[key].append(content)

        return IntentDoc(
            prompt=prompt,
            rule="\n\n".join(chunks["rule"]) or None,
            guardrail="\n\n".join(chunks["guardrail"]) or None,
            fallback="\n\n".join(chunks["fallback"]) or None,
            examples=chunks["examples"],
            produces=set(chunks["facts"]),
        )
