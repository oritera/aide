---
section: tool-docs
builtin: true
---
{% if has_checkpoint_tools %}
## Checkpoint Workflow

When your task requires a reviewable artifact, call `submit_checkpoint` inside a **python_exec tool call**:

```python
submit_checkpoint(
    kind="plan",
    title="Verification Plan",
    content="## Steps\n1. Scan targets\n2. ...",
)
```

- `kind`: checkpoint type (`"plan"`, `"review"`, `"report"`, …)
- `title`: short title shown to the reviewer
- `content`: markdown body of the artifact
- `options`: optional `list[str]` of reviewer button labels; omit or pass an empty list for free-form feedback only
- `labels`: optional semantic `list[str]` for reviewer filtering, e.g. `["security", "plan"]`

Use `ask_human(question, title="", context="")` inside python_exec when you need human input.

**⚠ Common failure**: writing `submit_checkpoint(...)` as text instead of executing it via python_exec. Text output is never executed — the checkpoint is NOT submitted unless you see a tool-result confirmation.
{% endif %}
{% if has_eval_tools %}

## Evaluation Turn
- evaluation(title=...) records a checkpoint review.
- State your chosen route_target (exact node ID) clearly in your response text.
{% endif %}
