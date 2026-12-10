"""SQLite persistence for route rules."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlmodel import Session, select

from intent_claw.models.route import RouteRule
from intent_claw.store import BaseStore, get_global_engine


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RouteStore(BaseStore[RouteRule]):
    _model = RouteRule

    def __init__(self) -> None:
        super().__init__(get_global_engine())

    def save(self, rule: RouteRule) -> None:
        self._save(rule)

    def get(self, rule_id: str) -> RouteRule | None:
        return self._get(rule_id)

    def list_by_workspace(self, workspace: str) -> list[RouteRule]:
        with Session(self._engine) as s:
            stmt = (
                select(RouteRule)
                .where(RouteRule.workspace == workspace)
                .order_by(RouteRule.priority.desc())  # type: ignore[union-attr]
            )
            return list(s.exec(stmt).all())

    def list_by_task(self, task_id: str) -> list[RouteRule]:
        with Session(self._engine) as s:
            stmt = select(RouteRule).where(RouteRule.task_id == task_id)
            return list(s.exec(stmt).all())

    def delete(self, rule_id: str) -> bool:
        return self._delete(rule_id)

    def delete_by_task(self, task_id: str) -> int:
        """Delete all routes for a task. Returns count deleted."""
        with Session(self._engine) as s:
            rules = list(s.exec(select(RouteRule).where(RouteRule.task_id == task_id)).all())
            for rule in rules:
                s.delete(rule)
            s.commit()
            return len(rules)

    def match(
        self,
        workspace: str,
        ingress_kind: str,
        source_name: str,
    ) -> list[RouteRule]:
        """Find all matching route rules, ordered by priority (desc).

        Returns early if an exclusive rule matches.
        """
        with Session(self._engine) as s:
            stmt = (
                select(RouteRule)
                .where(
                    RouteRule.workspace == workspace,
                    RouteRule.ingress_kind == ingress_kind,
                    RouteRule.source_name == source_name,
                    RouteRule.enabled == True,  # noqa: E712
                )
                .order_by(RouteRule.priority.desc())  # type: ignore[union-attr]
            )
            rules = list(s.exec(stmt).all())

        matched: list[RouteRule] = []
        for rule in rules:
            matched.append(rule)
            if rule.exclusive:
                break
        return matched
