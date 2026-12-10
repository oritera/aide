"""AOP Envelope service backed by Aide workspaces and the execution gateway."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from google.protobuf.json_format import MessageToDict, MessageToJson, Parse, ParseDict

from intent_claw.models.execution import ExecutionRequest
from intent_core.aop import (
    AOPEmitter,
    chat_pb2,
    content_pb2,
    envelope_pb2,
    event_pb2,
    protocol_pb2,
    unwrap_core,
    wrap,
)
from intent_core.tracing.models import EventRecord


class AOPService:
    """Route core AOP namespace messages over the shared Envelope contract."""

    def __init__(self, workspace_manager, gateway, event_bus, request_journal_path: Path | None = None) -> None:
        self._workspaces = workspace_manager
        self._gateway = gateway
        self._events = event_bus
        self._turns: dict[tuple[str, str], asyncio.Task[object]] = {}
        self._requests: dict[str, tuple[str, bytes, bytes]] = {}
        if request_journal_path is None:
            data_root = getattr(getattr(getattr(workspace_manager, "config", None), "claw", None), "data_root", None)
            if data_root:
                request_journal_path = Path(data_root).expanduser() / "intent.db"
        self._request_journal = _RequestJournal(request_journal_path) if request_journal_path is not None else None

    async def dispatch(self, envelope: envelope_pb2.Envelope) -> AsyncIterator[envelope_pb2.Envelope]:
        if not envelope.id:
            yield self._error("", "INVALID_ARGUMENT", "envelope id is required")
            return
        try:
            message = unwrap_core(envelope)
        except ValueError as exc:
            yield self._error(envelope.id, "UNSUPPORTED_NAMESPACE", str(exc))
            return

        kind = message.WhichOneof("message")
        if kind == "open_session_request":
            response = await self.open_session(envelope.id, message.open_session_request)
            yield self._reply(envelope.id, open_session_response=response)
        elif kind == "run_turn_request":
            response = await self.run_turn(envelope.id, message.run_turn_request)
            yield self._reply(envelope.id, run_turn_response=response)
        elif kind == "cancel_turn_request":
            response = await self.cancel_turn(envelope.id, message.cancel_turn_request)
            yield self._reply(envelope.id, cancel_turn_response=response)
        elif kind == "close_session_request":
            response = await self.close_session(envelope.id, message.close_session_request)
            yield self._reply(envelope.id, close_session_response=response)
        elif kind == "list_events_request":
            try:
                response = self.list_events(message.list_events_request)
            except ValueError as exc:
                yield self._error(envelope.id, "INVALID_ARGUMENT", str(exc))
            else:
                yield self._reply(envelope.id, list_events_response=response)
        elif kind == "watch_events_request":
            try:
                async for cursor, event in self.watch_events(message.watch_events_request):
                    yield wrap(
                        uuid.uuid4().hex,
                        protocol_pb2.ProtocolMessage(event=event),
                        reply_to=envelope.id,
                        delivery_cursor=cursor,
                    )
            except ValueError as exc:
                yield self._error(envelope.id, "INVALID_ARGUMENT", str(exc))
        else:
            yield self._error(envelope.id, "UNIMPLEMENTED", f"unsupported core AOP message: {kind or 'empty'}")

    async def open_session(self, request_id: str, request: chat_pb2.OpenSessionRequest) -> chat_pb2.OpenSessionResponse:
        cached, conflict = self._cached(request_id, "OpenSession", request, chat_pb2.OpenSessionResponse)
        if conflict:
            return _open_rejected("ALREADY_EXISTS", "envelope id was used by a different request")
        if cached is not None:
            return cached
        if not request.node_id:
            response = _open_rejected("INVALID_ARGUMENT", "node_id is required")
            self._remember(request_id, "OpenSession", request, response)
            return response
        session_id = request.session_id or uuid.uuid4().hex
        current = self._workspaces.find_workspace_by_binding("aop", session_id)
        if current is not None and current.name != request.node_id:
            response = _open_rejected("ALREADY_EXISTS", "session is bound to another node")
            self._remember(request_id, "OpenSession", request, response)
            return response
        try:
            workspace = self._workspaces.bind_workspace(request.node_id, "aop", session_id)
        except ValueError as exc:
            response = _open_rejected("NOT_FOUND", str(exc))
            self._remember(request_id, "OpenSession", request, response)
            return response
        response = chat_pb2.OpenSessionResponse(accepted=chat_pb2.Session(
            id=session_id,
            state="open",
            node_id=workspace.name,
            title=request.title,
        ))
        started = AOPEmitter(session_id, "aide", event_bus=self._events).session_started()
        if started is not None:
            self._persist_event(workspace.name, started)
        self._remember(request_id, "OpenSession", request, response)
        return response

    async def run_turn(self, request_id: str, request: chat_pb2.RunTurnRequest) -> chat_pb2.RunTurnResponse:
        cached, conflict = self._cached(request_id, "RunTurn", request, chat_pb2.RunTurnResponse)
        if conflict:
            return _run_rejected("ALREADY_EXISTS", "envelope id was used by a different request")
        if cached is not None:
            return cached
        if not request.session_id or not request.HasField("input"):
            response = _run_rejected("INVALID_ARGUMENT", "session_id and input are required")
            self._remember(request_id, "RunTurn", request, response)
            return response
        workspace = self._workspace_name(request.session_id)
        if not workspace:
            response = _run_rejected("NOT_FOUND", "session is not open")
            self._remember(request_id, "RunTurn", request, response)
            return response
        content, error = _input_text(request.input)
        if error:
            response = _run_rejected("UNIMPLEMENTED", error)
            self._remember(request_id, "RunTurn", request, response)
            return response
        turn_id = request.turn_id or request_id
        key = (request.session_id, turn_id)
        existing = self._turns.get(key)
        if existing is None or existing.done():
            execution = ExecutionRequest(
                source="aop",
                ingress_kind="channel",
                interaction_mode="chat",
                channel="aop",
                session_id=request.session_id,
                task_id=turn_id,
                content=content,
                trigger="aop",
                workspace_name=workspace,
                publish_outbound=False,
            )
            task = asyncio.create_task(
                self._gateway.submit_input(execution, workspace=workspace, wait=True),
                name=f"aop:{request.session_id}:{turn_id}",
            )
            self._turns[key] = task
            task.add_done_callback(lambda completed, active_key=key: self._finish_turn(active_key, completed))
        response = chat_pb2.RunTurnResponse(accepted=chat_pb2.TurnReceipt(
            session_id=request.session_id,
            turn_id=turn_id,
            state="running",
        ))
        self._remember(request_id, "RunTurn", request, response)
        return response

    async def cancel_turn(self, request_id: str, request: chat_pb2.CancelTurnRequest) -> chat_pb2.CancelTurnResponse:
        cached, conflict = self._cached(request_id, "CancelTurn", request, chat_pb2.CancelTurnResponse)
        if conflict:
            return _cancel_rejected("ALREADY_EXISTS", "envelope id was used by a different request")
        if cached is not None:
            return cached
        if not request.session_id or not request.turn_id:
            response = _cancel_rejected("INVALID_ARGUMENT", "session_id and turn_id are required")
        else:
            task = self._turns.get((request.session_id, request.turn_id))
            if task is None or task.done():
                response = _cancel_rejected("NOT_FOUND", "turn is not running")
            else:
                task.cancel()
                response = chat_pb2.CancelTurnResponse(accepted=chat_pb2.TurnReceipt(
                    session_id=request.session_id,
                    turn_id=request.turn_id,
                    state="canceled",
                ))
        self._remember(request_id, "CancelTurn", request, response)
        return response

    async def close_session(self, request_id: str, request: chat_pb2.CloseSessionRequest) -> chat_pb2.CloseSessionResponse:
        cached, conflict = self._cached(request_id, "CloseSession", request, chat_pb2.CloseSessionResponse)
        if conflict:
            return _close_rejected("ALREADY_EXISTS", "envelope id was used by a different request")
        if cached is not None:
            return cached
        workspace = self._workspace_name(request.session_id) if request.session_id else ""
        if not workspace:
            response = _close_rejected("NOT_FOUND", "session is not open")
        else:
            for (session_id, _), task in list(self._turns.items()):
                if session_id == request.session_id and not task.done():
                    task.cancel()
            ended = AOPEmitter(request.session_id, "aide", event_bus=self._events).session_ended(request.reason or "closed")
            if ended is not None:
                self._persist_event(workspace, ended)
            self._workspaces.unbind_workspace("aop", request.session_id)
            response = chat_pb2.CloseSessionResponse(accepted=chat_pb2.Session(
                id=request.session_id,
                state="closed",
                node_id=workspace,
            ))
        self._remember(request_id, "CloseSession", request, response)
        return response

    def list_events(self, request: chat_pb2.ListEventsRequest) -> chat_pb2.ListEventsResponse:
        workspace = self._workspace_name(request.session_id)
        if not request.session_id or not workspace:
            return chat_pb2.ListEventsResponse()
        after = _parse_cursor(request.after_cursor)
        deliveries = [
            chat_pb2.EventDelivery(cursor=cursor, event=event)
            for cursor, event in self._deliveries(workspace, request.session_id, after, request.limit)
        ]
        return chat_pb2.ListEventsResponse(
            events=deliveries,
            next_cursor=deliveries[-1].cursor if deliveries else request.after_cursor,
        )

    async def watch_events(self, request: chat_pb2.WatchEventsRequest) -> AsyncIterator[tuple[str, event_pb2.Event]]:
        workspace = self._workspace_name(request.session_id)
        if not request.session_id or not workspace:
            return
        cursor = _parse_cursor(request.after_cursor)
        for delivery_cursor, event in self._deliveries(workspace, request.session_id, cursor, 0):
            cursor = int(delivery_cursor)
            yield delivery_cursor, event
        stream = self._events.stream(
            event_type=event_pb2.Event,
            filter=lambda event: event.session_id == request.session_id,
        )
        try:
            async for _ in stream:
                for delivery_cursor, event in self._deliveries(workspace, request.session_id, cursor, 0):
                    cursor = int(delivery_cursor)
                    yield delivery_cursor, event
        finally:
            stream.stop()

    def _workspace_name(self, session_id: str) -> str:
        workspace = self._workspaces.find_workspace_by_binding("aop", session_id)
        return workspace.name if workspace is not None else ""

    def _deliveries(self, workspace: str, session_id: str, after: int, limit: int) -> list[tuple[str, event_pb2.Event]]:
        deliveries: list[tuple[str, event_pb2.Event]] = []
        records = self._workspaces.session_manager(workspace).read_event_records(session_id)
        for cursor, record in enumerate(records, 1):
            if cursor <= after or record.event_type != "AOPEvent":
                continue
            deliveries.append((str(cursor), ParseDict(record.data, event_pb2.Event())))
            if limit and len(deliveries) >= limit:
                break
        return deliveries

    def _finish_turn(self, key: tuple[str, str], task: asyncio.Task[object]) -> None:
        if self._turns.get(key) is task:
            self._turns.pop(key, None)

    def _persist_event(self, workspace: str, event: event_pb2.Event) -> None:
        timestamp = event.emitted_at.ToJsonString() if event.HasField("emitted_at") else None
        self._workspaces.session_manager(workspace).append_event(event.session_id, EventRecord(
            event_type="AOPEvent",
            session_id=event.session_id,
            timestamp=timestamp,
            data=MessageToDict(event, preserving_proto_field_name=False),
        ))
        self._events.publish(event)

    def _cached(self, request_id: str, method: str, request, response_type):
        entry = self._requests.get(request_id)
        if entry is None and self._request_journal is not None:
            cached, conflict = self._request_journal.load(request_id, method, request, response_type)
            if cached is not None or conflict:
                return cached, conflict
        if entry is None:
            return None, False
        stored_method, stored_request, stored_response = entry
        if stored_method != method or stored_request != request.SerializeToString(deterministic=True):
            return None, True
        return response_type.FromString(stored_response), False

    def _remember(self, request_id: str, method: str, request, response) -> None:
        self._requests[request_id] = (
            method,
            request.SerializeToString(deterministic=True),
            response.SerializeToString(deterministic=True),
        )
        if self._request_journal is not None:
            self._request_journal.remember(request_id, method, request, response)

    @staticmethod
    def _reply(reply_to: str, **message) -> envelope_pb2.Envelope:
        return wrap(uuid.uuid4().hex, protocol_pb2.ProtocolMessage(**message), reply_to=reply_to)

    @staticmethod
    def _error(reply_to: str, code: str, message: str) -> envelope_pb2.Envelope:
        return wrap(
            uuid.uuid4().hex,
            protocol_pb2.ProtocolMessage(protocol_error=event_pb2.ProtocolError(code=code, message=message)),
            reply_to=reply_to,
        )


class _RequestJournal:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._path, timeout=5) as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS aop_request_journal (
                    request_id TEXT PRIMARY KEY,
                    method TEXT NOT NULL,
                    request_hash BLOB NOT NULL,
                    response_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)

    @staticmethod
    def _hash(request) -> bytes:
        return hashlib.sha256(request.SerializeToString(deterministic=True)).digest()

    def load(self, request_id: str, method: str, request, response_type):
        with sqlite3.connect(self._path, timeout=5) as connection:
            row = connection.execute(
                "SELECT method, request_hash, response_json FROM aop_request_journal WHERE request_id = ?",
                (request_id,),
            ).fetchone()
        if row is None:
            return None, False
        stored_method, stored_hash, response_json = row
        if stored_method != method or stored_hash != self._hash(request):
            return None, True
        return Parse(response_json, response_type()), False

    def remember(self, request_id: str, method: str, request, response) -> None:
        with sqlite3.connect(self._path, timeout=5) as connection:
            connection.execute(
                "INSERT INTO aop_request_journal (request_id, method, request_hash, response_json) VALUES (?, ?, ?, ?)",
                (request_id, method, self._hash(request), MessageToJson(response, indent=None)),
            )


def _input_text(message: content_pb2.Message) -> tuple[str, str]:
    text: list[str] = []
    for content in message.content:
        kind = content.WhichOneof("value")
        if kind == "text":
            text.append(content.text.text)
        else:
            return "", f"Aide chat currently accepts text content, received {kind or 'empty'}"
    value = "\n".join(text).strip()
    return value, "" if value else "input text is empty"


def _parse_cursor(value: str) -> int:
    if not value:
        return 0
    cursor = int(value)
    if cursor < 0:
        raise ValueError("cursor must be non-negative")
    return cursor


def _rejection(code: str, message: str) -> chat_pb2.Rejection:
    return chat_pb2.Rejection(code=code, message=message)


def _open_rejected(code: str, message: str) -> chat_pb2.OpenSessionResponse:
    return chat_pb2.OpenSessionResponse(rejected=_rejection(code, message))


def _run_rejected(code: str, message: str) -> chat_pb2.RunTurnResponse:
    return chat_pb2.RunTurnResponse(rejected=_rejection(code, message))


def _cancel_rejected(code: str, message: str) -> chat_pb2.CancelTurnResponse:
    return chat_pb2.CancelTurnResponse(rejected=_rejection(code, message))


def _close_rejected(code: str, message: str) -> chat_pb2.CloseSessionResponse:
    return chat_pb2.CloseSessionResponse(rejected=_rejection(code, message))
