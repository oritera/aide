# Scenario 1: GitHub Issue Assistant

## User Goal
"I want an assistant that monitors GitHub issues and auto-responds to common questions."

## Discovery
```bash
aide workspace catalog
# Check if github connector exists
```

## Implementation
```bash
# 1. Initialize workspace
aide workspace init

# 2. Create task for issue monitoring
aide task create issue-monitor -w <workspace> \
  --pattern research \
  --cron "*/15 * * * *"

# 3. Configure GitHub connector
aide workspace update <workspace> \
  --connectors '[{"type": "github", "repo": "owner/repo"}]'

# 4. Set environment variables
export GITHUB_TOKEN="ghp_..."

# 5. Start worker
aide worker <workspace>
```

## Verification
```bash
aide connector run github -w <workspace>
aide session list -w <workspace>
```
