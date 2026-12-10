---
name: code_review
description: Code review checklist covering quality, security, and best practices
always: false
---
# Code Review

Structured checklist for reviewing code changes.

## Correctness

- Does the code do what the author intended?
- Are edge cases handled (empty inputs, nulls, boundary values)?
- Are error paths handled gracefully?
- Do loops and recursion terminate correctly?

## Security

- No hardcoded secrets, tokens, or credentials.
- User input is validated and sanitised before use.
- SQL queries use parameterised statements, not string concatenation.
- File paths are validated to prevent path traversal.
- Dependencies are from trusted sources and pinned to specific versions.

## Code Quality

- Functions and variables have descriptive names.
- No dead code, commented-out blocks, or TODO items left unresolved.
- DRY: duplicated logic is extracted into shared functions.
- Functions are focused — each does one thing well.
- Complex logic has explanatory comments.

## Performance

- No unnecessary allocations inside hot loops.
- Database queries are efficient (indexes, avoiding N+1).
- Large collections are processed lazily or in batches where appropriate.

## Testing

- New logic has corresponding tests.
- Tests cover happy path, edge cases, and error conditions.
- Tests are deterministic — no flaky timing or ordering dependencies.
- Mocks are used for external dependencies.

## Review Output

When performing a review, structure feedback as:

1. **Critical** — must fix before merge (bugs, security issues)
2. **Suggestion** — recommended improvements (readability, performance)
3. **Nit** — minor style or preference items (optional to address)
