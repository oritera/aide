---
name: git_ops
description: Git workflow operations (commit, branch, diff, log, PR)
always: false
---
# Git Operations

Guidelines for performing git workflow operations.

## Core Operations

### Commits
- Write clear, concise commit messages in imperative mood ("Add feature", not "Added feature").
- Keep commits atomic — one logical change per commit.
- Use conventional commit prefixes when the project follows that convention: `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`.

### Branching
- Create feature branches from the main branch: `git checkout -b feature/description`.
- Use descriptive branch names that reflect the change.
- Keep branches short-lived; merge or rebase frequently to avoid drift.

### Diffing and Review
- Use `git diff --stat` for an overview before reviewing full diffs.
- Review staged changes with `git diff --cached` before committing.
- Look for unintended changes, debug code, or secrets before committing.

### History
- Use `git log --oneline -20` for a quick overview.
- Use `git log --all --graph --oneline` to visualise branch topology.
- Use `git blame` to understand why a specific line was changed.

## Pull Requests

- Title should be concise (under 72 characters).
- Body should include: summary of changes, motivation, and test plan.
- Reference related issues explicitly when useful, for example `Refs #N`.
- Use auto-close keywords only when the user explicitly wants issue closure.
- Request review from relevant team members.

## Safety Rules

- Never force-push to shared branches without explicit confirmation.
- Never commit secrets, credentials, or `.env` files.
- Always check `git status` before committing to avoid unintended files.
- Prefer `git stash` over discarding changes when switching context.
