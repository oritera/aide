# Scenario 2: Daily Report Task

## User Goal
"I need a daily report that summarizes project activity."

## Implementation
```bash
# 1. Attach existing project
aide workspace attach /path/to/project

# 2. Create daily report task
aide task create daily-report -w <workspace> \
  --pattern research \
  --cron "0 9 * * 1-5" \
  --description "Summarize yesterday's commits and issues"

# 3. Start worker
aide worker <workspace>
```

## Verification
```bash
# Manual trigger to test
aide task run daily-report -w <workspace>

# Check execution history
aide task sessions daily-report -w <workspace>
```
