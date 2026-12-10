"""
Intent - Core structure for AI-native action representation.

Symbol: ∇ (Nabla)
Represents force — the effort applied to transform current state toward a goal.
Intent is not the goal itself; the goal is a State (ϕ_target).
Intent is what closes the gap between ϕ_current and ϕ_target.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Callable, Literal, Optional, Set, Tuple, Union, get_type_hints

from pydantic import BaseModel, ConfigDict, Field, model_validator

from intent_core import Node, NodeType
from intent_core.models.event import IntentEvent, GoalEvent
from intent_core.models.types import RuntimeMap, TypeHintMap, TypeHintValue
from intent_lang.doc_parser import IntentDocParser

if TYPE_CHECKING:
    from intent_lang.state import State

_UNKNOWN_TYPE = object()


class Intent(BaseModel):
    """
    Intent (∇) - Force that transforms state toward a goal.

    Intent is the effort applied to close the gap between ϕ_current and ϕ_target.
    The goal itself is a State; Intent is the operator that acts on reality.

    Usage:
        # Force application — state in, state out
        state = Intent(intent="analyze data")(state)

        # Goal as State, Intent as force
        goal  = State(facts={"analyzed", "reported"})
        state = State()
        while (goal - state).facts:
            state = Intent(intent="...")(state)

        # Operator: Sequence (传递律)
        pipeline = action(intent="step1") * action(intent="step2")

        # Operator: Parallel (合成律)
        parallel = action(intent="taskA") | action(intent="taskB")

        # Operator: Difference (匮乏律)
        residual = intent - state  # Residual force still needed

        # Operator: Branch (分支律)
        logic = check_intent % (true_intent, false_intent)

        # Operator: Invert (逆行律)
        rollback = ~deploy_intent

    Operators:
        *  : Sequence (传递律) - op1 * op2 => B(A(ϕ))
        |  : Parallel (合成律) - op1 | op2 => ϕ + Δϕ_A + Δϕ_B
        -  : Difference (匮乏律) - ∇ - ϕ => residual ∇
        %  : Branch (分支律) - check % (true_op, false_op)
        ~  : Invert (逆行律) - ~op => rollback op
        () : Call (满足律) - op(ϕ) => new ϕ or same ϕ if satisfied
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    # Core fields
    node: Optional[Node] = None
    func: Optional[Callable[..., object]] = None
    signature: Optional[inspect.Signature] = None
    input_types: TypeHintMap = Field(default_factory=dict)
    return_type: TypeHintValue | None = None
    needs: Set[str] = Field(default_factory=set)
    produces: Set[str] = Field(default_factory=set)

    # Construction sugar — consumed by validator, excluded from serialization
    intent: Optional[str] = Field(default=None, exclude=True)
    id: Optional[str] = Field(default=None, exclude=True)
    node_type: NodeType = Field(default=NodeType.ACTION, exclude=True)
    history: bool = Field(default=False, exclude=True)
    rule: Optional[str] = Field(default=None, exclude=True)

    # For composed intents
    _composed: Optional[list] = None
    _compose_type: Optional[Literal["sequence", "parallel", "branch"]] = None
    _inverted: bool = False

    @model_validator(mode="after")
    def _build_node_from_sugar(self) -> Intent:
        """Build Node from intent string or func if node not provided directly."""
        if self.node is not None:
            return self

        # Path 1: func provided — build from function
        if self.func is not None:
            return self._init_from_func()

        # Path 2: intent string provided — build from prompt
        if self.intent is not None:
            return self._init_from_intent()

        return self

    def _init_from_func(self) -> Intent:
        """Initialize from a bound function."""
        func = self.func
        self.signature = inspect.signature(func)
        func_name = func.__name__
        node_id = self.id or func_name

        self.input_types = resolve_input_types(func, self.signature)
        self.return_type = resolve_return_type(func)
        prompt, examples, doc_meta, doc_facts = parse_doc(func.__doc__)
        if self.rule:
            doc_meta["rule"] = self.rule

        self.node = Node(
            id=node_id, type=self.node_type, name=func_name,
            prompt=prompt,
            input={k: type_name(v) for k, v in self.input_types.items()} or None,
            output={"return": type_name(self.return_type)} if self.return_type else None,
            example=examples, history=self.history, metadata=doc_meta,
        )

        explicit = self.produces or set()
        facts = explicit | doc_facts
        if not facts:
            facts = {func_name}
        self.produces = facts
        return self

    def _init_from_intent(self) -> Intent:
        """Initialize from an intent prompt string."""
        prompt, examples, doc_meta, doc_facts = parse_doc(self.intent)
        node_id = self.id or "dynamic_intent"
        if self.rule:
            doc_meta["rule"] = self.rule
        self.node = Node(
            id=node_id, type=self.node_type, name=node_id,
            prompt=prompt, input=None, output=None,
            example=examples, history=self.history, metadata=doc_meta,
        )
        explicit = self.produces or set()
        facts = explicit | doc_facts
        if not facts:
            facts = {node_id}
        self.produces = facts
        return self

    @property
    def param_names(self) -> list[str]:
        if self.signature is None:
            return []
        return [p.name for p in self.signature.parameters.values()]

    # -------------------------------------------------------------------------
    # Core Execution (满足律 - Law of Satisfaction)
    # -------------------------------------------------------------------------

    def __call__(
        self,
        *args: object,
        state: Optional[State] = None,
        intent: Optional[str] = None,
        **kwargs: object,
    ) -> Union[State, Intent]:
        """
        Execute intent or act as decorator.

        Modes:
            1. Decorator:  @intent def func... -> bind func, return self
            2. Agentic:    intent(state) -> run_intent -> new_state
            3. SDK call:   intent(arg1, arg2, state=s) -> inject args into state.data, run

        Reserved kwargs (state, intent) are intercepted and never
        passed to the original function.
        """
        from intent_lang.state import State as StateClass
        from intent_lang.state import get_current_state, set_current_state

        # --- Decorator Mode: single callable arg, no reserved params ---
        if (len(args) == 1 and not kwargs and state is None
                and intent is None
                and callable(args[0]) and not isinstance(args[0], StateClass)):
            return self._bind_function(args[0])

        # --- Determine state ---
        intent_override = intent
        func_args = args
        if args and isinstance(args[0], StateClass):
            state = args[0]
            func_args = args[1:]
        elif state is None:
            state = get_current_state()

        # --- Inject remaining args into state.data ---
        if func_args or kwargs:
            input_data = extract_input(func_args, kwargs, self.param_names)
            if isinstance(input_data, dict):
                state = state.model_copy(update={"data": {**state.data, **input_data}})
            elif input_data is not None and self.param_names:
                state = state.model_copy(update={"data": {**state.data, self.param_names[0]: input_data}})

        # --- Execute ---
        new_state = self._execute(state, intent_override=intent_override)
        set_current_state(new_state)
        return new_state

    def _bind_function(self, func: Callable) -> Intent:
        """Bind a Python function to this intent (decorator mode)."""
        self.func = func
        self.signature = inspect.signature(func)

        if self.node.id == "dynamic_intent":
            old_id = self.node.id
            new_id = func.__name__
            self.node.id = new_id
            self.node.name = new_id
            if self.produces == {old_id}:
                self.produces = {new_id}

        self.input_types = resolve_input_types(func, self.signature)
        self.return_type = resolve_return_type(func)
        self.node.input = {k: type_name(v) for k, v in self.input_types.items()} or None
        self.node.output = {"return": type_name(self.return_type)} if self.return_type else None
        return self

    def _emit(self, event) -> None:
        """Publish an event to the runtime event bus (best-effort)."""
        try:
            from intent_lang.runtime import get_runtime
            get_runtime().event_bus.publish(event)
        except RuntimeError:
            pass

    def _node_detail(self, **extra: object) -> RuntimeMap:
        """Base detail dict with node_id + node_type, merged with extras."""
        return {"node_id": self.node.id, "node_type": self.node.type.value, **extra}

    def _emit_intent(self, kind: str, phase: str, **extra: object) -> None:
        """Emit an IntentEvent with auto-filled node identity + detail."""
        self._emit(IntentEvent(
            intent_id=self.node.id, name=self.node.name,
            kind=kind, phase=phase,
            detail=self._node_detail(**extra),
        ))

    def _execute(self, state: 'State', *, intent_override: Optional[str] = None) -> 'State':
        """Core execution dispatch."""
        # Satisfaction check (满足律): already produced → skip
        if self.produces and self.produces.issubset(state.facts):
            return state

        # Precondition check: needs not met → error
        if self.needs and not self.needs.issubset(state.facts):
            missing = sorted(self.needs - state.facts)
            return state.with_error(
                f"Precondition not met: missing {missing}",
                node_name=self.node.id if self.node else "",
            )

        # Composed intents
        if self._compose_type == "sequence":
            return self._execute_sequence(state)
        elif self._compose_type == "parallel":
            return self._execute_parallel(state)
        elif self._compose_type == "branch":
            return self._execute_branch(state)

        # Inverted intent
        if self._inverted:
            return self._execute_inverted(state)

        # Normal execution via runtime
        from intent_lang.runtime import get_runtime
        return get_runtime().run_intent_sync(self, state, intent_override=intent_override)

    async def execute(self, state: State) -> State:
        """Execute intent with state."""
        from intent_lang.runtime import get_runtime
        return await get_runtime().run_intent(self, state)

    # -------------------------------------------------------------------------
    # Operator: Sequence (传递律) - *
    # -------------------------------------------------------------------------

    def __mul__(self, other: Intent) -> Intent:
        """
        Sequence: op1 * op2 => B(A(ϕ))
        传递律: 串行执行，前一个输出作为后一个输入
        """
        if not isinstance(other, Intent):
            return NotImplemented

        composed = Intent(
            node=Node(
                id=f"{self.node.id}_seq_{other.node.id}",
                type=NodeType.ACTION,
                name=f"{self.node.name} * {other.node.name}",
                prompt=f"Sequence: {self.node.prompt} then {other.node.prompt}",
            ),
            produces=self.produces.union(other.produces),
        )
        composed._composed = [self, other]
        composed._compose_type = "sequence"
        return composed

    def _execute_sequence(self, state: State) -> State:
        """Execute sequence of intents."""
        self._emit_intent("sequence", "start",
                          steps=[i.node.name for i in self._composed])
        current = state
        for intent in self._composed:
            current = intent(current)
        self._emit_intent("sequence", "end",
                          steps_completed=len(self._composed))
        return current

    # -------------------------------------------------------------------------
    # Operator: Parallel (合成律) - |
    # -------------------------------------------------------------------------

    def __or__(self, other: Intent) -> Intent:
        """
        Parallel: op1 | op2 => ϕ + Δϕ_A + Δϕ_B
        合成律: 并行执行，结果合并
        """
        if not isinstance(other, Intent):
            return NotImplemented

        composed = Intent(
            node=Node(
                id=f"{self.node.id}_par_{other.node.id}",
                type=NodeType.ACTION,
                name=f"{self.node.name} | {other.node.name}",
                prompt=f"Parallel: {self.node.prompt} and {other.node.prompt}",
            ),
            produces=self.produces.union(other.produces),
        )
        composed._composed = [self, other]
        composed._compose_type = "parallel"
        return composed

    def _execute_parallel(self, state: State) -> State:
        """Execute parallel intents and merge results."""
        from intent_lang.state import State as StateClass

        names = [i.node.name for i in self._composed]
        self._emit_intent("parallel", "start", branches=names)

        base_state = state
        merged = state
        for intent in self._composed:
            result = intent(base_state)
            delta = StateClass(facts=result.facts - base_state.facts)
            merged = merged + delta

        self._emit_intent("parallel", "end", branches=names)
        return merged

    # -------------------------------------------------------------------------
    # Operator: Difference (匮乏律) - intent - state
    # -------------------------------------------------------------------------

    def __sub__(self, other: State) -> Intent:
        """
        Difference: ∇ - ϕ => residual ∇
        匮乏律: 计算目标与现状的差距
        """
        from intent_lang.state import State as StateClass

        if not isinstance(other, StateClass):
            return NotImplemented

        # Compute missing produces
        missing = self.produces - other.facts

        if not missing:
            # Already satisfied - return empty intent
            return Intent(
                node=Node(
                    id="satisfied",
                    type=NodeType.ACTION,
                    name="Satisfied",
                    prompt="",
                ),
                produces=set(),
            )

        # Return residual intent with missing produces
        return Intent(
            node=Node(
                id=f"{self.node.id}_residual",
                type=self.node.type,
                name=f"{self.node.name} (residual)",
                prompt=self.node.prompt,
            ),
            func=self.func,
            signature=self.signature,
            produces=missing,
        )

    def __rsub__(self, other: State) -> Intent:
        """Handle state - intent (same as intent - state semantically)."""
        return self.__sub__(other)

    # -------------------------------------------------------------------------
    # Operator: Branch (分支律) - %
    # -------------------------------------------------------------------------

    def __mod__(self, branches: Tuple[Intent, Intent]) -> Intent:
        """
        Branch: check % (true_op, false_op)
        分支律: 根据条件选择分支
        """
        if not isinstance(branches, tuple) or len(branches) != 2:
            raise ValueError("Branch requires a tuple of (true_intent, false_intent)")

        true_intent, false_intent = branches

        composed = Intent(
            node=Node(
                id=f"{self.node.id}_branch",
                type=NodeType.EVALUATION,
                name=f"{self.node.name} ? {true_intent.node.name} : {false_intent.node.name}",
                prompt=f"If {self.node.prompt} then {true_intent.node.prompt} else {false_intent.node.prompt}",
            ),
        )
        composed._composed = [self, true_intent, false_intent]
        composed._compose_type = "branch"
        return composed

    def _execute_branch(self, state: State) -> State:
        """Execute branch based on condition."""
        condition, true_intent, false_intent = self._composed

        self._emit_intent("branch", "start",
                          condition=condition.node.name,
                          true_branch=true_intent.node.name,
                          false_branch=false_intent.node.name)

        result_state = condition(state)
        chosen = "true" if result_state.result else "false"
        final = (true_intent if result_state.result else false_intent)(result_state)

        self._emit_intent("branch", "end", chosen=chosen)
        return final

    # -------------------------------------------------------------------------
    # Operator: Invert (逆行律) - ~
    # -------------------------------------------------------------------------

    def __invert__(self) -> Intent:
        """
        Invert: ~op => rollback op
        逆行律: 生成回滚算子
        """
        inverted = Intent(
            node=Node(
                id=f"{self.node.id}_rollback",
                type=self.node.type,
                name=f"~{self.node.name}",
                prompt=f"Rollback: undo {self.node.prompt}",
                metadata={"rollback_for": self.node.id},
            ),
            func=self.func,
            signature=self.signature,
            produces=self.produces,
        )
        inverted._inverted = True
        return inverted

    def _execute_inverted(self, state: State) -> State:
        """Execute inverted (rollback) intent."""
        from intent_lang.runtime import get_runtime
        return get_runtime().run_intent_sync(self, state, rollback=True)

    # -------------------------------------------------------------------------
    # Satisfaction check
    # -------------------------------------------------------------------------

    def is_satisfied_by(self, state: State) -> bool:
        """Check if this intent's produces are already in state."""
        if not self.produces:
            return False
        return self.produces.issubset(state.facts)

    @property
    def is_empty(self) -> bool:
        """Check if this is an empty/satisfied intent."""
        return not self.produces and self.node.id == "satisfied"

    # -------------------------------------------------------------------------
    # Self-bootstrapping: needs / resolve / pursue
    # -------------------------------------------------------------------------

    @classmethod
    def lacks(cls, fact: str) -> Intent:
        """
        Create a dialectics Intent that checks if a fact is missing.

        Returns True (fact is missing) or False (fact already present).
        Used as the condition in % (branch) expressions.

            Intent.lacks("A") % (fix_a, noop)
        """
        def _check(state) -> bool:
            return fact not in state.facts

        _check.__name__ = f"lacks_{fact}"
        _check.__doc__ = f"Check if '{fact}' is missing from state."

        return cls.from_function(
            _check,
            node_type=NodeType.EVALUATION,
            id=f"lacks_{fact}",
            produces=set(),
        )

    @classmethod
    def noop(cls) -> Intent:
        """Identity intent — returns state unchanged."""
        def _noop() -> dict:
            return {}
        _noop.__name__ = "_noop"
        return cls.from_function(_noop, id="_noop", produces=set())

    @classmethod
    def resolve(cls, mapping: dict[str, 'Intent']) -> 'Intent':
        """
        Build a dispatch tree from {fact: action} using pure % operators.

        Equivalent to:
            lacks("F1") % (action1, lacks("F2") % (action2, ... noop))

        Each branch checks one missing fact; if missing, runs the action.
        Otherwise falls through to the next check.
        """
        items = list(mapping.items())
        if not items:
            return cls.noop()

        # Build right-folded chain: needs(f1) % (a1, needs(f2) % (a2, noop))
        tree = cls.noop()
        for fact, action_intent in reversed(items):
            tree = cls.lacks(fact) % (action_intent, tree)
        return tree

    def pursue(self, plan: 'Intent', *, max_steps: int = 20) -> 'Intent':
        """
        Satisfaction loop: repeatedly apply plan until self is satisfied.

            goal.pursue(plan)(state) -> final_state

        Implements:
            while not goal.is_satisfied_by(state):
                state = plan(state)

        The loop itself is an Intent with a bound function.
        """
        goal = self

        def _loop(state):
            current = state
            for i in range(max_steps):
                missing = sorted(goal.produces - current.facts)
                satisfied = goal.is_satisfied_by(current)
                goal._emit(GoalEvent(
                    goal_id=goal.node.id, name=goal.node.name,
                    iteration=i, missing=missing, satisfied=satisfied,
                ))
                if satisfied:
                    break
                prev_facts = current.facts.copy()
                current = plan(current)
                if not current.ok:
                    break
                if current.facts == prev_facts:
                    break  # No progress — avoid infinite loop
            return current

        _loop.__name__ = f"pursue_{goal.node.id}"
        _loop.__doc__ = f"Loop until {goal.node.id} is satisfied."

        return Intent.from_function(
            _loop,
            id=f"pursue_{goal.node.id}",
            produces=goal.produces.copy(),
        )

    def each(self, key: str, *, item_key: str = "_item") -> 'Intent':
        """
        Iteration operator: execute self for each element in state.data[key].

            action.each("tasks")(state)

        Each iteration injects the current element into state.data[item_key]
        and the index into state.data["_index"], then executes self.
        State is accumulated across iterations.
        """
        source = self

        def _each_loop(state):
            items = state.data.get(key, [])
            if not isinstance(items, (list, tuple)):
                return state.with_error(
                    f"each: state.data['{key}'] is not iterable",
                    node_name=source.node.id,
                )
            current = state
            for i, item in enumerate(items):
                current = current.model_copy(
                    update={"data": {**current.data, item_key: item, "_index": i}}
                )
                current = source(current)
                if not current.ok:
                    break
            return current

        _each_loop.__name__ = f"each_{source.node.id}"
        _each_loop.__doc__ = f"Iterate {source.node.id} over state.data['{key}']."

        return Intent.from_function(
            _each_loop,
            id=f"each_{source.node.id}",
            produces=source.produces.copy(),
        )

    # -------------------------------------------------------------------------
    # Factory methods
    # -------------------------------------------------------------------------

    @classmethod
    def from_function(
        cls,
        func: Callable[..., object],
        *,
        node_type: NodeType = NodeType.ACTION,
        id: Optional[str] = None,
        history: bool = False,
        version: Optional[str] = None,
        owner: Optional[str] = None,
        produces: Optional[Set[str]] = None,
        **metadata: object,
    ) -> Intent:
        """Create an Intent from a function with docstring-based prompt."""
        sig = inspect.signature(func)
        func_name = func.__name__
        node_id = id or func_name

        meta = dict(metadata)
        if version:
            meta["version"] = version
        if owner:
            meta["owner"] = owner
        meta.setdefault("callable", func_name)

        input_types = resolve_input_types(func, sig)
        return_type = resolve_return_type(func)
        prompt, examples, doc_meta, doc_facts = parse_doc(func.__doc__)
        meta.update(doc_meta)

        node = Node(
            id=node_id,
            type=node_type,
            name=func_name,
            prompt=prompt,
            input={k: type_name(v) for k, v in input_types.items()} or None,
            output={"return": type_name(return_type)} if return_type else None,
            example=examples,
            history=history,
            metadata=meta,
        )

        # Merge doc facts with explicit produces
        facts = (produces if produces is not None else set()) | doc_facts
        if not facts and produces is None:
            facts = {func_name}

        return cls(
            node=node,
            func=func,
            signature=sig,
            input_types=input_types,
            return_type=return_type,
            produces=facts,
        )

    @classmethod
    def from_string(
        cls,
        intent: str,
        *,
        node_type: NodeType = NodeType.ACTION,
        id: Optional[str] = None,
        history: bool = False,
        produces: Optional[Set[str]] = None,
        **metadata: object,
    ) -> Intent:
        """Create an Intent from docstring-style intent string."""
        node_id = id or "dynamic_intent"
        prompt, examples, doc_meta, doc_facts = parse_doc(intent)
        meta = dict(metadata)
        meta.update(doc_meta)

        node = Node(
            id=node_id,
            type=node_type,
            name=node_id,
            prompt=prompt,
            input=None,
            output=None,
            example=examples,
            history=history,
            metadata=meta,
        )

        # Merge doc facts with explicit produces
        facts = (produces if produces is not None else set()) | doc_facts
        if not facts and produces is None:
            facts = {node_id}

        return cls(node=node, produces=facts)

    def __repr__(self) -> str:
        func_name = self.func.__name__ if self.func else None
        compose = f", compose={self._compose_type}" if self._compose_type else ""
        return f"Intent(node={self.node.name!r}, func={func_name}{compose})"


# -----------------------------------------------------------------------------
# Helper functions
# -----------------------------------------------------------------------------

def extract_input(
    args: tuple[object, ...],
    kwargs: dict[str, object],
    param_names: list[str],
) -> RuntimeMap | object | None:
    """Extract input value from args and kwargs."""
    if kwargs:
        return dict(kwargs)
    if len(args) > 1:
        return dict(zip(param_names, args))
    if args:
        return args[0]
    return None


def resolve_input_types(func: Callable[..., object], sig: inspect.Signature) -> TypeHintMap:
    """Resolve input parameter types from function signature."""
    if not sig.parameters:
        return {}
    hints = get_type_hints(func)
    return {p.name: hints.get(p.name, _UNKNOWN_TYPE) for p in sig.parameters.values()}


def resolve_return_type(func: Callable[..., object]) -> TypeHintValue | None:
    """Resolve return type from function annotation."""
    hints = get_type_hints(func)
    ret = hints.get("return", _UNKNOWN_TYPE)
    if ret is None or ret is type(None):
        return None
    return ret


def type_name(t: TypeHintValue | None) -> str:
    """Get a human-readable name for a type."""
    if t is None or t is _UNKNOWN_TYPE:
        return "Any"
    try:
        return t.__name__
    except AttributeError:
        return str(t)


def parse_doc(doc: Optional[str]) -> tuple[str, list[str], RuntimeMap, Set[str]]:
    """Parse docstring into prompt, examples, metadata, and facts."""
    parsed = IntentDocParser.parse(doc)
    meta: RuntimeMap = {}
    if parsed.rule:
        meta["rule"] = parsed.rule
    if parsed.guardrail:
        meta["guardrail"] = parsed.guardrail
    if parsed.fallback:
        meta["fallback"] = parsed.fallback
    return parsed.prompt, parsed.examples, meta, parsed.produces


# -----------------------------------------------------------------------------
# Decompose helper
# -----------------------------------------------------------------------------

def explain(state: 'State', target_facts: set[str] | None = None, *, recorder=None) -> list[dict]:
    """从 Recorder 事件流中追溯每个 fact 的解决过程。

    If recorder is None, attempts to get it from the current runtime.
    Returns list of {fact, step, node, result, reasoning} dicts.
    """
    from intent_lang.state import State as _State

    # Resolve recorder
    if recorder is None:
        try:
            from intent_lang.runtime import get_runtime
            recorder = get_runtime().recorder
        except RuntimeError:
            pass

    # Build fact→node mapping from FactEvents, and node→response from NodeOutputEvents
    fact_to_node: dict[str, str] = {}
    node_responses: dict[str, dict] = {}

    if recorder:
        for record in recorder.load_events():
            if record.event_type == "FactEvent":
                data = record.data
                node_name = data.get("name", "")
                for f in data.get("facts", []):
                    if f not in fact_to_node:
                        fact_to_node[f] = node_name
            elif record.event_type == "NodeOutputEvent":
                data = record.data
                node_id = data.get("node_id", "")
                output = data.get("output", {})
                node_responses[node_id] = output

    traces = []
    resolved: set[str] = set()

    for step, (fact, node_name) in enumerate(fact_to_node.items()):
        if fact in resolved:
            continue
        if target_facts and fact not in target_facts:
            continue
        resolved.add(fact)
        response = node_responses.get(node_name, {})
        traces.append({
            "fact": fact,
            "step": step,
            "node": node_name,
            "result": response.get("data"),
            "reasoning": response.get("reasoning"),
        })

    # 未解决的 facts
    if target_facts:
        for fact in sorted(target_facts - resolved):
            traces.append({
                "fact": fact, "step": -1, "node": "",
                "result": None, "reasoning": None,
            })

    return traces


def decompose(text: str) -> list[str]:
    """用 LLM 将自然语言分解为可验证的 fact 陈述句。"""
    from intent_lang.runtime import get_runtime
    from intent_lang.state import State as _State

    intent = Intent.from_string(
        f"Decompose this goal into concrete, verifiable sub-tasks: {text}",
        node_type=NodeType.INTENTION,
        id="decompose",
        produces=set(),
        rule="Return: facts (list[str] — verifiable past-tense statements), reasoning (str).",
    )

    state = get_runtime().run_intent_sync(intent, _State(data={"user_input": text}))
    if state.error:
        return [text]

    data = state.result
    if isinstance(data, dict):
        raw = data.get("facts", [])
        if isinstance(raw, list) and raw:
            return [str(f).strip() for f in raw if f]
    return [text]
