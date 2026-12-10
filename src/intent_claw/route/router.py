"""TaskRouter — Layer 2 request→task(s) resolution.

Given an ExecutionRequest already routed to a workspace (Layer 1),
determines which task(s) should handle it by matching RouteRule entries.
"""

from __future__ import annotations

import logging

from intent_claw.models.execution import ExecutionRequest
from intent_claw.route.store import RouteStore

log = logging.getLogger(__name__)


class TaskRouter:
    """Resolve incoming requests to task(s) within a workspace."""

    def __init__(self, workspace: str) -> None:
        self._workspace = workspace
        self._store = RouteStore()

    def resolve(self, request: ExecutionRequest) -> list[str]:
        """Return matching task_ids. Empty list = no match (use __default__).

        Internal requests (ingress_kind="internal") skip route matching.
        """
        if request.ingress_kind == "internal":
            return []

        rules = self._store.match(
            self._workspace,
            request.ingress_kind,
            request.source_name,
        )

        task_ids: list[str] = []
        for rule in rules:
            task_ids.append(rule.task_id)
            if rule.exclusive:
                log.debug("Exclusive route matched: %s → task %s", rule.id, rule.task_id)
                break

        if task_ids:
            log.info(
                "Router matched %d task(s) for %s:%s in %s",
                len(task_ids), request.ingress_kind, request.source_name, self._workspace,
            )
        return task_ids
