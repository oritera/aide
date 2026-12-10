"""
Intent-lang runtime with AI-native execution.
"""

from __future__ import annotations

import asyncio
import inspect
import sys
from pathlib import Path
from typing import Callable, Optional

from pydantic import BaseModel

from intent_core import (
    AgentResponse,
    Recorder,
    SubGraph,
    Node,
    NodeType,
    IntentContext,
    EventBus,
    OracleFunction,
    SupervisorState,
    SupervisorDeps,
    EventException,
)
from intent_core.models.types import RuntimeMap
from intent_core.runtime.compiler import create_node_compiler
from intent_core.runtime.aio import run_in_threadpool, run_sync
from intent_core.models.event import (
    ErrorCategory, ErrorEvent, FactEvent, IntentEvent,
    NodeStartEvent, NodeOutputEvent,
)

from intent_lang.intent import Intent, parse_doc
from intent_lang.state import State, get_current_state, set_current_state
from mtp.runtime import Instance

Context = IntentContext


class _IntentRuntime:
    def __init__(
        self,
        *,
        agent,
        event_bus: Optional[EventBus] = None,
        context: Optional[IntentContext] = None,
        name: str = "intent-lang",
        record: bool = True,
    ) -> None:
        self.agent = agent
        self.event_bus = event_bus or EventBus()
        self.context = context or IntentContext()
        self.name = name
        self.compiler = create_node_compiler()
        self.oracle = OracleFunction(agent)
        self.recorder = Recorder(graph_name=name) if record else None
        if self.recorder:
            self.recorder.attach(self.event_bus)
        self._model_codes: dict[str, str] = {}
        self._graph = SubGraph.model_construct(
            name=name,
            description=f"intent-lang:{name}",
            negation=0,
            nodes=[],
            models={},
            model_types={},
            model_codes=self._model_codes,
            metadata={},
        )

        # Initialize a placeholder world node to satisfy SupervisorState validation
        # The actual world node will be rebuilt in new_world()
        initial_node = Node(
            id="boot",
            type=NodeType.INTENTION,
            name="Boot",
            prompt="Bootstrapping intent-lang runtime",
        )
        self._world_intent: Optional[Intent] = None

        self.state = SupervisorState(
            apg_context=self.context,
            apg_graph=self._graph,
            current_apg_node=initial_node,
        )
        self._execution_started = False

    def run_intent_sync(
        self,
        intent: Intent,
        state: State,
        *,
        rollback: bool = False,
        intent_override: Optional[str] = None,
    ) -> State:
        """
        Execute an intent with the given state and return a new state.
        This handles both dynamic (LLM) and static (Function) intents.
        """
        node = intent.node
        self.state.current_apg_node = node
        self._register_models(intent)

        if self.recorder:
            self.recorder.start()
        if not self._execution_started:
            self.start_execution(total_steps=0)

        # Determine intent kind for observability
        _kind = "eval" if node.type == NodeType.EVALUATION else "action"
        self.event_bus.publish(IntentEvent(
            intent_id=node.id, name=node.name,
            kind=_kind, phase="start",
        ))

        # Handle intent override
        original_metadata = node.metadata
        had_intent = False
        original_intent_val = None

        if intent_override:
            # We need to temporarily modify the node's intent metadata for execution
            # This is a bit hacky but consistent with how runtime uses node metadata
            meta = dict(node.metadata or {})
            if "intent" in meta:
                had_intent = True
                original_intent_val = meta["intent"]
            meta["intent"] = intent_override
            node.metadata = meta

        # Prepare dependencies
        deps = self._build_deps(intent, state.data if state else None)
        ctx = _IntentGraphContext(deps)

        # Track execution path for enriched IntentEvent detail
        _exec_path = "slow"
        # Preserve non-dict return (e.g. bool from evaluation) so state.result is set correctly
        _direct_result: object | None = None

        # Execute
        try:
            if rollback:
                # TODO: Implement explicit rollback logic if needed
                pass

            # FAST PATH: If the intent is a decorated function, execute it directly.
            if intent.func:
                _exec_path = "fast"
                # Emit NodeStartEvent for fast-path visibility
                self.event_bus.publish(NodeStartEvent(
                    node_id=node.id, node_name=node.name,
                    node_type=node.type, step=0, total=0,
                ))

                # Ensure the state passed to run_intent is visible to _build_call_wrapper
                # (which uses get_current_state() for parameter injection)
                set_current_state(state)

                # Determine input value for injection
                input_ctx = (state.data or {}).copy() if state else {}

                if state and state.result is not None:
                    input_ctx["_result"] = state.result
                    if isinstance(state.result, dict):
                        input_ctx.update(state.result)

                wrapper = self._build_call_wrapper(intent, input_ctx)
                result_data = wrapper()

                # Preserve non-dict return so branch/pursue see correct state.result (e.g. bool)
                if not isinstance(result_data, dict):
                    _direct_result = result_data

                # Wrap in AgentResponse
                # Wrap in AgentResponse — dict goes to data, other types to message
                if isinstance(result_data, dict):
                    agent_response = AgentResponse(
                        data=result_data,
                        execution_path=[],
                        message="Direct function execution",
                    )
                else:
                    agent_response = AgentResponse(
                        message=str(result_data) if result_data is not None else "Direct function execution",
                        data=None,
                        execution_path=[],
                    )

                # Emit NodeOutputEvent for fast-path visibility
                self.event_bus.publish(NodeOutputEvent(
                    node_id=node.id, output=agent_response,
                ))

            else:
                # AI-first: all nodes (including evaluation) use run_action_node.
                # EvalNode handles quality gating in the supervisor FSM.
                agent_response = run_sync(self.state.run_action_node(
                    ctx, node, role_prompt=None,
                ))

        except EventException as exc:
            self.event_bus.publish(exc.event())
            return state.with_error(str(exc), node_name=node.name)
        except Exception as exc:
            self._publish_error(node, exc, ErrorCategory.TOOL_EXECUTION)
            return state.with_error(str(exc), node_name=node.name)
        finally:
            # Restore metadata if overridden
            if intent_override:
                if original_metadata is None:
                    node.metadata = None
                else:
                    # Restore original dict content
                    if had_intent:
                        node.metadata["intent"] = original_intent_val
                    else:
                        if node.metadata:
                            node.metadata.pop("intent", None)

        if agent_response.error:
            self._publish_error_message(node, agent_response.error, ErrorCategory.AI_INVOCATION)
            self.event_bus.publish(IntentEvent(
                intent_id=node.id, name=node.name,
                kind=_kind, phase="end",
                detail={"path": _exec_path, "error": agent_response.error},
            ))
            return state.with_error(agent_response.error, node_name=node.name)

        # Emit NodeOutputEvent for slow-path (LLM) visibility
        if _exec_path == "slow":
            self.event_bus.publish(NodeOutputEvent(
                node_id=node.id, output=agent_response,
            ))

        # Success - update state
        # EVALUATION nodes don't produce facts (only record result)
        fact_name = node.name if node.type != NodeType.EVALUATION else ""

        # data is now always dict|None; if it's None, use message as fallback or fast-path direct result
        result_data = agent_response.data
        if result_data is None and _direct_result is not None:
            result_data = _direct_result
        if result_data is None and agent_response.message:
            import json as _json
            try:
                parsed = _json.loads(agent_response.message)
                if isinstance(parsed, dict):
                    result_data = parsed
            except (ValueError, TypeError):
                pass

        new_state = state.with_result(result_data, node_name=fact_name)

        # Emit FactEvent for newly produced facts
        new_facts = sorted(new_state.facts - state.facts)
        if new_facts:
            self.event_bus.publish(FactEvent(
                intent_id=node.id, name=node.name,
                fact=new_facts[0], facts=new_facts,
            ))

        self.event_bus.publish(IntentEvent(
            intent_id=node.id, name=node.name,
            kind=_kind, phase="end",
            detail={
                "path": _exec_path,
                "node_type": node.type.value,
                "func": intent.func.__name__ if intent.func else None,
                "result_keys": list(agent_response.data)
                    if isinstance(agent_response.data, dict) else None,
            },
        ))
        return new_state

    async def run_intent(
        self,
        intent: Intent,
        state: State,
        *,
        rollback: bool = False,
        intent_override: Optional[str] = None,
    ) -> State:
        """Execute an intent asynchronously (offloads sync internals to threadpool)."""
        return await run_in_threadpool(
            self.run_intent_sync,
            intent,
            state,
            rollback=rollback,
            intent_override=intent_override,
        )

    def run_decorated_func(
        self,
        intent: Intent,
        *,
        input_value: object,
        state: State,
        intent_override: Optional[str] = None,
    ) -> object:
        """
        Run a decorated function with AI interception/logging.
        Returns the raw function result (not State).
        """
        node = intent.node
        self.state.current_apg_node = node
        self._register_models(intent)

        if self.recorder:
            self.recorder.start()
        if not self._execution_started:
            self.start_execution(total_steps=0)

        # Handle intent override
        original_metadata = node.metadata
        had_intent = False
        original_intent_val = None

        if intent_override:
            meta = dict(node.metadata or {})
            if "intent" in meta:
                had_intent = True
                original_intent_val = meta["intent"]
            meta["intent"] = intent_override
            node.metadata = meta

        deps = self._build_deps(intent, input_value)
        ctx = _IntentGraphContext(deps)

        try:
            agent_response = run_sync(self.state.run_action_node(ctx, node, role_prompt=None))

        except EventException as exc:
            self.event_bus.publish(exc.event())
            raise RuntimeError(str(exc)) from exc
        finally:
            if intent_override:
                if original_metadata is None:
                    node.metadata = None
                else:
                    if had_intent:
                        node.metadata["intent"] = original_intent_val
                    else:
                        if node.metadata:
                            node.metadata.pop("intent", None)

        if agent_response.error:
            self._publish_error_message(node, agent_response.error, ErrorCategory.AI_INVOCATION)
            raise RuntimeError(agent_response.error)

        return agent_response.data

    def start_execution(self, total_steps: int = 0) -> None:
        if self._execution_started:
            return
        self._execution_started = True
        from intent_core.models import ExecutionStartEvent
        self.event_bus.publish(ExecutionStartEvent(
            graph_name=self.name,
            total_steps=total_steps,
        ))

    def complete_execution(
        self,
        *,
        success: bool = True,
        error_message: Optional[str] = None,
    ) -> None:
        """Emit ExecutionCompleteEvent and ExecutionResultEvent.

        Bridges intent-lang State to the standard intent-core event model
        so that the same TUI / web renderers work for both paths.
        """
        from intent_core.models import ExecutionCompleteEvent, ExecutionResultEvent

        state = get_current_state()

        # Build execution_path and node_responses from Recorder events
        execution_path: list[str] = []
        node_responses: dict[str, AgentResponse] = {}

        if self.recorder:
            for record in self.recorder.load_events():
                if record.event_type != "NodeOutputEvent":
                    continue
                data = record.data
                node_id = data.get("node_id", "")
                if not node_id:
                    continue
                execution_path.append(node_id)
                output = data.get("output", {})
                node_responses[node_id] = AgentResponse(
                    data=output.get("data"),
                    error=output.get("error"),
                    message=output.get("message") or output.get("reasoning"),
                )

        step_count = len(execution_path)

        self.event_bus.publish(ExecutionCompleteEvent(
            step_count=step_count,
            success=success,
            error_message=error_message,
        ))

        session_id = self.recorder.session_id if self.recorder else self.name
        context_file = ""
        if self.recorder and self.recorder.context_file:
            context_file = str(self.recorder.context_file)

        self.event_bus.publish(ExecutionResultEvent(
            success=success,
            message=error_message if not success else None,
            final_block=None,
            context=state.data,
            execution_path=execution_path,
            node_responses=node_responses,
            session_id=session_id,
            context_file=context_file,
        ))

    def new_world(self) -> None:
        """
        Initialize the world context.
        """
        entry_name, doc, user_intent = _load_entry_info()

        if self.context.user_intent is None and user_intent:
            self.context.user_intent = user_intent

        prompt, examples, doc_meta, doc_facts = parse_doc(doc)

        world_node = Node(
            id="world",
            type=NodeType.INTENTION,
            name=entry_name or "World",
            prompt=prompt,
            input={"user_intent": "str"} if user_intent else None,
            output=None,
            metadata=doc_meta,
        )
        self._world_intent = Intent(
            node=world_node,
            produces=doc_facts or {"world_initialized"},
        )

        initial_state = State(
            facts={"world_initialized"},
            data={"user_intent": self.context.user_intent} if self.context.user_intent else {},
        )
        set_current_state(initial_state)

        self.state.current_apg_node = world_node
        self.start_execution()

    def _collect_builtins(self, intent: Intent, input_value: object) -> RuntimeMap:
        builtins: RuntimeMap = {}
        if input_value is not None:
            if isinstance(input_value, dict):
                builtins.update(input_value)
            else:
                param_names = list((intent.node.input or {}).keys())
                if len(param_names) == 1:
                    builtins[param_names[0]] = input_value

        if intent.func:
            builtins[intent.func.__name__] = self._build_call_wrapper(intent, input_value)

        return builtins

    def _register_models(self, intent: Intent) -> None:
        for name, type_ in intent.input_types.items():
            model_name = (intent.node.input or {}).get(name)
            model_cls = self._pydantic_model_type(type_)
            if model_name and model_cls is not None:
                self.context.models.setdefault(model_name, model_cls)
        if intent.return_type:
            model_name = (intent.node.output or {}).get("return")
            model_cls = self._pydantic_model_type(intent.return_type)
            if model_name and model_cls is not None:
                self.context.models.setdefault(model_name, model_cls)

    @staticmethod
    def _pydantic_model_type(value: object) -> type[BaseModel] | None:
        if isinstance(value, type) and issubclass(value, BaseModel):
            return value
        return None

    def _build_call_wrapper(self, intent: Intent, input_value: object) -> Callable[..., object]:
        func = intent.func
        if func is None:
            raise RuntimeError(f"Intent '{intent.node.id}' has no bound function")
        sig = intent.signature or inspect.signature(func)

        def _call(*args: object, **kwargs: object) -> object:
            # Prepare injection values
            injections: RuntimeMap = {}
            current_state = get_current_state()

            # Handle _result special case from input_value dict
            result_val = None
            effective_input = input_value

            if isinstance(input_value, dict) and "_result" in input_value:
                result_val = input_value["_result"]
                effective_input = {k: v for k, v in input_value.items() if k != "_result"}

            # Analyze parameters to find candidates for injection
            remaining_params = []
            for param_name, param in sig.parameters.items():
                # Skip if provided in kwargs
                if param_name in kwargs:
                    continue
                # Skip if provided in args
                try:
                    arg_idx = list(sig.parameters.keys()).index(param_name)
                    if len(args) > arg_idx:
                        continue
                except ValueError:
                    pass

                # Explicit injections
                if param_name == "state":
                    injections[param_name] = current_state
                elif param_name == "intent":
                    injections[param_name] = intent
                elif param.annotation is not inspect.Parameter.empty:
                    if str(param.annotation).endswith("State"):
                         injections[param_name] = current_state
                    elif str(param.annotation).endswith("Intent"):
                         injections[param_name] = intent
                    else:
                        remaining_params.append(param_name)
                else:
                    remaining_params.append(param_name)

            # Heuristic Injection for Result
            # If we have a result value and exactly one remaining parameter, inject it.
            if result_val is not None and len(remaining_params) == 1:
                injections[remaining_params[0]] = result_val

            # Merge injections into kwargs
            kwargs.update(injections)

            # Check if function accepts **kwargs (VAR_KEYWORD)
            has_var_keyword = any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            )
            accepted_names = set(sig.parameters.keys())

            def _filter_input(d: RuntimeMap) -> RuntimeMap:
                """Filter dict to only keys the function accepts."""
                if has_var_keyword:
                    return d
                return {k: v for k, v in d.items() if k in accepted_names}

            if args or kwargs:
                if isinstance(effective_input, dict):
                    safe_input = _filter_input({
                        k: v for k, v in effective_input.items()
                        if k not in kwargs
                    })
                    return self._invoke_func(func, **{**safe_input, **kwargs})
                return self._invoke_func(func, *args, **kwargs)

            if isinstance(effective_input, dict):
                return self._invoke_func(func, **_filter_input(effective_input))
            if effective_input is not None:
                return self._invoke_func(func, effective_input)
            return self._invoke_func(func)
        return _call

    @staticmethod
    def _invoke_func(func: Callable[..., object], *args: object, **kwargs: object) -> object:
        if inspect.iscoroutinefunction(func):
            return run_sync(func(*args, **kwargs))
        return func(*args, **kwargs)

    def _publish_error(self, node, exc: Exception, category: ErrorCategory) -> None:
        self._publish_error_message(node, str(exc), category, exception_type=type(exc).__name__)

    def _publish_error_message(
        self,
        node,
        message: str,
        category: ErrorCategory,
        exception_type: Optional[str] = None,
    ) -> None:
        self.event_bus.publish(ErrorEvent(
            node_id=node.id,
            node_name=node.name,
            message=message,
            category=category,
            exception_type=exception_type,
        ))

    def _build_deps(
        self,
        intent: Intent,
        input_value: object | None,
    ) -> SupervisorDeps:
        deps = SupervisorDeps(
            oracle=self.oracle,
            compiler=self.compiler,
            event_bus=self.event_bus,
        )
        deps.input_provider = _make_input_provider(self, intent, input_value)
        return deps

class _IntentGraphContext:
    def __init__(self, deps: SupervisorDeps) -> None:
        self.deps = deps


def _make_input_provider(
    runtime: _IntentRuntime,
    intent: Intent,
    input_value: object | None,
) -> Callable[[Instance, IntentContext, Node, SubGraph], RuntimeMap]:
    def _provider(
        instance: Instance,
        context: IntentContext,
        node: Node,
        graph: SubGraph,
    ) -> RuntimeMap:
        return runtime._collect_builtins(intent, input_value)
    return _provider


class _NoOpAgent:
    """Sentinel agent that raises a clear error if the LLM slow path is invoked."""

    def __init__(self, event_bus=None):
        pass

    async def run(self, *args, **kwargs):
        raise RuntimeError(
            "No AI agent configured. Call configure(agent=...) to use LLM-backed intents, "
            "or only use @action-decorated functions (fast path)."
        )

    async def disconnect(self):
        pass


_RUNTIME: Optional[_IntentRuntime] = None


def configure(
    *,
    agent=None,
    name: str = "intent-lang",
    record: bool = True,
    event_bus: Optional[EventBus] = None,
    context: Optional[IntentContext] = None,
) -> None:
    global _RUNTIME
    if _RUNTIME is not None and agent is None and event_bus is None and context is None:
        _RUNTIME.name = name
        _RUNTIME._graph.name = name
        _RUNTIME.recorder = Recorder(graph_name=name) if record else None
        if _RUNTIME.recorder:
            _RUNTIME.recorder.attach(_RUNTIME.event_bus)
        _RUNTIME.new_world()
        return

    if agent is None:
        try:
            from intent_config import ConfigManager
            from intent_core import PydanticExecutor as PydanticAgent

            config = ConfigManager()
            agent = PydanticAgent(model=config.model, event_bus=event_bus)
        except Exception:
            agent = _NoOpAgent(event_bus=event_bus)

    _RUNTIME = _IntentRuntime(
        agent=agent,
        name=name,
        record=record,
        event_bus=event_bus,
        context=context,
    )
    _RUNTIME.new_world()


def get_runtime() -> _IntentRuntime:
    if _RUNTIME is None:
        raise RuntimeError("intent_lang is not configured. Call intent_lang.configure(agent=...).")
    return _RUNTIME


def _load_entry_info() -> tuple[str, str, str]:
    import __main__
    entry_path = getattr(__main__, "__file__", "")
    entry_name = Path(entry_path).stem if entry_path else ""
    doc = (__main__.__doc__ or "").strip()
    user_intent = _extract_user_intent(sys.argv[1:])
    return entry_name, doc, user_intent


def _extract_user_intent(args: list[str]) -> str:
    if not args:
        return ""
    if "--" in args:
        sep_index = args.index("--")
        return " ".join(args[sep_index + 1 :]).strip()
    start = 0
    for idx, arg in enumerate(args):
        if not arg.startswith("-"):
            start = idx
            break
    else:
        return ""
    return " ".join(args[start:]).strip()
