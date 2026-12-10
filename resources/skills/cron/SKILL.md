---
name: cron
description: Scheduling guidance for reminders, recurring tasks, and one-time jobs
always: false
---
# Cron & Scheduling

Guidelines for setting up scheduled and recurring tasks.

## Cron Expression Format

Standard five-field cron expressions: `minute hour day-of-month month day-of-week`

| Field         | Values      | Special Characters |
|---------------|-------------|--------------------|
| Minute        | 0-59        | * , - /            |
| Hour          | 0-23        | * , - /            |
| Day of month  | 1-31        | * , - /            |
| Month         | 1-12        | * , - /            |
| Day of week   | 0-6 (Sun=0) | * , - /            |

### Common Examples

- `0 9 * * 1-5` — weekdays at 09:00
- `*/15 * * * *` — every 15 minutes
- `0 0 1 * *` — first day of each month at midnight
- `30 14 * * 3` — Wednesdays at 14:30

## Reminders

- Confirm the timezone with the user before scheduling.
- Include a clear, actionable message in the reminder payload.
- For one-time reminders, prefer a specific datetime over a cron expression.

## Recurring Tasks

- Define what the task should do on each execution.
- Include a trigger prompt that provides enough context for the agent to act.
- Set reasonable intervals — avoid scheduling more frequently than needed.

## Best Practices

1. **Idempotency** — recurring tasks should be safe to run multiple times.
2. **Failure handling** — consider what happens if an execution fails or is skipped.
3. **Monitoring** — log each execution outcome for later review.
4. **Overlap prevention** — ensure long-running tasks complete before the next trigger.
5. **Cleanup** — remove jobs that are no longer needed to avoid resource waste.
