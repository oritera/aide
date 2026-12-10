# GitHub Integration Guide

## Overview

aide is git-repo-centric. The GitHub connector is only an ingress layer that
turns GitHub issue activity into tasks for a repository workspace. The AI agent
manages git state itself via the `github_ci` skill, and may optionally use `gh`
to sync plan/progress/PR context back to GitHub.

GitHub supports two modes with different responsibilities:

- Global `channel`: real-time webhook ingress, outbound relay, and HITL reply transport.
- Workspace `connector`: polling/actions-mode ingestion with dedup, job tracking, and batch execution.

```
aide connector run github-issues -w .workspace
  → fetch open issues (label=aide)
  → AI inspects current git state
  → aide chat: AI implements changes
  → AI: optional branch reuse or creation
  → AI: selective commit + optional push / PR
  → AI: optional `gh` updates back to GitHub
  → on_complete: post comment to issue
```

The platform does not infer repo workflow from GitHub metadata. If the AI
chooses to open a PR or update the source issue, that continuity is handled
explicitly by the AI with git and `gh`, not by branch-name conventions or
platform fallback logic.

---

## Architecture: Responsibility Split

| Responsibility | Owner | Mechanism |
|----------------|-------|-----------|
| Branch selection | AI | `github_ci` skill + git commands |
| Code implementation | AI | Tool calls (edit/write) |
| Decide what to commit | AI | `github_ci` skill |
| Push + PR creation | AI | git + `gh` when needed |
| Issue status / plan sync | AI | `gh issue comment` when useful |
| Comment on issue | Connector | `on_complete()` callback |
| PR-linked comment handling | Connector (Action mode only) | Maps `aide-issue-{N}` branches back to issue sessions |

---

## Quick Start

### 1. Prerequisites

- Python 3.11+ with aide installed
- `gh` CLI authenticated (`gh auth login`)

### 2. Setup

```bash
# Attach workspace to target repo
aide workspace attach /path/to/target-repo

# Create the aide label
gh label create aide --color 0E8A16 --repo owner/repo

# Set environment
export GITHUB_TOKEN="$(gh auth token)"
export GITHUB_REPOSITORY="owner/repo"
export ANTHROPIC_API_KEY="sk-ant-xxx"
```

### 3. Run

```bash
aide connector run github-issues -w /path/to/target-repo/.workspace
```

Create an issue with the `aide` label, and the connector will:
1. Fetch it from the GitHub API
2. Hand the issue context to the AI agent
3. Let the AI inspect git state and decide whether it needs a dedicated branch
4. Let the AI implement changes and selectively commit if a repository diff is needed
5. Optionally let the AI push, create a PR, or post progress back to GitHub with `gh`
6. `on_complete` posts the AI response as an issue comment

Action mode can also accept PR-linked comments when the PR branch follows
`aide-issue-{N}`. This keeps the workflow issue-centric: PR comments are mapped
back to the originating issue session instead of creating a separate PR-native
session model. API mode still polls issues only.

---

## Dedup Mechanism

The connector tracks processed events via a cursor table in the global DB (`~/.aide/intent.db`). Each `(connector_name, event_key)` pair stores the last-seen `updated_at` timestamp.

| Scenario | Behavior |
|----------|----------|
| New issue | Processed (no cursor exists) |
| Unchanged issue | Skipped (`updated_at` <= cursor) |
| Issue with new comment | Processed (`updated_at` > cursor) |
| Previously failed | Retried (cursor status = error) |

This prevents duplicate processing during cron-scheduled or repeated manual runs.

---

## Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `GITHUB_TOKEN` | Yes | PAT with repo access |
| `GITHUB_REPOSITORY` | Yes | `owner/repo` format |
| `ANTHROPIC_API_KEY` | Yes | AI provider API key |
| `GITHUB_ISSUE_LABELS` | No | Label filter (default: `aide`) |
| `AIDE_GITHUB_POLL_CRON` | No | Optional cron expr for long-running workspace polling, e.g. `*/10 * * * *` |
| `ANTHROPIC_BASE_URL` | No | Custom API base URL (proxy) |

---

## Dual-Mode Operation

| Mode | Trigger | Use Case |
|------|---------|----------|
| **API mode** | `aide connector run` | Local/gateway polling |
| **Action mode** | GitHub Actions workflow | CI event-driven (aide's own repo) |

Both modes use the same connector. In Action mode, the workflow simply runs `aide connector run` with the appropriate environment variables set.

If you want aide to持续监听指定仓库, there are two supported paths:

1. GitHub Actions/webhook mode: trigger on `issues`, `issue_comment`, and
   `pull_request_review_comment`. This gives near-real-time issue/PR comment
   ingress and keeps PR comments mapped back to the originating `issue-{N}`
   session when the branch is named `aide-issue-{N}`.
2. Long-running polling mode: start the workspace runtime with
   `AIDE_GITHUB_POLL_CRON` set so the connector registers a cron job and polls
   labeled issues by `GITHUB_REPOSITORY` + `GITHUB_ISSUE_LABELS`.

---

## GitHub Actions Workflow

The workflow (`.github/workflows/aide-issue.yml`) can stay minimal - it only
handles environment setup/event filtering and delegates all logic to the
connector:

```yaml
- name: Run connector
  run: aide connector run github-issues -w .workspace
```

Branch management, commits, and PR creation are handled by the AI agent.
GitHub-side continuity is explicit AI behavior, not platform automation.

---

## Workspace Structure

```
target-repo/
├── .workspace/
│   ├── AGENTS.md                    # AI project instructions
│   ├── connectors/
│   │   └── github_connector.py      # GitHub issue connector
│   ├── skills/
│   └── patterns/
└── src/                             # project source code
```

---

## Troubleshooting

| Problem | Check |
|---------|-------|
| No issues found | `GITHUB_TOKEN` and `GITHUB_REPOSITORY` set? Issues have `aide` label? |
| AI doesn't create PR or issue update | `gh auth status` ok? `git config user.name` set? |
| PR review comment not processed | Check branch naming is `aide-issue-{N}` and event mode is GitHub Actions/webhook |
| Comment not posted | `GITHUB_TOKEN` has `issues: write` permission? |
| Duplicate processing | Check cursor table: `sqlite3 ~/.aide/intent.db "SELECT * FROM connector_cursors"` |

