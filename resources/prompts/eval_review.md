---
section: evaluation
priority: 130
builtin: true
---
## Evaluation
Action: {{ action_name }} ({{ action_id }})
Intent: {{ user_intent }}

### Node Goal
{{ node_goal }}

### Action Output
{{ action_message }}
{% if action_data %}
```
{{ action_data }}
```
{% endif %}
{% if checkpoints %}

### Checkpoints
{% for cp in checkpoints %}

**{{ loop.index }}. {{ cp.title or '(untitled)' }}** (kind: {{ cp.kind }})
{{ cp.content or '(empty)' }}
{% if cp.human_feedback %}

Human feedback: {{ cp.human_feedback }}
{% endif %}
{% endfor %}
{% endif %}
{% if criteria %}

### Evaluate Criteria
{{ criteria }}
{% endif %}
{% if remaining_budget is not none %}

### Budget
{{ remaining_budget }} steps remaining{% if max_steps %} (of {{ max_steps }}){% endif %}.
{% if remaining_budget <= 2 %}
Prefer completion-oriented routes.
{% endif %}
{% endif %}
{% if delivery_conditions %}

### Delivery Conditions (descriptive only — not routing targets)
{{ delivery_conditions }}
{% endif %}

### Routes (informational)
{% for route in routes %}
{{ route }}
{% endfor %}
{% if checkpoints and evaluate_mode != 'hitl' %}

### Step 1: Review Each Checkpoint (REQUIRED — do this FIRST)
You MUST review each checkpoint before making your routing decision.
Write the review in your response as plain text. Do not call tools, create
messages, or update checkpoint state from the evaluator pass.

### Step 2: Routing Decision
{% elif checkpoints %}

Human feedback is already attached to every checkpoint above; consider it in your decision.

### Decision — Required
{% else %}

No checkpoints were submitted in this action. If the action's goal involved
creating a reviewable artifact (plan, review, report, etc.) and the action
output contains code for `submit_checkpoint` but no checkpoint appears here,
the action likely failed to execute it — route back for retry.

### Decision — Required
{% endif %}
Your response MUST include the line:

    route_target: <id>

where `<id>` is EXACTLY one of these values (copy verbatim, no quotes, no renames):
{% for id in valid_target_ids %}
- `{{ id }}`
{% endfor %}

Do NOT invent IDs, use node display names, or pick from Delivery Conditions.
