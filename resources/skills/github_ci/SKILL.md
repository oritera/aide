---
name: github_ci
description: Repo-centric git workflow with optional GitHub collaboration
always: false
---
# GitHub CI / Connector Workflow

When the prompt references a GitHub issue (for example `[Issue #N]` or `#N`),
that issue is only the task ingress and collaboration surface.
The repository itself remains the source of truth. Manage git state directly.
Do not assume infrastructure has already prepared the correct branch.
Detect the issue number from the prompt when it is present.

## Inspect Git State First

Before editing files, inspect the current repository state:

```bash
git status --short
git branch --show-current
git remote -v
```

If the task is read-only, advisory, or question-only, stay on the current
branch and do not force a commit, push, or PR.

## Choose Branch Deliberately

If the issue requires repository changes, decide whether to reuse an existing
task branch or create one yourself.

- Reuse an existing task branch when it is clearly the right one.
- Use clear, descriptive branch names. Including an issue number is optional
  metadata, not a platform requirement.

Typical flow:

1. Detect the issue number.
2. Inspect current git state.
3. Reuse an existing task branch only if it clearly matches the task.
4. Otherwise create a branch from the right base branch.
5. Implement and verify the requested change.

## Commit / Push / PR

Only perform git write operations when there are relevant repository changes to
share.

- Stage only files related to the task.
- Use a conventional commit prefix: `feat:`, `fix:`, `refactor:`, `docs:`,
  `chore:`, `test:`.
- Re-check the active branch before pushing:

```bash
BRANCH=$(git branch --show-current)
git push -u origin "$BRANCH"
```

- Create a PR only when there is a reviewable repository change and the repo
  workflow benefits from a PR.
- If the task produces no repository diff, skip commit, push, and PR creation.

## Optional GitHub Sync With `gh`

Use `gh` only when the repository is hosted on GitHub and remote collaboration
adds value. Keep GitHub metadata explicit instead of relying on platform logic.

- Read task context:

```bash
gh issue view <issue-number>
```

- Post plan or progress updates back to the issue:

```bash
gh issue comment <issue-number> --body "<status update>"
```

- Create or update a PR when useful:

```bash
gh pr create --title "<title>" --body "<summary>"
gh pr edit <pr-number> --body "<updated summary>"
```

- If you want GitHub-side continuity between an issue and a PR without
  auto-closing the issue, prefer neutral references such as `Refs #N` and/or
  post the PR URL back to the issue as a comment.
- Do not rely on issue auto-close behavior unless the user explicitly asks for it.

## Rules

- Manage git state explicitly; do not assume the current branch is already correct.
- Treat the git repository as primary state; treat GitHub as optional remote context.
- If you switch branches, make sure you understand and preserve any
  pre-existing local changes.
- Never commit secrets or `.env` files.
- Use selective `git add`; not all changed files may be relevant.
- Do not assume PR creation is required.
- If the prompt does not reference a GitHub issue, do not force issue-specific
  remote steps.
