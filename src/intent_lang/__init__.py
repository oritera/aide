"""
Intent Lang - Python DSL for AI-native intent execution.

Core Concepts:
- Intent (∇): Force that transforms state toward a goal
- State (ϕ): Reality/Facts — current world or desired goal
- Logic: Operators for combining intents and states (*, |, -, %, ~)
"""

from intent_lang.decorators import intent, action, get_intent
from intent_lang.intent import Intent, decompose, explain
from intent_lang.runtime import Context, configure, get_runtime
from intent_lang.state import State
from intent_lang.flow import If, While, For

__all__ = [
    "Context",
    "configure",
    "get_runtime",
    "intent",
    "action",
    "get_intent",
    "decompose",
    "explain",
    "Intent",
    "State",
    "If",
    "While",
    "For",
]
