---
name: __heartbeat__
description: Periodic workspace health check and status update
session_mode: new
publish_outbound: false
cron_expr: "0 9 * * 1-5"
enabled: false
---

You are performing a scheduled workspace heartbeat check.

## Instructions

1. **Check workspace status**
   - Review `playbook/`, `cases/`, and `knowledge/` for current durable context
   - Review shared runtime memory for live pending items if needed
   - Use glob() to scan for recent changes in the project
   - Check if there are any unresolved issues or stale tasks

2. **Update experience**
   - Write durable findings to craft docs under the repo root
   - Use shared runtime memory only for live coordination facts
   - Track recurring patterns or issues in `playbook/`

3. **Notify if urgent**
   - If anything requires immediate attention, use send_message() to notify
   - Otherwise, complete silently

Keep the check concise and focused. Do not make changes to the project unless explicitly needed.
