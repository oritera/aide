"""Checkpoint tool implementation — reviewable artifacts at approval boundaries.

This module provides the implementation. MTP tool registration happens
in ``resources/tools/checkpoint/checkpoint.py``.

Persistence: IOA (authoritative), mailbox (same-execution cache),
EventBus (JSONL observability). IOA connection injected via ContextVar.
"""

from __future__ import annotations

import logging
from typing import Sequence

from intent_claw.ioa.client import IOAClient
from intent_claw.ioa.models import Message, Ref
from intent_claw.ioa.protocols import (
    CheckpointFeedbackActor,
    CheckpointFeedbackContent,
    CheckpointSubmittedContent,
    checkpoint_feedback_payload,
    checkpoint_submitted_payload,
    try_parse_checkpoint,
    try_parse_feedback,
)
from intent_claw.ioa.runtime import (
    ensure_workspace_ioa_space,
    resolve_ioa_access_key,
    resolve_ioa_base_url,
)
from intent_claw.ioa.task_identity import (
    ensure_task_ioa_node,
    ensure_workspace_human_ioa_node,
    ensure_workspace_ioa_node,
    human_ioa_node_name,
)
from intent_claw.models.checkpoint import CHECKPOINTS_KEY, Checkpoint
from intent_claw.tools.context import (
    _current_event_bus,
    _on_report,
    get_checkpoint_repo,
    get_current_node_type,
    get_current_step,
    get_evaluate_mode,
    get_ioa_reply_to_message_id,
    get_task_id,
    get_workspace_name,
    require_mtp_tool_invocation,
    set_ioa_reply_to_message_id,
)
from intent_core.models.node import NodeType
from intent_claw.execution_graph import get_current_node_id, get_current_node_name
from intent_core.runtime.telemetry import (
    build_hitl_entity_id,
    get_apg_context,
    get_execution_id,
)

log = logging.getLogger(__name__)

# ── IOA wire helpers ─────────────────────────────────────────────────


def checkpoint_manager_node_name(workspace: str) -> str:
    return f"aide.checkpoint.{workspace}"


# ── IOA repository ──────────────────────────────────────────────────


class CheckpointIOARepository:
    """Checkpoint persistence over IOA.

    Current layout is one IOA message space per workspace, with one IOA
    node per task as message sender. Checkpoint, handoff, and team
    messages share the same workspace graph.
    """

    def __init__(
        self,
        base_url: str,
        workspace_name: str,
        *,
        client: IOAClient | None = None,
        token: str | None = None,
        access_key: str | None = None,
    ) -> None:
        self._base_url = base_url
        self._access_key = access_key or resolve_ioa_access_key()
        self._client = client or (
            IOAClient(base_url, token=token, access_key=self._access_key)
            if token
            else IOAClient(base_url, access_key=self._access_key)
        )
        self._client.access_key = self._access_key or self._client.access_key
        self._workspace = workspace_name
        self._node_id: str | None = None
        self._node_token: str = ""
        self._human_node_id: str | None = None
        self._human_token: str = ""
        self._workspace_space_id: str | None = None
        self._joined_node_ids: set[str] = set()
        self._task_node_cache: dict[str, str] = {}
        self._task_token_cache: dict[str, str] = {}
        self._message_cache: dict[str, str] = {}

    async def close(self) -> None:
        await self._client.close()

    async def __aenter__(self) -> CheckpointIOARepository:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def _ensure_node(self) -> str:
        if self._node_id is not None:
            self._client.set_identity(self._node_id, self._node_token)
            return self._node_id
        node_id, token = await ensure_workspace_ioa_node(
            self._base_url,
            self._access_key,
            self._workspace,
            role="checkpoint",
            node_name=checkpoint_manager_node_name(self._workspace),
            meta={"actor_type": "mechanism"},
        )
        self._node_id = node_id
        self._node_token = token
        self._client.set_identity(node_id, token)
        return node_id

    async def _ensure_task_node(self, task_id: str) -> str:
        task_id = task_id.strip()
        if not task_id:
            raise RuntimeError("checkpoint IOA persistence requires task context")
        if task_id not in self._task_node_cache:
            node_id, token = await ensure_task_ioa_node(
                self._base_url,
                self._access_key,
                self._workspace,
                task_id,
            )
            self._task_node_cache[task_id] = node_id
            self._task_token_cache[task_id] = token
        node_id = self._task_node_cache[task_id]
        self._client.set_identity(node_id, self._task_token_cache.get(task_id, ""))
        return node_id

    async def _ensure_human_node(self) -> str:
        if self._human_node_id is None:
            node_id, token = await ensure_workspace_human_ioa_node(
                self._base_url,
                self._access_key,
                self._workspace,
            )
            self._human_node_id = node_id
            self._human_token = token
            self._client.set_identity(node_id, token)
        else:
            self._client.set_identity(self._human_node_id, self._human_token)
        return self._human_node_id

    async def _ensure_space(self, node_id: str | None = None) -> str:
        if node_id is None:
            node_id = await self._ensure_node()
        self._client.node_id = node_id
        if self._workspace_space_id and node_id in self._joined_node_ids:
            return self._workspace_space_id
        space = await ensure_workspace_ioa_space(
            self._client,
            self._workspace,
        )
        self._workspace_space_id = space.id
        self._joined_node_ids.add(node_id)
        return space.id

    async def submit_checkpoint(
        self,
        cp: Checkpoint,
        *,
        task_id: str,
        parent_message_id: str = "",
    ) -> str:
        node_id = await self._ensure_task_node(task_id)
        space_id = await self._ensure_space(node_id)
        refs = Ref(messages=[parent_message_id]) if parent_message_id else None
        send_kwargs: dict = {}
        if refs is not None:
            send_kwargs["refs"] = refs
        meta: dict = {}
        if cp.labels:
            meta["labels"] = list(cp.labels)
        if meta:
            send_kwargs["meta"] = meta
        msg = await self._client.send(
            space_id,
            checkpoint_submitted_payload(cp),
            content_type="checkpoint",
            **send_kwargs,
        )
        if cp.entity_id:
            self._message_cache[cp.entity_id] = msg.id
        return msg.id

    async def add_feedback(
        self,
        entity_id: str,
        feedback: str,
        *,
        task_id: str,
        option: str = "",
    ) -> str | None:
        task_node_id = await self._ensure_task_node(task_id)
        space_id = await self._ensure_space(task_node_id)
        checkpoint_message_id = await self._checkpoint_message_id(space_id, entity_id)
        refs = Ref(messages=[checkpoint_message_id]) if checkpoint_message_id else None
        human_node_id = await self._ensure_human_node()
        space_id = await self._ensure_space(human_node_id)
        self._client.node_id = human_node_id
        msg = await self._client.send(
            space_id,
            checkpoint_feedback_payload(
                feedback,
                option=option,
                actor=CheckpointFeedbackActor(
                    id=human_node_id,
                    name=human_ioa_node_name(self._workspace),
                ),
            ),
            refs=refs,
        )
        return msg.id

    async def list_checkpoints(self, *, task_id: str) -> list[Checkpoint]:
        node_id = await self._ensure_task_node(task_id)
        space_id = await self._ensure_space(node_id)
        messages = await self._client.read(space_id, all=True)
        submitted: dict[str, Checkpoint] = {}
        message_to_entity: dict[str, str] = {}
        feedback_map: dict[str, str] = {}
        order: list[str] = []
        for msg in messages:
            cp = try_parse_checkpoint(msg.content, msg.content_type)
            if cp is None or msg.sender != node_id:
                continue
            meta_kind = cp.kind or (msg.meta.get("kind", "checkpoint") if msg.meta else "checkpoint")
            meta_labels = msg.meta.get("labels") if msg.meta else None
            parsed = cp.to_checkpoint(kind=meta_kind, labels=meta_labels)
            if parsed.entity_id not in submitted:
                order.append(parsed.entity_id)
            submitted[parsed.entity_id] = parsed
            message_to_entity[msg.id] = parsed.entity_id
            self._message_cache[parsed.entity_id] = msg.id
        for msg in messages:
            entity_id = self._feedback_entity_id(msg, message_to_entity)
            if not entity_id:
                continue
            fb = try_parse_feedback(msg.content, msg.content_type)
            if fb:
                feedback_map[entity_id] = _feedback_display_text(fb)
        return [
            submitted[eid].model_copy(
                update={"human_feedback": feedback_map.get(eid, "")}
            )
            for eid in order
        ]

    async def _checkpoint_message_id(self, space_id: str, entity_id: str) -> str:
        cached = self._message_cache.get(entity_id)
        if cached:
            return cached
        messages = await self._client.read(space_id, all=True)
        for msg in messages:
            cp = try_parse_checkpoint(msg.content, msg.content_type)
            if cp is None:
                continue
            if cp.id == entity_id:
                self._message_cache[entity_id] = msg.id
                return msg.id
        return ""

    async def _read_message(self, space_id: str, message_id: str) -> Message:
        messages = await self._client.read(space_id, message_id=message_id)
        for msg in messages:
            if msg.id == message_id:
                return msg
        raise RuntimeError(f"IOA message {message_id!r} not found")

    @staticmethod
    def _feedback_entity_id(msg: Message, message_to_entity: dict[str, str]) -> str:
        for ref_id in msg.refs.messages:
            entity_id = message_to_entity.get(str(ref_id))
            if entity_id:
                return entity_id
        return ""

    @classmethod
    def from_config(cls, workspace_name: str) -> CheckpointIOARepository | None:
        url = resolve_ioa_base_url()
        return cls(url, workspace_name, access_key=resolve_ioa_access_key()) if url else None


# ── Mailbox typed access ────────────────────────────────────────────


def _mailbox_checkpoints() -> list[Checkpoint]:
    apg_ctx = get_apg_context()
    if apg_ctx is None:
        return []
    checkpoints: list[Checkpoint] = []
    for item in apg_ctx.peek_list(CHECKPOINTS_KEY):
        if isinstance(item, Checkpoint):
            checkpoints.append(item)
    return checkpoints


def _find_pending(title: str) -> Checkpoint | None:
    t = title.lower()
    for cp in _mailbox_checkpoints():
        ct = cp.title.lower()
        if not cp.human_feedback and ct and (ct == t or t in ct or ct in t):
            return cp
    return None


def _set_feedback(entity_id: str, feedback: str) -> None:
    apg_ctx = get_apg_context()
    if apg_ctx is None:
        return
    for cp in apg_ctx.peek_list(CHECKPOINTS_KEY):
        if isinstance(cp, Checkpoint) and cp.entity_id == entity_id:
            cp.human_feedback = feedback
            return


# ── IOA persistence ─────────────────────────────────────────────────


def _resolve_repo() -> tuple[CheckpointIOARepository | None, str, bool]:
    """Return (repo, task_id, owns_repo) for IOA persistence calls."""
    repo = get_checkpoint_repo()
    task_id = get_task_id()
    owns = False
    if repo is None:
        repo = CheckpointIOARepository.from_config(
            get_workspace_name(default="default")
        )
        owns = repo is not None
    if not repo or not task_id:
        return None, "", False
    return repo, task_id, owns


async def _persist_to_ioa(cp: Checkpoint) -> str:
    repo, task_id, owns = _resolve_repo()
    if repo is None:
        return ""
    try:
        message_id = await repo.submit_checkpoint(
            cp,
            task_id=task_id,
            parent_message_id=get_ioa_reply_to_message_id(),
        )
        set_ioa_reply_to_message_id(message_id)
        return message_id
    except Exception:
        log.warning("IOA write failed: %s", cp.entity_id, exc_info=True)
        return ""
    finally:
        if owns:
            await repo.close()


def _feedback_display_text(content: CheckpointFeedbackContent) -> str:
    option = content.option.strip()
    feedback = content.feedback.strip()
    if option and feedback:
        return f"[{option}] {feedback}"
    if option:
        return f"[{option}]"
    return feedback


def _persist_feedback(entity_id: str, feedback: str) -> None:
    repo, task_id, owns = _resolve_repo()
    if repo is None:
        return
    from intent_core.runtime.aio import run_sync

    try:
        run_sync(repo.add_feedback(entity_id, feedback, task_id=task_id))
    except Exception:
        log.warning("IOA feedback failed: %s", entity_id, exc_info=True)
    finally:
        if owns:
            try:
                run_sync(repo.close())
            except Exception:
                log.debug("IOA feedback repo close failed", exc_info=True)


# ── Event publishing ────────────────────────────────────────────────


def _emit_submitted(cp: Checkpoint) -> None:
    bus = _current_event_bus.get()
    if bus is None:
        return
    from intent_claw.models.checkpoint import CheckpointSubmittedEvent

    bus.publish(CheckpointSubmittedEvent(checkpoint=cp))


def _emit_feedback(cp: Checkpoint, feedback: str) -> None:
    bus = _current_event_bus.get()
    if bus is None:
        return
    from intent_claw.models.checkpoint import CheckpointFeedbackEvent

    bus.publish(
        CheckpointFeedbackEvent(
            entity_id=cp.entity_id,
            reviewer="ai",
            feedback=feedback,
            source_node_id=cp.source_node_id,
            execution_id=get_execution_id() or "",
        )
    )


# ── Tool implementations ───────────────────────────────────────────
# Called by the MTP plugin in resources/tools/checkpoint/checkpoint.py


async def do_submit_checkpoint(
    kind: str,
    title: str,
    content: str,
    options: Sequence[str] | None = None,
    labels: Sequence[str] | None = None,
) -> str:
    require_mtp_tool_invocation("aide", "checkpoint", "submit_checkpoint")
    node_id = get_current_node_id() or ""
    node_name = get_current_node_name() or ""
    if get_current_node_type() == NodeType.RESULT:
        return (
            "Checkpoint ignored: result nodes cannot open new checkpoints. "
            "Produce the final answer instead."
        )

    apg_ctx = get_apg_context()
    if apg_ctx is None:
        raise RuntimeError(
            "submit_checkpoint() requires an active APG runtime context."
        )

    for existing in _mailbox_checkpoints():
        if (
            existing.kind,
            existing.title,
            existing.content,
            existing.source_node_id,
        ) == (kind, title, content, node_id):
            return f"Checkpoint '{title}' already submitted (no-op). Continue working."

    cp = Checkpoint(
        kind=kind,
        title=title,
        content=content,
        options=list(options) if options else [],
        labels=list(labels) if labels else [],
        source_node_id=node_id,
        created_at_step=get_current_step(),
        entity_id=build_hitl_entity_id(
            get_execution_id() or "execution",
            node_id or "node",
            kind,
            title,
            content,
        ),
        execution_id=get_execution_id() or "",
    )

    callback = _on_report.get()
    if callback is not None:
        callback(cp)

    await _persist_to_ioa(cp)
    apg_ctx.append(CHECKPOINTS_KEY, cp)
    _emit_submitted(cp)

    if get_evaluate_mode() == "hitl":
        apg_ctx.request_pause(
            f"Awaiting HITL feedback for '{title or kind}'"
            + (f" (node: {node_name})" if node_name else "")
        )

    return f"Checkpoint '{title}' submitted. Continue working."


async def _checkpoint_impl(
    content: str,
    *,
    title: str = "",
    kind: str = "checkpoint",
    options: Sequence[str] | None = None,
    labels: Sequence[str] | None = None,
) -> str:
    return await do_submit_checkpoint(
        kind=kind,
        title=title,
        content=content,
        options=options,
        labels=labels,
    )


def do_evaluation(title: str, feedback: str = "") -> str:
    require_mtp_tool_invocation("aide", "eval", "evaluation")
    cp = _find_pending(title)
    if cp is None:
        log.warning("evaluation(): no pending checkpoint for title=%r", title)
        return f"Checkpoint feedback submitted for '{title}'."

    _persist_feedback(cp.entity_id, feedback)
    _set_feedback(cp.entity_id, feedback)
    _emit_feedback(cp, feedback)

    return f"Checkpoint feedback submitted for '{title}'."
