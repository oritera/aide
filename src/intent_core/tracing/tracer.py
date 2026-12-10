"""Tracing helpers over canonical session JSONL files."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from pydantic import BaseModel, Field
from intent_config.paths import AIDE_WORKSPACE_DIRNAME

from intent_core.models.agent import BlockingRecord
from intent_core.models.event import MtpToolCallCompleteEvent, MtpToolCallStartEvent, NodeStartEvent
from intent_core.tracing.jsonl import load_event_records
from intent_core.tracing.models import EventRecord, ParseError, safe_session_name
from mtp.runtime import BlockingOutput


class Snapshot(BaseModel):
    """Single JSONL snapshot."""

    path: Path
    graph_name: str | None = None
    events: list[EventRecord] = Field(default_factory=list)
    errors: list[ParseError] = Field(default_factory=list)
    loaded: bool = False

    def load(self) -> list[EventRecord]:
        loaded = load_event_records(self.path)
        self.events = list(loaded.records)
        self.errors = list(loaded.errors)
        self.loaded = True
        return self.events

    def iter_events(self) -> Iterable[EventRecord]:
        if not self.loaded:
            self.load()
        return iter(self.events)


class Tracer(BaseModel):
    """Manage snapshots backed by canonical session JSONL files."""

    graph_name: str
    base_dir: Path = Field(default_factory=lambda: Path(AIDE_WORKSPACE_DIRNAME))
    session_id: str | None = None
    pattern: str = "*.jsonl"
    load_limit: int = 3
    snapshots: list[Snapshot] = Field(default_factory=list)

    def scan(self) -> list[Snapshot]:
        files = self._collect_snapshot_files()
        self.snapshots = [
            Snapshot(path=path, graph_name=self.graph_name)
            for path in files
        ]
        return self.snapshots

    def add(self, path: Path) -> Snapshot:
        snapshot = Snapshot(path=path, graph_name=self.graph_name)
        self.snapshots.append(snapshot)
        return snapshot

    def load(self, limit: int | None = None) -> list[Snapshot]:
        snapshots = self.scan()
        if not snapshots:
            return self.snapshots
        active_limit = self.load_limit if limit is None else limit
        if active_limit > 0:
            for snap in snapshots[-active_limit:]:
                snap.load()
        return self.snapshots

    def latest(self) -> Snapshot | None:
        if not self.snapshots:
            self.scan()
        return self.snapshots[-1] if self.snapshots else None

    def errors(self, *, snapshot: Snapshot | None = None) -> list[ParseError]:
        target = snapshot or self.latest()
        if target is None:
            return []
        if not target.loaded:
            target.load()
        return list(target.errors)

    def events(
        self,
        *,
        snapshot: Snapshot | None = None,
        event_type: str | None = None,
    ) -> list[EventRecord]:
        if snapshot is None:
            if not self.snapshots:
                self.load()
            snapshots = self.snapshots
        else:
            snapshots = [snapshot]

        collected: list[EventRecord] = []
        for snap in snapshots:
            for event in snap.iter_events():
                if event_type and event.event_type != event_type:
                    continue
                collected.append(event)
        return collected

    def find_block(
        self,
        *,
        success: bool | None = True,
        tool_name: str = "python_exec",
        node_id: str | None = None,
        snapshot: Snapshot | None = None,
        limit: int | None = None,
    ) -> list[BlockingRecord]:
        events = self.events(snapshot=snapshot)
        last_node_id: str | None = None
        tool_calls: dict[str, tuple[str | None, MtpToolCallStartEvent]] = {}

        records: list[BlockingRecord] = []
        for event in events:
            if event.event_type == "NodeStartEvent":
                node = NodeStartEvent.model_validate(event.data)
                last_node_id = node.node_id
                continue

            if event.event_type == "MtpToolCallStartEvent":
                call = MtpToolCallStartEvent.model_validate(event.data)
                if call.tool_name != tool_name:
                    continue
                tool_calls[call.call_id] = (last_node_id, call)
                continue

            if event.event_type != "MtpToolCallCompleteEvent":
                continue

            result = MtpToolCallCompleteEvent.model_validate(event.data)
            if result.tool_name != tool_name:
                continue
            call_bundle = tool_calls.get(result.call_id)
            if call_bundle is None:
                continue
            call_node_id, call = call_bundle
            if node_id is not None and call_node_id != node_id:
                continue

            output = BlockingOutput.model_validate(result.result)
            if success is not None:
                is_success = output.traceback is None
                if is_success != success:
                    continue

            code = ""
            if isinstance(call.kwargs, dict):
                raw_code = call.kwargs.get("code")
                if isinstance(raw_code, str):
                    code = raw_code
            records.append(BlockingRecord(
                tool_call_id=result.call_id,
                turn_id=None,
                code=code or "",
                output=output,
            ))

        if limit is not None and limit >= 0:
            return records[:limit]
        return records

    def _collect_snapshot_files(self) -> list[Path]:
        candidates: list[Path] = []
        seen: set[Path] = set()

        if not self.base_dir.exists():
            return candidates

        if self.session_id:
            session_path = self.base_dir / f"{safe_session_name(self.session_id)}.jsonl"
            if session_path.exists():
                return [session_path]
            return candidates

        for path in self.base_dir.glob(self.pattern):
            if not path.is_file() or path.suffix != ".jsonl":
                continue
            if not self._matches_graph(path):
                continue
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            candidates.append(path)

        return sorted(candidates, key=lambda path: path.stat().st_mtime)

    def _matches_graph(self, path: Path) -> bool:
        try:
            events = load_event_records(path).records
        except FileNotFoundError:
            return False
        for event in events:
            if self._event_matches_graph(event):
                return True
        return False

    def _event_matches_graph(self, event: EventRecord) -> bool:
        data = event.data
        graph_name = self._string_value(data.get("graph_name"))
        if graph_name == self.graph_name:
            return True

        nested = data.get("data")
        if isinstance(nested, dict) and self._string_value(nested.get("graph_name")) == self.graph_name:
            return True

        if event.event_type == "ExecutionGraphEvent":
            return self._string_value(data.get("label")) == self.graph_name
        return False

    @staticmethod
    def _string_value(value: object) -> str:
        return value if isinstance(value, str) else ""
