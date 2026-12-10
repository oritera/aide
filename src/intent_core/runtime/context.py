"""
IntentContext - runtime data and model outputs.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_serializer
from mtp.runtime import Instance
from intent_config.paths import AIDE_WORKSPACE_DIRNAME
from intent_core.models.types import ModelTypeMap, NodeOutputMap, RuntimeMap, RuntimeOutputs, RuntimeValue
from intent_core.runtime.instance_port import RuntimeInstance
from intent_core.tracing.tracer import Tracer


class IntentContext(BaseModel):
    """Intent runtime context for node execution."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    outputs: RuntimeOutputs = Field(default_factory=dict)  # node_id -> {output_name: value}
    heap: RuntimeMap = Field(default_factory=dict)  # APG context heap: variable_name -> value
    models: ModelTypeMap = Field(default_factory=dict, exclude=True)
    user_intent: str | None = Field(default=None)
    world_rule: str | None = Field(default=None)
    instance: RuntimeInstance | None = Field(default=None, exclude=True)
    tracer: Tracer | None = Field(default=None, exclude=True)
    node_stack: list[str] = Field(default_factory=list, exclude=True)
    current_node_id: str | None = Field(default=None, exclude=True)
    mailbox: dict[str, object] = Field(default_factory=dict, exclude=True)

    # ── Mailbox: unified one-shot inter-node messaging ────────────────

    def put(self, key: str, value: object) -> None:
        """Write a one-shot message. The next ``take()`` consumes and clears it."""
        self.mailbox[key] = value

    def take(self, key: str) -> object | None:
        """Consume and return a one-shot message. Returns ``None`` if absent."""
        return self.mailbox.pop(key, None)

    def peek(self, key: str) -> object | None:
        """Read (without consuming) a one-shot message. Returns ``None`` if absent."""
        return self.mailbox.get(key)

    def append(self, key: str, item: object) -> None:
        """Append an item to a list-valued mailbox slot (queue semantics)."""
        bucket = self.mailbox.setdefault(key, [])
        if not isinstance(bucket, list):
            bucket = [bucket]
            self.mailbox[key] = bucket
        bucket.append(item)

    def take_list(self, key: str) -> list:
        """Consume and return a list-valued mailbox slot. Returns ``[]`` if absent."""
        value = self.mailbox.pop(key, None)
        if value is None:
            return []
        return list(value) if isinstance(value, list) else [value]

    def peek_list(self, key: str) -> list:
        """Read (without consuming) a list-valued mailbox slot. Returns ``[]`` if absent."""
        value = self.mailbox.get(key)
        if value is None:
            return []
        return list(value) if isinstance(value, list) else [value]

    # ── Pause: generic deferred-pause mechanism ────────────────────────

    _PAUSE_KEY: str = "_pause_requested"

    def request_pause(self, reason: str = "pause") -> None:
        """Request that the FSM suspend after the current node completes."""
        self.mailbox[self._PAUSE_KEY] = reason

    def consume_pause(self) -> str | None:
        """Consume and return the pause reason, or ``None`` if no pause pending."""
        value = self.mailbox.pop(self._PAUSE_KEY, None)
        return str(value) if value is not None else None

    # ── Convenience wrappers (delegate to mailbox) ────────────────────

    def add_user_input(self, text: str) -> None:
        """添加用户输入到待处理列表"""
        self.append("pending_inputs", text)

    def take_pending_inputs(self) -> list[str]:
        """取出并清空所有待处理的用户输入"""
        return [str(v) for v in self.take_list("pending_inputs")]

    # ── Node outputs ──────────────────────────────────────────────────

    def set_output(self, name: str, value: RuntimeValue) -> None:
        node_id = self.current_node_id or self.last_node() or "world"
        if not node_id:
            return
        if node_id not in self.node_stack:
            self.node_stack.append(node_id)
        node_outputs = self.outputs.setdefault(node_id, {})
        node_outputs[name] = value

    def get_output(self, name: str) -> RuntimeValue | None:
        for node_id in reversed(self.node_stack):
            node_outputs = self.outputs.get(node_id)
            if node_outputs and name in node_outputs:
                return node_outputs[name]
        for node_outputs in reversed(list(self.outputs.values())):
            if name in node_outputs:
                return node_outputs[name]
        return None

    def last(self) -> NodeOutputMap | None:
        last_node = self.last_node()
        if not last_node:
            return None
        return self.outputs.get(last_node)

    # ── Scalar setters ────────────────────────────────────────────────

    def set_world_rule(self, rule: str) -> None:
        self.world_rule = rule

    def set_user_intent(self, text: str) -> None:
        self.user_intent = text

    # ── Navigation ────────────────────────────────────────────────────

    def last_output_name(self) -> str | None:
        return self.last_node()

    def last_node_outputs(self, *, include_current: bool = True) -> NodeOutputMap:
        if include_current:
            node_id = self.last_node()
        else:
            node_id = self.previous_node()
        if not node_id:
            return {}
        return dict(self.outputs.get(node_id, {}))

    def previous_node(self) -> str | None:
        if len(self.node_stack) < 2:
            return None
        return self.node_stack[-2]

    def heap_keys(self) -> list[str]:
        """Return all keys available in the heap (both context heap and instance heap)."""
        keys = set(self.heap.keys())
        if self.instance:
            keys.update(self.instance.heap.keys())
        return list(keys)

    def clear(self) -> None:
        self.outputs.clear()
        self.models.clear()
        self.user_intent = None
        self.world_rule = None
        self.mailbox.clear()
        self.node_stack.clear()
        self.instance = None
        self.current_node_id = None

    def snapshot(self) -> RuntimeMap:
        data: RuntimeMap = self.model_dump()
        if self.instance:
            # 序列化 heap 中的 Pydantic 模型
            data["heap"] = self._serialize_value(dict(self.instance.heap))
        return data

    def build_python_instance(self, instance: RuntimeInstance | None = None) -> RuntimeInstance:
        if instance is None:
            instance = self.instance
        if instance is None:
            instance = Instance()
        self.instance = instance

        return instance

    def init_tracer(
        self,
        graph_name: str,
        *,
        session_id: str | None = None,
        base_dir: str | None = None,
        pattern: str = "*.jsonl",
        load_limit: int = 3,
    ) -> Tracer:
        tracer = Tracer(
            graph_name=graph_name,
            base_dir=Path(base_dir) if base_dir else Path(AIDE_WORKSPACE_DIRNAME),
            session_id=session_id,
            pattern=pattern,
            load_limit=load_limit,
        )
        tracer.load()
        self.tracer = tracer
        return tracer

    def push_node(self, node_id: str) -> None:
        self.node_stack.append(node_id)

    def last_node(self) -> str | None:
        if not self.node_stack:
            return None
        return self.node_stack[-1]

    def execution_path(self) -> list[str]:
        return list(self.node_stack)

    @field_serializer("outputs")
    def _dump_outputs(self, outputs: RuntimeOutputs) -> RuntimeMap:
        serialized: RuntimeMap = {}
        for node_id, node_outputs in outputs.items():
            if not isinstance(node_outputs, dict):
                serialized[node_id] = node_outputs
                continue
            serialized_node: NodeOutputMap = {}
            for key, value in node_outputs.items():
                if isinstance(value, BaseModel):
                    serialized_node[key] = value.model_dump()
                else:
                    serialized_node[key] = value
            serialized[node_id] = serialized_node
        return serialized

    @field_serializer("heap")
    def _dump_heap(self, heap: RuntimeMap) -> RuntimeMap:
        """Serialize heap values, converting Pydantic models to dicts for JSONB storage."""
        return self._serialize_value(heap)

    def _serialize_value(self, value: RuntimeValue) -> RuntimeValue:
        """Recursively serialize a value, handling Pydantic models."""
        if isinstance(value, BaseModel):
            return value.model_dump()
        if isinstance(value, dict):
            return {k: self._serialize_value(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._serialize_value(item) for item in value]
        return value


