"""Tracing analysis projections.

This module is the shared tracing analysis layer. It accepts already-loaded
``EventRecord`` values and returns stable, typed projections:

- ``summary``: session-level counts and available ids
- ``evidence``: node/tool/report/evaluation audit evidence
- ``events``: filtered raw-event slices

Workspace lookup, active session fallback, and MTP exposure live in
``intent_claw`` wrappers. This module stays independent of Claw runtime state.

The implementation is split into two steps:

1. ``TraceIndexer`` folds records into a semantic ``TraceIndex``.
2. ``Tracing`` exposes a small set of typed projections from that index.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from intent_core.models.checkpoint import Checkpoint
from intent_core.models.event import ModelRequestEvent, ModelResponseEvent
from intent_core.tracing.history import request_prompt_text, response_text
from intent_core.tracing.jsonl import load_event_records
from intent_core.tracing.models import EventRecord, ParseError
from intent_core.tracing.reconstitute import reconstitute_event

JsonMap = dict[str, JsonValue]

_MAX_LIMIT = 200
_TEXT_LIMIT = 400
_VALUE_LIMIT = 1200


class TraceModel(BaseModel):
    """Strict Pydantic base for trace internals."""

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        extra="forbid",
        strict=True,
        validate_assignment=False,
    )


class FrozenTraceModel(TraceModel):
    """Immutable Pydantic base for value objects."""

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        extra="forbid",
        frozen=True,
        strict=True,
    )


class Tracing(TraceModel):
    """Loaded JSONL trace with reusable semantic projections."""

    session_id: str
    index: "TraceIndex"
    parse_errors: list[ParseError] = Field(default_factory=list)

    @classmethod
    def from_records(
        cls,
        session_id: str,
        records: list[EventRecord],
        *,
        parse_errors: list[ParseError] | None = None,
    ) -> "Tracing":
        resolved_session_id = session_id or _session_id_from_records(records)
        return cls(
            session_id=resolved_session_id,
            index=TraceIndexer.build(resolved_session_id, records),
            parse_errors=list(parse_errors or []),
        )

    @classmethod
    def from_jsonl(
        cls,
        path: str | Path,
        *,
        session_id: str | None = None,
    ) -> "Tracing":
        trace_path = Path(path)
        loaded = load_event_records(trace_path)
        records = list(loaded.records)
        resolved_session_id = session_id or _session_id_from_records(records) or trace_path.stem
        return cls.from_records(
            resolved_session_id,
            records,
            parse_errors=list(loaded.errors),
        )

    def summary(self) -> JsonMap:
        """Return a stable API response for session-level trace state."""
        return {
            "session_id": self.session_id,
            "summary": self._summary_counts(),
            "warnings": self._warnings(),
        }

    def evidence(
        self,
        *,
        node_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> JsonMap:
        """Return the common audit evidence for a session or one node."""
        filters = EvidenceFilter.from_inputs(
            node_id=node_id,
            limit=limit,
            offset=offset,
        )
        nodes = [
            node.to_item(self.index.tool_calls)
            for node in self.index.sorted_nodes()
            if not filters.node_id or node.node_id == filters.node_id
        ]
        tools = [
            tool.to_item()
            for tool in self.index.sorted_tool_calls()
            if not filters.node_id or tool.node_id == filters.node_id
        ]
        reports = [
            report.to_item()
            for report in self.index.reports
            if not filters.node_id or report.node_id == filters.node_id
        ]
        evaluations = self._evaluation_items(node_id=filters.node_id)
        nodes_page = _paginate(nodes, limit=filters.limit, offset=filters.offset)
        tools_page = _paginate(tools, limit=filters.limit, offset=filters.offset)
        reports_page = _paginate(reports, limit=filters.limit, offset=filters.offset)
        evaluations_page = _paginate(evaluations, limit=filters.limit, offset=filters.offset)
        return {
            "session_id": self.session_id,
            "filters": filters.public(),
            "summary": {
                **self._summary_counts(),
                "matched_nodes": len(nodes),
                "matched_tool_calls": len(tools),
                "matched_reports": len(reports),
                "matched_evaluations": len(evaluations),
            },
            "nodes": nodes_page,
            "tool_calls": tools_page,
            "reports": reports_page,
            "evaluations": evaluations_page,
            "warnings": self._warnings(),
        }

    def events(
        self,
        *,
        node_id: str | None = None,
        turn_id: str | None = None,
        event_types: list[str] | None = None,
        limit: int = 50,
        offset: int = 0,
        include_payload: bool = False,
    ) -> JsonMap:
        """Return filtered raw event slices from the loaded trace."""
        filters = EventFilter.from_inputs(
            node_id=node_id,
            turn_id=turn_id,
            event_types=event_types,
            limit=limit,
            offset=offset,
            include_payload=include_payload,
        )
        events = [
            event.to_item(include_payload=filters.include_payload)
            for event in self.index.events
            if filters.matches(event)
        ]
        page = _paginate(events, limit=filters.limit, offset=filters.offset)
        return {
            "session_id": self.session_id,
            "filters": filters.public(),
            "summary": {
                **self._summary_counts(),
                "matched_events": len(events),
                "returned_events": len(page),
            },
            "events": page,
            "warnings": self._warnings(),
        }

    def _summary_counts(self) -> JsonMap:
        if not self.index.event_count:
            return _empty_session_summary()
        return self.index.summary()

    def _warnings(self) -> list[str]:
        warnings = list(self.index.warnings)
        if not self.index.event_count:
            warnings.append(f"Session '{self.session_id}' has no readable event records.")
        if self.parse_errors:
            warnings.append(f"{len(self.parse_errors)} JSONL record(s) could not be parsed.")
        return warnings

    def _evaluation_items(self, *, node_id: str | None) -> list[JsonMap]:
        items: list[JsonMap] = []
        for evaluation in sorted(self.index.evals.values(), key=lambda item: (item.index, item.entity_id)):
            if node_id and evaluation.reviewed_node_id != node_id:
                continue
            node = self.index.nodes.get(evaluation.reviewed_node_id)
            node_item = (
                node.to_item(self.index.tool_calls)
                if node is not None
                else {
                    "tool_call_count": 0,
                    "report_count": 0,
                    "approval_verdicts": [],
                    "latest_output": {},
                }
            )
            tool_call_count = _int_value(node_item.get("tool_call_count", 0))
            report_count = _int_value(node_item.get("report_count", 0))
            items.append(
                {
                    "entity_id": evaluation.entity_id,
                    "reviewed_node_id": evaluation.reviewed_node_id,
                    "started_at": evaluation.started_at,
                    "completed_at": evaluation.completed_at,
                    "status": evaluation.status,
                    "turn_ids": list(evaluation.turn_ids),
                    "checkpoint_kind": evaluation.checkpoint_kind or None,
                    "checkpoint_title": evaluation.checkpoint_title or None,
                    "tool_call_count": tool_call_count,
                    "report_count": report_count,
                    "approval_verdicts": node_item.get("approval_verdicts", []),
                    "has_runtime_evidence": bool(tool_call_count or report_count),
                    "latest_output": node_item.get("latest_output", {}),
                }
            )
        return items


def _session_id_from_records(records: list[EventRecord]) -> str:
    for record in records:
        if record.session_id:
            return record.session_id
        value = record.data.get("session_id")
        if isinstance(value, str) and value:
            return value
    return ""


def _clamp_limit(limit: int) -> int:
    return max(0, min(limit, _MAX_LIMIT))


def _paginate(items: list[JsonMap], *, limit: int, offset: int) -> list[JsonMap]:
    if offset >= len(items):
        return []
    return items[offset:offset + limit] if limit else []


# ── Projection filters ──────────────────────────────────────────────


class EvidenceFilter(FrozenTraceModel):
    node_id: str
    limit: int
    offset: int

    @classmethod
    def from_inputs(
        cls,
        *,
        node_id: str | None,
        limit: int,
        offset: int,
    ) -> "EvidenceFilter":
        return cls(
            node_id=_clean_string(node_id),
            limit=_clamp_limit(limit),
            offset=max(0, offset),
        )

    def public(self) -> JsonMap:
        return {
            "node_id": self.node_id or None,
            "limit": self.limit,
            "offset": self.offset,
        }


class EventFilter(FrozenTraceModel):
    node_id: str
    turn_id: str
    event_types: list[str]
    limit: int
    offset: int
    include_payload: bool

    @classmethod
    def from_inputs(
        cls,
        *,
        node_id: str | None,
        turn_id: str | None,
        event_types: list[str] | None,
        limit: int,
        offset: int,
        include_payload: bool,
    ) -> "EventFilter":
        return cls(
            node_id=_clean_string(node_id),
            turn_id=_clean_string(turn_id),
            event_types=_dedupe_strings(event_types),
            limit=_clamp_limit(limit),
            offset=max(0, offset),
            include_payload=bool(include_payload),
        )

    def matches(self, event: "EventTrace") -> bool:
        return (
            (not self.event_types or event.event_type in self.event_types)
            and (not self.node_id or event.node_id == self.node_id)
            and (not self.turn_id or event.turn_id == self.turn_id)
        )

    def public(self) -> JsonMap:
        return {
            "node_id": self.node_id or None,
            "turn_id": self.turn_id or None,
            "event_types": list(self.event_types),
            "limit": self.limit,
            "offset": self.offset,
            "include_payload": self.include_payload,
        }


# ── General data coercion ───────────────────────────────────────────


def _dedupe_strings(values: list[str] | None) -> list[str]:
    seen: list[str] = []
    if not values:
        return seen
    for value in values:
        item = _clean_string(value)
        if item and item not in seen:
            seen.append(item)
    return seen


def _clean_string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _coerce_int(value: object, *, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def _int_value(value: object) -> int:
    return _coerce_int(value, default=0)


def _text(value: object, *, limit: int = _TEXT_LIMIT) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        compact = " ".join(value.split())
    else:
        compact = " ".join(repr(value).split())
    if len(compact) <= limit:
        return compact
    return compact[:limit] + "..."


def _compact(value: object, *, limit: int = _VALUE_LIMIT) -> JsonValue:
    if value is None:
        return None
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _text(value, limit=limit)
    if isinstance(value, dict):
        result: JsonMap = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 20:
                result["..."] = f"{len(value) - 20} more keys truncated"
                break
            result[str(key)] = _compact(item, limit=max(120, limit // 2))
        return result
    if isinstance(value, list):
        items = [_compact(item, limit=max(120, limit // 2)) for item in value[:20]]
        if len(value) > 20:
            items.append(f"... {len(value) - 20} more items truncated")
        return items
    return _text(value, limit=limit)


def _data(record: EventRecord) -> JsonMap:
    return {str(key): item for key, item in record.data.items()}


def _nested_data(data: JsonMap) -> JsonMap:
    nested = data.get("data")
    if not isinstance(nested, dict):
        return {}
    return {str(key): item for key, item in nested.items()}


def _checkpoint_payload(data: JsonMap) -> Checkpoint:
    return Checkpoint.model_validate(data["checkpoint"])


def _timestamp(record: EventRecord) -> str:
    if record.timestamp:
        return record.timestamp
    data = _data(record)
    nested_ts = _clean_string(_nested_data(data).get("timestamp"))
    return nested_ts or _clean_string(data.get("timestamp"))


def _ensure_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def _empty_session_summary() -> JsonMap:
    return {
        "session_found": False,
        "event_count": 0,
        "node_count": 0,
        "turn_count": 0,
        "tool_call_start_count": 0,
        "tool_call_complete_count": 0,
        "report_count": 0,
        "eval_count": 0,
        "success": None,
        "available_node_ids": [],
        "available_turn_ids": [],
    }


# ── Event summaries ────────────────────────────────────────────────


def _extract_agent_output(raw_output: object) -> JsonMap:
    payload = raw_output if isinstance(raw_output, dict) else {}
    message = _text(payload.get("message"))
    data = payload.get("data")
    output: JsonMap = {}
    if message:
        output["message"] = message
    if data not in (None, "", {}, []):
        output["data"] = _compact(data)
    error = _text(payload.get("error"))
    if error:
        output["error"] = error
    return output


def _execution_graph_summary(data: JsonMap) -> JsonMap:
    return {
        "execution_id": _clean_string(data.get("execution_id")),
        "event_name": _clean_string(data.get("event_name")),
        "kind": _clean_string(data.get("kind")),
        "phase": _clean_string(data.get("phase")),
        "entity_id": _clean_string(data.get("entity_id")),
        "node_id": _clean_string(data.get("node_id")),
        "label": _text(data.get("label")),
        "status": _clean_string(data.get("status")),
        "data": _compact(_nested_data(data)),
    }


def _tool_call_event_summary(data: JsonMap) -> JsonMap:
    return {
        "call_id": _clean_string(data.get("call_id")),
        "qualified_name": _clean_string(data.get("qualified_name")),
        "tool_name": _clean_string(data.get("tool_name")),
        "namespace": _clean_string(data.get("namespace")),
        "toolset": _clean_string(data.get("toolset")),
        "error": _text(data.get("error")),
    }


def _turn_start_summary(data: JsonMap) -> JsonMap:
    return {
        "turn_id": _clean_string(data.get("turn_id")),
        "agent_name": _clean_string(data.get("agent_name")),
        "user_prompt_excerpt": _text(data.get("user_prompt")),
    }


def _turn_complete_summary(data: JsonMap) -> JsonMap:
    return {
        "turn_id": _clean_string(data.get("turn_id")),
        "agent_name": _clean_string(data.get("agent_name")),
    }


def _node_approval_summary(data: JsonMap) -> JsonMap:
    return {
        "node_id": _clean_string(data.get("node_id")),
        "verdict": _clean_string(data.get("verdict")),
        "reviewer": _clean_string(data.get("reviewer")),
        "reasoning": _text(data.get("reasoning")),
    }


def _event_summary(event_type: str, data: JsonMap) -> JsonValue:
    if event_type == "ExecutionGraphEvent":
        return _execution_graph_summary(data)
    if event_type in {"MtpToolCallStartEvent", "MtpToolCallCompleteEvent"}:
        return _tool_call_event_summary(data)
    if event_type == "ConversationTurnStartEvent":
        return _turn_start_summary(data)
    if event_type == "ConversationTurnCompleteEvent":
        return _turn_complete_summary(data)
    if event_type == "NodeOutputEvent":
        return {"output": _extract_agent_output(data.get("output"))}
    if event_type == "NodeApprovalEvent":
        return _node_approval_summary(data)
    return _compact(data) if data else {}


# ── Semantic trace model ────────────────────────────────────────────


class NodeTrace(TraceModel):
    node_id: str
    index: int
    node_name: str = ""
    node_type: str = ""
    started_at: str = ""
    completed_at: str = ""
    status: str = ""
    output: JsonMap = Field(default_factory=dict)
    turn_ids: list[str] = Field(default_factory=list)
    eval_turn_ids: list[str] = Field(default_factory=list)
    tool_call_ids: list[str] = Field(default_factory=list)
    report_count: int = 0
    report_titles: list[str] = Field(default_factory=list)
    approval_verdicts: list[str] = Field(default_factory=list)
    eval_entities: list[str] = Field(default_factory=list)

    def to_item(self, tool_calls: dict[str, "ToolCallTrace"]) -> JsonMap:
        return {
            "node_id": self.node_id,
            "node_name": self.node_name,
            "node_type": self.node_type,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "status": self.status,
            "turn_ids": list(self.turn_ids),
            "eval_turn_ids": list(self.eval_turn_ids),
            "tool_call_count": len(self.tool_call_ids),
            "tool_calls": [
                tool_calls[call_id].qualified_name or tool_calls[call_id].tool_name
                for call_id in self.tool_call_ids
                if call_id in tool_calls
            ],
            "report_count": self.report_count,
            "report_titles": list(self.report_titles),
            "approval_verdicts": list(self.approval_verdicts),
            "eval_entities": list(self.eval_entities),
            "latest_output": dict(self.output),
        }


class TurnTrace(TraceModel):
    turn_id: str
    index: int
    agent_name: str = ""
    started_at: str = ""
    completed_at: str = ""
    node_id: str = ""
    review_target_node_id: str = ""
    user_prompt_excerpt: str = ""
    assistant_excerpt: str = ""
    tool_call_ids: list[str] = Field(default_factory=list)
    report_count: int = 0

    def to_item(self) -> JsonMap:
        return {
            "turn_id": self.turn_id,
            "agent_name": self.agent_name,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "node_id": self.node_id,
            "review_target_node_id": self.review_target_node_id or None,
            "user_prompt_excerpt": self.user_prompt_excerpt,
            "assistant_excerpt": self.assistant_excerpt,
            "tool_call_count": len(self.tool_call_ids),
            "report_count": self.report_count,
        }


class ToolCallTrace(TraceModel):
    call_id: str
    index: int
    node_id: str = ""
    turn_id: str = ""
    namespace: str = ""
    toolset: str = ""
    tool_name: str = ""
    qualified_name: str = ""
    infra_type: str = ""
    cwd: str = ""
    started_at: str = ""
    finished_at: str = ""
    status: str = "pending"
    duration_ms: int = 0
    error: str = ""
    args: JsonValue = None
    kwargs: JsonValue = None
    result: JsonValue = None

    def to_item(self) -> JsonMap:
        return {
            "call_id": self.call_id,
            "node_id": self.node_id or None,
            "turn_id": self.turn_id or None,
            "namespace": self.namespace,
            "toolset": self.toolset,
            "tool_name": self.tool_name,
            "qualified_name": self.qualified_name,
            "infra_type": self.infra_type,
            "cwd": self.cwd,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "args": _compact(self.args),
            "kwargs": _compact(self.kwargs),
            "result": _compact(self.result),
        }


class EvalTrace(TraceModel):
    entity_id: str
    index: int
    reviewed_node_id: str
    started_at: str = ""
    completed_at: str = ""
    status: str = ""
    turn_ids: list[str] = Field(default_factory=list)
    checkpoint_kind: str = ""
    checkpoint_title: str = ""


class ReportTrace(FrozenTraceModel):
    index: int
    timestamp: str
    node_id: str | None
    turn_id: str | None
    title: str
    kind: str
    content_excerpt: str

    def to_item(self) -> JsonMap:
        return {
            "timestamp": self.timestamp,
            "node_id": self.node_id,
            "turn_id": self.turn_id,
            "title": self.title,
            "kind": self.kind,
            "content_excerpt": self.content_excerpt,
        }


class EventTrace(FrozenTraceModel):
    index: int
    event_type: str
    timestamp: str
    node_id: str | None
    turn_id: str | None
    summary: JsonValue
    payload: JsonValue

    def to_item(self, *, include_payload: bool) -> JsonMap:
        item: JsonMap = {
            "event_type": self.event_type,
            "timestamp": self.timestamp,
            "node_id": self.node_id,
            "turn_id": self.turn_id,
            "summary": self.summary,
        }
        if include_payload:
            item["payload"] = self.payload
        return item


class TraceIndex(TraceModel):
    session_id: str
    event_count: int = 0
    nodes: dict[str, NodeTrace] = Field(default_factory=dict)
    turns: dict[str, TurnTrace] = Field(default_factory=dict)
    tool_calls: dict[str, ToolCallTrace] = Field(default_factory=dict)
    reports: list[ReportTrace] = Field(default_factory=list)
    evals: dict[str, EvalTrace] = Field(default_factory=dict)
    events: list[EventTrace] = Field(default_factory=list)
    success: bool | None = None
    error_message: str = ""
    warnings: list[str] = Field(default_factory=list)
    counts: Counter[str] = Field(default_factory=Counter)

    def node(self, node_id: str, index: int) -> NodeTrace:
        node = self.nodes.get(node_id)
        if node is None:
            node = NodeTrace(node_id=node_id, index=index)
            self.nodes[node_id] = node
        return node

    def turn(self, turn_id: str, index: int) -> TurnTrace:
        turn = self.turns.get(turn_id)
        if turn is None:
            turn = TurnTrace(turn_id=turn_id, index=index)
            self.turns[turn_id] = turn
        return turn

    def tool_call(self, call_id: str, index: int) -> ToolCallTrace:
        existing_key = call_id
        tool = self.tool_calls.get(existing_key)
        if tool is None:
            tool = ToolCallTrace(call_id=call_id or f"call-{index}", index=index)
            self.tool_calls[tool.call_id] = tool
        return tool

    def evaluation(self, entity_id: str, reviewed_node_id: str, index: int) -> EvalTrace:
        evaluation = self.evals.get(entity_id)
        if evaluation is None:
            evaluation = EvalTrace(
                entity_id=entity_id,
                reviewed_node_id=reviewed_node_id,
                index=index,
            )
            self.evals[entity_id] = evaluation
        return evaluation

    def attach_tool(self, call_id: str, node_id: str, turn_id: str) -> None:
        if node_id:
            _ensure_unique(self.node(node_id, len(self.events)).tool_call_ids, call_id)
        if turn_id:
            _ensure_unique(self.turn(turn_id, len(self.events)).tool_call_ids, call_id)

    def sorted_nodes(self) -> list[NodeTrace]:
        return sorted(self.nodes.values(), key=lambda item: (item.index, item.node_id))

    def sorted_node_ids(self) -> list[str]:
        return [item.node_id for item in self.sorted_nodes()]

    def sorted_turns(self) -> list[TurnTrace]:
        return sorted(self.turns.values(), key=lambda item: (item.index, item.turn_id))

    def sorted_tool_calls(self) -> list[ToolCallTrace]:
        return sorted(self.tool_calls.values(), key=lambda item: (item.index, item.call_id))

    def summary(self) -> JsonMap:
        return {
            "session_found": True,
            "event_count": self.event_count,
            "node_count": len(self.nodes),
            "turn_count": len(self.turns),
            "tool_call_start_count": self.counts.get("MtpToolCallStartEvent", 0),
            "tool_call_complete_count": self.counts.get("MtpToolCallCompleteEvent", 0),
            "report_count": len(self.reports),
            "eval_count": len(self.evals),
            "eval_event_count": sum(
                1
                for event in self.events
                if event.event_type == "ExecutionGraphEvent"
                and isinstance(event.summary, dict)
                and event.summary.get("kind") == "eval"
            ),
            "success": self.success,
            "error_message": self.error_message or None,
            "available_node_ids": self.sorted_node_ids(),
            "available_turn_ids": [turn.turn_id for turn in self.sorted_turns()],
        }


# ── Index construction ──────────────────────────────────────────────


class TraceCursor(TraceModel):
    node_id: str = ""
    turn_id: str = ""
    active_eval_node_id: str = ""


class IncomingEvent(FrozenTraceModel):
    index: int
    event_type: str
    timestamp: str
    data: JsonMap

    @classmethod
    def from_record(cls, index: int, record: EventRecord) -> "IncomingEvent":
        return cls(
            index=index,
            event_type=record.event_type,
            timestamp=_timestamp(record),
            data=_data(record),
        )


class Attribution(TraceModel):
    node_id: str
    turn_id: str


class TraceIndexer:
    """Fold ordered event records into trace entities.

    ``TraceCursor`` captures stream context that individual events often omit:
    the current node, current turn, and currently running eval target.
    """

    def __init__(self, session_id: str, records: list[EventRecord]) -> None:
        self.index = TraceIndex(session_id=session_id, event_count=len(records))
        self.cursor = TraceCursor()

    @classmethod
    def build(cls, session_id: str, records: list[EventRecord]) -> TraceIndex:
        indexer = cls(session_id, records)
        indexer.run(records)
        return indexer.index

    def run(self, records: list[EventRecord]) -> None:
        for raw_index, record in enumerate(records):
            event = IncomingEvent.from_record(raw_index, record)
            attribution = Attribution(
                node_id=self.cursor.node_id,
                turn_id=self.cursor.turn_id,
            )
            if not self._dispatch(event, attribution):
                continue
            self._record_event(event, attribution)

    def _dispatch(self, event: IncomingEvent, attribution: Attribution) -> bool:
        if event.event_type == "ExecutionGraphEvent":
            return self._handle_execution_graph(event, attribution)
        if event.event_type == "NodeStartEvent":
            return self._handle_node_start(event, attribution)
        if event.event_type == "NodeOutputEvent":
            return self._handle_node_output(event, attribution)
        if event.event_type == "NodeApprovalEvent":
            return self._handle_node_approval(event, attribution)
        if event.event_type == "ConversationTurnStartEvent":
            return self._handle_turn_start(event, attribution)
        if event.event_type == "ConversationTurnCompleteEvent":
            return self._handle_turn_complete(event, attribution)
        if event.event_type in {"ModelRequestEvent", "ModelResponseEvent"}:
            return self._handle_model_message(event, attribution)
        if event.event_type == "MtpToolCallStartEvent":
            return self._handle_tool_start(event, attribution)
        if event.event_type == "MtpToolCallCompleteEvent":
            return self._handle_tool_complete(event, attribution)
        if event.event_type == "CheckpointSubmittedEvent":
            return self._handle_checkpoint_submitted(event, attribution)
        if event.event_type == "ExecutionCompleteEvent":
            return self._handle_execution_complete(event, attribution)
        if event.event_type == "ExecutionResultEvent":
            return self._handle_execution_result(event, attribution)
        return True

    def _record_event(self, event: IncomingEvent, attribution: Attribution) -> None:
        self.index.counts[event.event_type] += 1
        self.index.events.append(
            EventTrace(
                index=event.index,
                event_type=event.event_type,
                timestamp=event.timestamp,
                node_id=attribution.node_id or None,
                turn_id=attribution.turn_id or None,
                summary=_event_summary(event.event_type, event.data),
                payload=_compact(event.data),
            )
        )

    def _handle_execution_graph(self, event: IncomingEvent, attribution: Attribution) -> bool:
        data = event.data
        graph_data = _nested_data(data)
        kind = _clean_string(data.get("kind"))
        phase = _clean_string(data.get("phase"))
        entity_id = _clean_string(data.get("entity_id"))
        graph_node_id = _clean_string(data.get("node_id"))
        if graph_node_id:
            attribution.node_id = graph_node_id

        if kind == "node" and graph_node_id:
            self._apply_graph_node(event, attribution, graph_node_id, graph_data, phase)
        elif kind == "tool":
            self._apply_graph_tool(event, graph_node_id, graph_data, entity_id, phase)
        elif kind == "eval" and entity_id:
            self._apply_graph_eval(event, attribution, graph_node_id, graph_data, entity_id, phase, data)
        return True

    def _apply_graph_node(
        self,
        event: IncomingEvent,
        attribution: Attribution,
        node_id: str,
        graph_data: JsonMap,
        phase: str,
    ) -> None:
        node = self.index.node(node_id, event.index)
        node.node_name = node.node_name or _text(event.data.get("label"))
        node.node_type = node.node_type or _clean_string(graph_data.get("node_type"))
        node.status = _clean_string(event.data.get("status")) or node.status
        if phase == "started" and not node.started_at:
            node.started_at = event.timestamp
        if phase == "completed":
            node.completed_at = event.timestamp
        self.cursor.node_id = node_id
        attribution.node_id = node_id

    def _apply_graph_tool(
        self,
        event: IncomingEvent,
        graph_node_id: str,
        graph_data: JsonMap,
        entity_id: str,
        phase: str,
    ) -> None:
        call_id = _clean_string(graph_data.get("call_id")) or entity_id
        tool = self.index.tool_call(call_id, event.index)
        self._fill_tool_identity(
            tool,
            graph_data,
            node_id=graph_node_id or self.cursor.active_eval_node_id or self.cursor.node_id,
            turn_id=self.cursor.turn_id,
        )
        self._fill_tool_args(tool, graph_data)
        if phase == "started" and not tool.started_at:
            tool.started_at = event.timestamp
            tool.status = "running"
        if phase == "completed":
            tool.finished_at = event.timestamp
            tool.duration_ms = max(tool.duration_ms, _int_value(graph_data.get("duration_ms")))
            tool.error = tool.error or _text(graph_data.get("error"))
            tool.result = tool.result if tool.result is not None else graph_data.get("result")
            tool.status = "error" if tool.error else "done"
        self.index.attach_tool(tool.call_id, tool.node_id, tool.turn_id)

    def _apply_graph_eval(
        self,
        event: IncomingEvent,
        attribution: Attribution,
        graph_node_id: str,
        graph_data: JsonMap,
        entity_id: str,
        phase: str,
        data: JsonMap,
    ) -> None:
        reviewed_node_id = graph_node_id or entity_id.removeprefix("eval:")
        evaluation = self.index.evaluation(entity_id, reviewed_node_id, event.index)
        evaluation.status = _clean_string(data.get("status")) or evaluation.status
        evaluation.checkpoint_kind = _clean_string(graph_data.get("checkpoint_kind")) or evaluation.checkpoint_kind
        evaluation.checkpoint_title = _text(graph_data.get("checkpoint_title")) or evaluation.checkpoint_title
        if phase == "started" and not evaluation.started_at:
            evaluation.started_at = event.timestamp
        if phase == "completed":
            evaluation.completed_at = event.timestamp
        self.cursor.active_eval_node_id = reviewed_node_id if phase == "started" else ""
        attribution.node_id = reviewed_node_id
        _ensure_unique(self.index.node(reviewed_node_id, event.index).eval_entities, entity_id)

    def _handle_node_start(self, event: IncomingEvent, attribution: Attribution) -> bool:
        node_id = _clean_string(event.data.get("node_id"))
        if not node_id:
            return True
        node = self.index.node(node_id, event.index)
        node.node_name = node.node_name or _clean_string(event.data.get("node_name"))
        node.node_type = node.node_type or _clean_string(event.data.get("node_type"))
        if not node.started_at:
            node.started_at = event.timestamp
        self.cursor.node_id = node_id
        attribution.node_id = node_id
        return True

    def _handle_node_output(self, event: IncomingEvent, attribution: Attribution) -> bool:
        node_id = _clean_string(event.data.get("node_id")) or self.cursor.node_id
        if node_id:
            self.index.node(node_id, event.index).output = _extract_agent_output(event.data.get("output"))
            attribution.node_id = node_id
        return True

    def _handle_node_approval(self, event: IncomingEvent, attribution: Attribution) -> bool:
        node_id = _clean_string(event.data.get("node_id"))
        if node_id:
            verdict = _clean_string(event.data.get("verdict"))
            _ensure_unique(self.index.node(node_id, event.index).approval_verdicts, verdict)
            attribution.node_id = node_id
        return True

    def _handle_turn_start(self, event: IncomingEvent, attribution: Attribution) -> bool:
        turn_id = _clean_string(event.data.get("turn_id"))
        if not turn_id:
            return True

        review_target = self.cursor.active_eval_node_id
        effective_node = review_target or self.cursor.node_id
        turn = self.index.turn(turn_id, event.index)
        turn.agent_name = turn.agent_name or _clean_string(event.data.get("agent_name"))
        turn.started_at = turn.started_at or event.timestamp
        turn.node_id = turn.node_id or effective_node
        turn.review_target_node_id = turn.review_target_node_id or review_target
        turn.user_prompt_excerpt = _text(event.data.get("user_prompt"))

        self.cursor.turn_id = turn_id
        attribution.turn_id = turn_id
        attribution.node_id = effective_node

        if effective_node:
            node = self.index.node(effective_node, event.index)
            target = node.eval_turn_ids if review_target else node.turn_ids
            _ensure_unique(target, turn_id)
        if review_target:
            self._attach_turn_to_active_eval(review_target, turn_id)
        return True

    def _attach_turn_to_active_eval(self, reviewed_node_id: str, turn_id: str) -> None:
        for evaluation in self.index.evals.values():
            if evaluation.reviewed_node_id == reviewed_node_id and not evaluation.completed_at:
                _ensure_unique(evaluation.turn_ids, turn_id)

    def _handle_turn_complete(self, event: IncomingEvent, attribution: Attribution) -> bool:
        turn_id = _clean_string(event.data.get("turn_id"))
        if not turn_id:
            return True
        turn = self.index.turn(turn_id, event.index)
        turn.agent_name = turn.agent_name or _clean_string(event.data.get("agent_name"))
        turn.completed_at = turn.completed_at or event.timestamp
        attribution.turn_id = turn_id
        attribution.node_id = turn.review_target_node_id or turn.node_id
        if self.cursor.turn_id == turn_id:
            self.cursor.turn_id = ""
        return True

    def _handle_model_message(self, event: IncomingEvent, attribution: Attribution) -> bool:
        message = reconstitute_event(event.event_type, event.data)
        if not isinstance(message, (ModelRequestEvent, ModelResponseEvent)):
            return False
        turn = self.index.turn(message.turn_id, event.index)
        turn.agent_name = turn.agent_name or message.agent_name
        if isinstance(message, ModelRequestEvent):
            prompt = request_prompt_text(message)
            if prompt:
                turn.user_prompt_excerpt = _text(prompt)
        else:
            assistant = response_text(message)
            if assistant:
                turn.assistant_excerpt = _text(assistant)
        attribution.turn_id = message.turn_id
        attribution.node_id = turn.review_target_node_id or turn.node_id or self.cursor.node_id
        return True

    def _handle_tool_start(self, event: IncomingEvent, attribution: Attribution) -> bool:
        tool = self.index.tool_call(_clean_string(event.data.get("call_id")), event.index)
        self._fill_tool_identity(
            tool,
            event.data,
            node_id=self.cursor.active_eval_node_id or self.cursor.node_id,
            turn_id=self.cursor.turn_id,
        )
        tool.args = event.data.get("args")
        tool.kwargs = event.data.get("kwargs")
        tool.started_at = tool.started_at or event.timestamp
        tool.status = "running"
        self.index.attach_tool(tool.call_id, tool.node_id, tool.turn_id)
        attribution.node_id = tool.node_id or attribution.node_id
        return True

    def _handle_tool_complete(self, event: IncomingEvent, attribution: Attribution) -> bool:
        tool = self.index.tool_call(_clean_string(event.data.get("call_id")), event.index)
        self._fill_tool_identity(
            tool,
            event.data,
            node_id=self.cursor.active_eval_node_id or self.cursor.node_id,
            turn_id=self.cursor.turn_id,
        )
        self._fill_tool_args(tool, event.data)
        tool.result = event.data.get("result")
        tool.error = _text(event.data.get("error"))
        tool.duration_ms = _int_value(event.data.get("duration_ms"))
        tool.finished_at = tool.finished_at or event.timestamp
        tool.status = "error" if tool.error else "done"
        self.index.attach_tool(tool.call_id, tool.node_id, tool.turn_id)
        attribution.node_id = tool.node_id or attribution.node_id
        return True

    def _fill_tool_identity(
        self,
        tool: ToolCallTrace,
        data: JsonMap,
        *,
        node_id: str,
        turn_id: str,
    ) -> None:
        tool.node_id = tool.node_id or node_id
        tool.turn_id = tool.turn_id or turn_id
        tool.namespace = tool.namespace or _clean_string(data.get("namespace"))
        tool.toolset = tool.toolset or _clean_string(data.get("toolset"))
        tool.tool_name = tool.tool_name or _clean_string(data.get("tool_name"))
        tool.qualified_name = tool.qualified_name or _clean_string(data.get("qualified_name"))
        tool.infra_type = tool.infra_type or _clean_string(data.get("infra_type"))
        tool.cwd = tool.cwd or _clean_string(data.get("cwd"))

    def _fill_tool_args(self, tool: ToolCallTrace, data: JsonMap) -> None:
        tool.args = tool.args if tool.args is not None else data.get("args")
        tool.kwargs = tool.kwargs if tool.kwargs is not None else data.get("kwargs")

    def _handle_checkpoint_submitted(self, event: IncomingEvent, attribution: Attribution) -> bool:
        checkpoint = _checkpoint_payload(event.data)
        source_node_id = checkpoint.source_node_id.strip()
        report_node_id = self.cursor.active_eval_node_id or source_node_id or self.cursor.node_id
        report_turn_id = self.cursor.turn_id
        title = _text(checkpoint.title)
        item = ReportTrace(
            index=event.index,
            timestamp=event.timestamp,
            node_id=report_node_id or None,
            turn_id=report_turn_id or None,
            title=title,
            kind=checkpoint.kind.strip() or "checkpoint",
            content_excerpt=_text(checkpoint.content),
        )
        self.index.reports.append(item)
        if report_node_id:
            node = self.index.node(report_node_id, event.index)
            node.report_count += 1
            _ensure_unique(node.report_titles, title)
        if report_turn_id:
            self.index.turn(report_turn_id, event.index).report_count += 1
        attribution.node_id = report_node_id or attribution.node_id
        return True

    def _handle_execution_complete(self, event: IncomingEvent, attribution: Attribution) -> bool:
        self._apply_success(event.data)
        self.index.error_message = _text(event.data.get("error_message"))
        return True

    def _handle_execution_result(self, event: IncomingEvent, attribution: Attribution) -> bool:
        self._apply_success(event.data)
        if not self.index.error_message:
            self.index.error_message = (
                _text(event.data.get("message")) or _text(event.data.get("error_message"))
            )
        return True

    def _apply_success(self, data: JsonMap) -> None:
        if data.get("success") is True:
            self.index.success = True
        elif data.get("success") is False:
            self.index.success = False


__all__ = [
    "JsonMap",
    "Tracing",
]
