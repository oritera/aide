"""
State - Local execution context for intent-lang.

Symbol: ϕ (Phi)
Represents the current state of the world as a set of facts.

Can serve as both current reality (ϕ_current) and desired goal (ϕ_target).
The difference ϕ_target - ϕ_current yields the deficiency — facts still missing.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING, Optional, Set, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator
from intent_core.models.types import MetadataMap, RuntimeMap

if TYPE_CHECKING:
    from intent_lang.intent import Intent


# Context variable for current state
_current_state: ContextVar[Optional[State]] = ContextVar("current_state", default=None)


class State(BaseModel):
    """
    State (ϕ) - Immutable snapshot of reality.

    State is a set of facts that describe the current world.
    Can represent both current reality (ϕ_current) and desired goal (ϕ_target).

    Usage:
        # Current reality
        state = State(facts={"ConfigFixed", "ServiceRunning"})

        # Goal as desired state
        goal = State(facts={"AllServicesHealthy", "ConfigFixed"})

        # Deficiency: what's missing (匮乏律)
        missing = goal - state  # State with only the missing facts

        # Check satisfaction
        state.satisfies(goal)  # True if goal.facts ⊆ state.facts

        # State fusion (合成)
        new_state = state + delta_state

    Operators:
        +  : State fusion (状态融合)
        -  : State difference (匮乏律) — ϕ_target - ϕ_current → Δϕ
        |  : Parallel merge (并行合并)
        in : Check if fact exists
    """

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")

    # Core: Set of facts (事实集合)
    facts: Set[str] = Field(default_factory=set)

    # Data payload (Context variables)
    data: RuntimeMap = Field(default_factory=dict)

    # Last execution result
    result: object | None = None

    # Error from last execution
    error: Optional[str] = None

    # Lightweight execution tracking (replaces HistoryEntry list)
    last_node_name: str = ""
    step_count: int = 0

    # Metadata
    metadata: MetadataMap = Field(default_factory=dict)

    # Construction sugar — auto decompose intent string into facts
    intent: Optional[str] = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def _decompose_intent(self) -> State:
        """If intent string provided, decompose into facts."""
        if self.intent is None:
            return self
        from intent_lang.intent import decompose
        self.facts = set(decompose(self.intent))
        if not self.data:
            self.data = {"user_input": self.intent}
        return self

    # -------------------------------------------------------------------------
    # Satisfaction (满足律)
    # -------------------------------------------------------------------------

    def satisfies(self, target: Union[Intent, State]) -> bool:
        """Check if this state satisfies a target (Intent or goal State).

        For Intent: target.produces ⊆ self.facts
        For State:  target.facts ⊆ self.facts
        """
        if isinstance(target, State):
            return target.facts.issubset(self.facts)
        return target.produces.issubset(self.facts)

    # -------------------------------------------------------------------------
    # Operator Overloading
    # -------------------------------------------------------------------------

    def __add__(self, other: State) -> State:
        """
        State fusion: ϕ_new = ϕ_old + Δϕ (状态融合)
        """
        if not isinstance(other, State):
            return NotImplemented

        new_facts = self.facts.union(other.facts)

        # Merge result - use other's result if present
        new_result = other.result if other.result is not None else self.result

        # Lightweight tracking: take the latest non-empty node name, sum steps
        merged_node = other.last_node_name or self.last_node_name
        merged_steps = self.step_count + other.step_count

        return State(
            facts=new_facts,
            result=new_result,
            error=other.error,
            last_node_name=merged_node,
            step_count=merged_steps,
            metadata={**self.metadata, **other.metadata},
        )

    def __or__(self, other: State) -> State:
        """
        Parallel merge: ϕ + Δϕ_A + Δϕ_B (合成律 - 并行融合)
        Same as __add__ for State, but semantically represents parallel execution.
        """
        return self.__add__(other)

    def __contains__(self, fact: str) -> bool:
        """Check if fact exists in state."""
        return fact in self.facts

    def __sub__(self, other: State) -> State:
        """
        Deficiency (匮乏律): ϕ_target - ϕ_current → Δϕ (missing facts).

        Returns a State containing only the facts present in self but not in other.
        When self is a goal state, the result represents what's still needed.
        """
        if not isinstance(other, State):
            return NotImplemented

        diff_facts = self.facts - other.facts
        return State(facts=diff_facts)

    # -------------------------------------------------------------------------
    # Fluent API
    # -------------------------------------------------------------------------

    def with_facts(self, *facts: str) -> State:
        """Return new State with added facts."""
        new_facts = self.facts.union(facts)
        return self.model_copy(update={"facts": new_facts})

    def with_result(self, result: object, *, node_name: str = "") -> State:
        """Return new State with result and lightweight tracking update."""
        # If result is a State, merge it directly
        if isinstance(result, State):
            new_facts = self.facts | result.facts
            merged_node = node_name or result.last_node_name
            merged_steps = self.step_count + result.step_count + (1 if node_name else 0)
            return self.model_copy(update={
                "facts": new_facts,
                "data": {**self.data, **result.data},
                "result": result.result,
                "error": result.error,
                "last_node_name": merged_node,
                "step_count": merged_steps,
            })

        new_facts = self.facts.copy()
        new_data = self.data.copy()
        if isinstance(result, dict):
            new_data.update(result)
            for key, value in result.items():
                if value:
                    new_facts.add(key)

        return self.model_copy(update={
            "facts": new_facts,
            "data": new_data,
            "result": result,
            "error": None,
            "last_node_name": node_name or self.last_node_name,
            "step_count": self.step_count + 1,
        })

    def with_error(self, error: str, *, node_name: str = "") -> State:
        """Return new State with error."""
        return self.model_copy(update={
            "result": None,
            "error": error,
            "last_node_name": node_name or self.last_node_name,
            "step_count": self.step_count + 1,
        })

    def with_metadata(self, **kwargs: object) -> State:
        """Return new State with updated metadata."""
        new_meta = {**self.metadata, **kwargs}
        return self.model_copy(update={"metadata": new_meta})

    # -------------------------------------------------------------------------
    # Properties
    # -------------------------------------------------------------------------

    @property
    def ok(self) -> bool:
        """Whether last execution succeeded."""
        return self.error is None

    @property
    def last_node(self) -> Optional[str]:
        """Name of last executed node."""
        return self.last_node_name or None

    def __repr__(self) -> str:
        facts_str = ", ".join(sorted(self.facts)[:5])
        if len(self.facts) > 5:
            facts_str += f", ... ({len(self.facts)} total)"
        return f"State(facts={{{facts_str}}}, ok={self.ok}, steps={self.step_count})"


# -----------------------------------------------------------------------------
# Context management
# -----------------------------------------------------------------------------

def get_current_state() -> State:
    """Get current state from context, create new one if not exists."""
    state = _current_state.get()
    if state is None:
        state = State()
        _current_state.set(state)
    return state


def set_current_state(state: State) -> None:
    """Set current state in context."""
    _current_state.set(state)



def reset_state() -> State:
    """Reset to a fresh state and return it."""
    state = State()
    _current_state.set(state)
    return state
