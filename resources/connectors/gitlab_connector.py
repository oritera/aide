"""GitLab Issue Connector — fetch issues/notes and post AI responses.

Dual-mode operation:
  - **Webhook mode**: parses the GitLab webhook payload from the
    ``GITLAB_EVENT_PAYLOAD`` env var (JSON string) and handles issue
    events, issue note events, and merge request note events.
  - **API mode**: queries the GitLab REST API v4 for open issues matching
    a label filter (default: ``aide``).
  - **Optional polling**: set ``AIDE_GITLAB_POLL_CRON`` before workspace
    startup to register the connector on the built-in cron scheduler.

Supports self-hosted GitLab instances via ``GITLAB_URL``.

Session persistence is handled by the SessionManager which stores JSONL
files under ``.aide/sessions/``.

On completion the connector posts a note to the issue.
Git operations are handled by the AI agent itself, guided by the
builtin ``gitlab_ci`` skill. The platform remains git-repo-centric;
GitLab is only an ingress and collaboration surface.
"""

from __future__ import annotations

import json
import logging
import os
import re

import httpx

from intent_claw.connector.base import BaseConnector, ConnectorConfig, ConnectorEvent, ConnectorJob

log = logging.getLogger(__name__)


def _gitlab_base_url() -> str:
    return os.environ.get("GITLAB_URL", "https://gitlab.com").rstrip("/")


def _gitlab_headers(token: str) -> dict[str, str]:
    return {
        "PRIVATE-TOKEN": token,
        "Content-Type": "application/json",
    }


def _issue_session_id(project: str, issue_iid: int) -> str:
    return f"{project}#{issue_iid}"


async def _gl_api_get(url: str, token: str) -> dict:
    async with httpx.AsyncClient(headers=_gitlab_headers(token), timeout=30) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()


class GitLabIssueConnector(BaseConnector):
    config = ConnectorConfig(
        name="gitlab-issues",
        description="Fetch and process GitLab issues via AI",
        mode="sequential",
        timeout_per_event=300,
        retry=1,
        stop_on_failure=False,
        enabled=True,
    )

    async def fetch(self) -> list[ConnectorEvent]:
        """Dual-mode: Webhook mode parses event payload, API mode queries issues."""
        token = os.environ.get("GITLAB_TOKEN", "")
        if not token:
            log.error("GITLAB_TOKEN not set")
            return []

        # Webhook mode: payload delivered via env var (set by webhook receiver)
        payload_raw = os.environ.get("GITLAB_EVENT_PAYLOAD", "").strip()
        if payload_raw:
            return await self._fetch_from_webhook(token, payload_raw)
        return await self._fetch_from_api(token)

    # ── Webhook mode ─────────────────────────────────────────────────

    async def _fetch_from_webhook(self, token: str, payload_raw: str) -> list[ConnectorEvent]:
        """Parse GitLab webhook payload (issue / note on issue / note on MR)."""
        try:
            payload = json.loads(payload_raw)
        except json.JSONDecodeError:
            log.error("Failed to parse GITLAB_EVENT_PAYLOAD as JSON")
            return []

        project = self._project_path(payload)
        object_kind = payload.get("object_kind", "")

        if object_kind == "issue":
            return self._handle_issue_event(payload, project)

        if object_kind == "note":
            return await self._handle_note_event(payload, project, token)

        log.warning("Unsupported GitLab event kind: %s", object_kind)
        return []

    def _handle_issue_event(self, payload: dict, project: str) -> list[ConnectorEvent]:
        """Handle issue open/update webhook."""
        attrs = payload.get("object_attributes", {})
        action = attrs.get("action", "")
        if action not in ("open", "reopen", "update"):
            return []

        iid = attrs.get("iid", 0)
        title = attrs.get("title", "")
        body = attrs.get("description", "") or ""
        session_id = _issue_session_id(project, iid)
        content = f"[Issue #{iid}] {title}\n\n{body}".strip()

        return [ConnectorEvent(
            key=f"issue-{iid}",
            content=content,
            metadata={
                "issue_iid": iid,
                "title": title,
                "source": "gitlab-webhook",
                "project": project,
                "ingress_channel": "gitlab",
                "ingress_session_id": session_id,
                "hitl_target": {"channel": "gitlab", "session_id": session_id},
            },
            updated_at=attrs.get("updated_at", ""),
        )]

    async def _handle_note_event(
        self, payload: dict, project: str, token: str,
    ) -> list[ConnectorEvent]:
        """Handle note (comment) on issue or merge request."""
        user = payload.get("user", {})
        if user.get("bot", False):
            log.info("Skipping bot note")
            return []

        attrs = payload.get("object_attributes", {})
        body = attrs.get("note", "") or ""
        if not body:
            return []

        noteable_type = attrs.get("noteable_type", "")

        if noteable_type == "Issue":
            issue = payload.get("issue", {})
            iid = issue.get("iid", 0)
            session_id = _issue_session_id(project, iid)
            return [ConnectorEvent(
                key=f"issue-{iid}",
                content=body,
                metadata={
                    "issue_iid": iid,
                    "source": "gitlab-webhook",
                    "project": project,
                    "ingress_channel": "gitlab",
                    "ingress_session_id": session_id,
                    "hitl_target": {"channel": "gitlab", "session_id": session_id},
                },
                updated_at=attrs.get("updated_at", ""),
            )]

        if noteable_type == "MergeRequest":
            mr = payload.get("merge_request", {})
            branch = mr.get("source_branch", "")
            issue_iid = self._parse_issue_from_branch(branch)
            if issue_iid is None:
                return []

            # Enrich with file path context if available
            position = attrs.get("position", {})
            path = position.get("new_path") or position.get("old_path", "")
            line = position.get("new_line") or position.get("old_line", "")
            if path:
                body = f"[Review comment on `{path}`" + (f":{line}" if line else "") + f"]\n\n{body}"

            session_id = _issue_session_id(project, issue_iid)
            return [ConnectorEvent(
                key=f"issue-{issue_iid}",
                content=body,
                metadata={
                    "issue_iid": issue_iid,
                    "source": "gitlab-webhook",
                    "project": project,
                    "ingress_channel": "gitlab",
                    "ingress_session_id": session_id,
                    "hitl_target": {"channel": "gitlab", "session_id": session_id},
                },
                updated_at=attrs.get("updated_at", ""),
            )]

        log.warning("Unsupported noteable_type: %s", noteable_type)
        return []

    # ── API mode ─────────────────────────────────────────────────────

    async def _fetch_from_api(self, token: str) -> list[ConnectorEvent]:
        """Query GitLab API for open issues with the configured label."""
        project_id = os.environ.get("GITLAB_PROJECT_ID", "")
        if not project_id:
            log.error("GITLAB_PROJECT_ID not set")
            return []

        labels = os.environ.get("GITLAB_ISSUE_LABELS", "aide")
        base = _gitlab_base_url()
        url = f"{base}/api/v4/projects/{project_id}/issues"
        params = {"state": "opened", "labels": labels, "per_page": "20"}

        async with httpx.AsyncClient(headers=_gitlab_headers(token), timeout=30) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            issues = resp.json()

        project_path = issues[0]["references"]["full"] .rsplit("#", 1)[0] if issues else project_id
        events: list[ConnectorEvent] = []
        for issue in issues:
            iid = issue["iid"]
            title = issue.get("title", "")
            body = issue.get("description", "") or ""
            session_id = _issue_session_id(str(project_id), iid)
            content = f"[Issue #{iid}] {title}\n\n{body}".strip()
            events.append(ConnectorEvent(
                key=f"issue-{iid}",
                content=content,
                metadata={
                    "source": "gitlab-api",
                    "issue_iid": iid,
                    "title": title,
                    "project": str(project_id),
                    "ingress_channel": "gitlab",
                    "ingress_session_id": session_id,
                    "hitl_target": {"channel": "gitlab", "session_id": session_id},
                },
                updated_at=issue.get("updated_at", ""),
            ))

        log.info("Fetched %d issues from project %s (label=%s)", len(events), project_id, labels)
        return events

    # ── Post-processing ──────────────────────────────────────────────

    async def on_complete(self, job: ConnectorJob) -> None:
        """Post AI result as issue note."""
        token = os.environ.get("GITLAB_TOKEN", "")
        project_id = os.environ.get("GITLAB_PROJECT_ID", "")
        if not token or not project_id:
            return

        for result in job.results:
            if result.status != "success" or not result.result:
                continue
            try:
                issue_iid = int(result.key.split("-", 1)[1])
            except (IndexError, ValueError):
                continue
            body = result.result + "\n\n---\n<sub>Generated by aide</sub>"
            await self._post_note(issue_iid, body, token, project_id)

    # ── GitLab API helpers ───────────────────────────────────────────

    @staticmethod
    async def _post_note(
        issue_iid: int, body: str, token: str, project_id: str,
    ) -> None:
        """Post a note on an issue."""
        base = _gitlab_base_url()
        url = f"{base}/api/v4/projects/{project_id}/issues/{issue_iid}/notes"
        async with httpx.AsyncClient(headers=_gitlab_headers(token), timeout=30) as client:
            try:
                resp = await client.post(url, json={"body": body})
                if resp.status_code in (200, 201):
                    log.info("Noted on project %s issue #%d", project_id, issue_iid)
                else:
                    log.error("Note failed (%d): %s", resp.status_code, resp.text)
            except Exception as exc:
                log.error("Error noting on project %s issue #%d: %s", project_id, issue_iid, exc)

    # ── Issue/MR resolution ──────────────────────────────────────────

    @staticmethod
    async def _resolve_issue_from_mr(
        mr_iid: int, token: str, project_id: str,
    ) -> int | None:
        """MR iid -> source branch -> parse issue number."""
        try:
            base = _gitlab_base_url()
            data = await _gl_api_get(
                f"{base}/api/v4/projects/{project_id}/merge_requests/{mr_iid}", token)
            branch = data.get("source_branch", "")
            issue_iid = GitLabIssueConnector._parse_issue_from_branch(branch)
            if issue_iid is None:
                log.warning("Cannot map MR !%d branch '%s' back to issue", mr_iid, branch)
            return issue_iid
        except Exception as exc:
            log.warning("Failed to resolve issue from MR !%d: %s", mr_iid, exc)
            return None

    @staticmethod
    def _parse_issue_from_branch(branch: str) -> int | None:
        """aide-issue-{N} -> N."""
        m = re.match(r"aide-issue-(\d+)", branch)
        return int(m.group(1)) if m else None

    @staticmethod
    def _project_path(payload: dict) -> str:
        """Extract project path from webhook payload."""
        project = payload.get("project", {})
        return project.get("path_with_namespace", "")

