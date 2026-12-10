"""GitHub Issue Connector — fetch issues/comments and post AI responses.

Dual-mode operation:
  - **Action mode**: reads the event payload from ``GITHUB_EVENT_PATH``
    and handles issues, issue comments, and PR review comments.
  - **API mode**: queries the GitHub REST API for open issues matching a
    label filter (default: ``aide``).
  - **Optional polling**: set ``AIDE_GITHUB_POLL_CRON`` before workspace
    startup to register the connector on the built-in cron scheduler.

Session persistence is handled by the SessionManager which stores JSONL
files under ``.aide/sessions/``.

On completion the connector posts a comment to the issue.
Git operations are handled by the AI agent itself, guided by the
builtin ``github_ci`` skill. The platform remains git-repo-centric;
GitHub is only an ingress and collaboration surface.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

import httpx

from intent_claw.connector.base import BaseConnector, ConnectorConfig, ConnectorEvent, ConnectorJob

log = logging.getLogger(__name__)


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _issue_session_id(repo: str, issue_number: int) -> str:
    return f"{repo}#{issue_number}"


async def _gh_api_get(url: str, token: str) -> dict:
    async with httpx.AsyncClient(headers=_github_headers(token), timeout=30) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()


class GitHubIssueConnector(BaseConnector):
    config = ConnectorConfig(
        name="github-issues",
        description="Fetch and process GitHub issues via AI",
        mode="sequential",
        timeout_per_event=300,
        retry=1,
        stop_on_failure=False,
        enabled=True,
    )

    async def fetch(self) -> list[ConnectorEvent]:
        """Dual-mode: Action mode reads event payload, API mode queries issues."""
        token = os.environ.get("GITHUB_TOKEN", "")
        if not token:
            log.error("GITHUB_TOKEN not set")
            return []

        if os.environ.get("GITHUB_ACTIONS") == "true":
            return await self._fetch_from_action(token)
        return await self._fetch_from_api(token)

    # ── Action mode ──────────────────────────────────────────────────

    async def _fetch_from_action(self, token: str) -> list[ConnectorEvent]:
        """Parse the GitHub Actions event payload (issues / comment / review)."""
        event_path = os.environ.get("GITHUB_EVENT_PATH", "")
        if not event_path or not Path(event_path).exists():
            log.error("GITHUB_EVENT_PATH not set or file missing")
            return []

        payload = json.loads(Path(event_path).read_text(encoding="utf-8"))
        event_name = os.environ.get("GITHUB_EVENT_NAME", "")
        repo = os.environ.get("GITHUB_REPOSITORY", "")

        if event_name == "issues":
            issue = payload.get("issue", {})
            number = issue.get("number", 0)
            title = issue.get("title", "")
            body = issue.get("body", "") or ""
            session_id = _issue_session_id(repo, number)
            content = f"[Issue #{number}] {title}\n\n{body}".strip()
            return [ConnectorEvent(
                key=f"issue-{number}",
                content=content,
                metadata={
                    "issue_number": number,
                    "title": title,
                    "source": "github-actions",
                    "repo": repo,
                    "ingress_channel": "github",
                    "ingress_session_id": session_id,
                    "hitl_target": {"channel": "github", "session_id": session_id},
                },
                updated_at=issue.get("updated_at", ""),
            )]

        if event_name == "issue_comment":
            sender = payload.get("sender", {})
            if sender.get("type") == "Bot":
                log.info("Skipping bot comment")
                return []
            issue = payload.get("issue", {})
            comment = payload.get("comment", {})
            body = comment.get("body", "") or ""
            if not body:
                return []
            if issue.get("pull_request"):
                number = await self._resolve_issue_from_pr(
                    issue["number"], token, repo)
                if number is None:
                    return []
            else:
                number = issue.get("number", 0)
            session_id = _issue_session_id(repo, number)
            return [ConnectorEvent(
                key=f"issue-{number}",
                content=body,
                metadata={
                    "issue_number": number,
                    "source": "github-actions",
                    "repo": repo,
                    "ingress_channel": "github",
                    "ingress_session_id": session_id,
                    "hitl_target": {"channel": "github", "session_id": session_id},
                },
                updated_at=issue.get("updated_at", ""),
            )]

        if event_name == "pull_request_review_comment":
            sender = payload.get("sender", {})
            if sender.get("type") == "Bot":
                log.info("Skipping bot review comment")
                return []
            pr = payload.get("pull_request", {})
            branch = pr.get("head", {}).get("ref", "")
            number = self._parse_issue_from_branch(branch)
            if number is None:
                return []
            comment = payload.get("comment", {})
            body = comment.get("body", "") or ""
            if not body:
                return []
            path = comment.get("path", "")
            line = comment.get("line") or comment.get("original_line", "")
            if path:
                body = f"[Review comment on `{path}`" + (f":{line}" if line else "") + f"]\\n\\n{body}"
            session_id = _issue_session_id(repo, number)
            return [ConnectorEvent(
                key=f"issue-{number}",
                content=body,
                metadata={
                    "issue_number": number,
                    "source": "github-actions",
                    "repo": repo,
                    "ingress_channel": "github",
                    "ingress_session_id": session_id,
                    "hitl_target": {"channel": "github", "session_id": session_id},
                },
                updated_at=pr.get("updated_at", ""),
            )]

        log.warning("Unsupported event type: %s", event_name)
        return []

    # ── API mode ─────────────────────────────────────────────────────

    async def _fetch_from_api(self, token: str) -> list[ConnectorEvent]:
        """Query GitHub API for open issues with the configured label."""
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        if not repo:
            log.error("GITHUB_REPOSITORY not set")
            return []

        labels = os.environ.get("GITHUB_ISSUE_LABELS", "aide")
        url = f"https://api.github.com/repos/{repo}/issues"
        params = {"state": "open", "labels": labels, "per_page": "20"}

        async with httpx.AsyncClient(headers=_github_headers(token), timeout=30) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            issues = resp.json()

        events: list[ConnectorEvent] = []
        for issue in issues:
            if issue.get("pull_request"):
                continue
            number = issue["number"]
            title = issue.get("title", "")
            body = issue.get("body", "") or ""
            session_id = _issue_session_id(repo, number)
            content = f"[Issue #{number}] {title}\n\n{body}".strip()
            events.append(ConnectorEvent(
                key=f"issue-{number}",
                content=content,
                metadata={
                    "source": "github-api",
                    "issue_number": number,
                    "title": title,
                    "repo": repo,
                    "ingress_channel": "github",
                    "ingress_session_id": session_id,
                    "hitl_target": {"channel": "github", "session_id": session_id},
                },
                updated_at=issue.get("updated_at", ""),
            ))

        log.info("Fetched %d issues from %s (label=%s)", len(events), repo, labels)
        return events

    # ── Post-processing ──────────────────────────────────────────────

    async def on_complete(self, job: ConnectorJob) -> None:
        """Post AI result as issue comment."""
        token = os.environ.get("GITHUB_TOKEN", "")
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        if not token or not repo:
            return

        for result in job.results:
            if result.status != "success" or not result.result:
                continue
            try:
                issue_number = int(result.key.split("-", 1)[1])
            except (IndexError, ValueError):
                continue
            body = result.result + "\n\n---\n<sub>Generated by aide</sub>"
            await self._post_comment(issue_number, body, token, repo)

    # ── GitHub API helpers ───────────────────────────────────────────

    @staticmethod
    async def _post_comment(
        issue_number: int, body: str, token: str, repo: str,
    ) -> None:
        """Post a comment on an issue."""
        url = f"https://api.github.com/repos/{repo}/issues/{issue_number}/comments"
        async with httpx.AsyncClient(headers=_github_headers(token), timeout=30) as client:
            try:
                resp = await client.post(url, json={"body": body})
                if resp.status_code in (200, 201):
                    log.info("Commented on %s#%d", repo, issue_number)
                else:
                    log.error("Comment failed (%d): %s", resp.status_code, resp.text)
            except Exception as exc:
                log.error("Error commenting on %s#%d: %s", repo, issue_number, exc)

    # ── Issue/PR resolution ──────────────────────────────────────────

    @staticmethod
    async def _resolve_issue_from_pr(
        pr_number: int, token: str, repo: str,
    ) -> int | None:
        """PR number -> head branch -> parse issue number."""
        try:
            data = await _gh_api_get(
                f"https://api.github.com/repos/{repo}/pulls/{pr_number}", token)
            branch = data.get("head", {}).get("ref", "")
            issue_number = GitHubIssueConnector._parse_issue_from_branch(branch)
            if issue_number is None:
                log.warning("Cannot map PR #%d branch '%s' back to issue", pr_number, branch)
            return issue_number
        except Exception as exc:
            log.warning("Failed to resolve issue from PR #%d: %s", pr_number, exc)
            return None

    @staticmethod
    def _parse_issue_from_branch(branch: str) -> int | None:
        """aide-issue-{N} -> N."""
        m = re.match(r"aide-issue-(\d+)", branch)
        return int(m.group(1)) if m else None

