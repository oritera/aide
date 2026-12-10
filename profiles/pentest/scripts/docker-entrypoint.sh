#!/bin/bash
set -e

# Optional nuclei corpus mount.
if [ -d /pentest/nuclei-templates ]; then
  ln -sfn /pentest/nuclei-templates /root/nuclei-templates
fi

# Seed packaged overlay resources into the mutable global resource root.
RESOURCE_SRC="/opt/aide-for-pentest/resources"
RESOURCE_DST="/data/intent/resources"
if [ -d "$RESOURCE_SRC" ]; then
  mkdir -p "$RESOURCE_DST"
  for dir in templates prompts skills tools patterns tasks; do
    if [ -d "$RESOURCE_SRC/$dir" ]; then
      mkdir -p "$RESOURCE_DST/$dir"
      cp -an "$RESOURCE_SRC/$dir/." "$RESOURCE_DST/$dir/" 2>/dev/null || true
    fi
  done
fi

# Generate runtime config from environment if the workspace has none.
CONFIG_YAML="/workspace/config.yaml"
CODEX_MODEL="${AIDE_CODEX_MODEL:-${AIDE_MODEL:-gpt-5.4}}"
CLAUDE_MODEL="${AIDE_CLAUDE_MODEL:-claude-sonnet-4-5}"

if [ ! -f "$CONFIG_YAML" ]; then
  cat > "$CONFIG_YAML" << EOF
provider:
  provider: ${AIDE_PROVIDER:-openai}
  model: ${AIDE_MODEL:-gpt-5.4}
  api_key: ${AIDE_API_KEY:-}
  base_url: ${AIDE_BASE_URL:-}

executors:
  codex:
    provider: codex
    model: ${CODEX_MODEL}
    api_key: ${AIDE_API_KEY:-}
    base_url: ${AIDE_BASE_URL:-}
  claude-code:
    provider: claude-code
    model: ${CLAUDE_MODEL}
    api_key: ${ANTHROPIC_API_KEY:-}
    base_url: ${ANTHROPIC_BASE_URL:-}

claw:
  data_root: /data/intent
  memory:
    min_relevance: 0.3
    max_recall_entries: 10
  memory_window: 50
  max_history: 40
  sandbox:
    enabled: false
  tool_namespaces: []
  extra_mcp_servers: {}
  gateway:
    host: "0.0.0.0"
    port: 8000
  channels: []
  registry:
    clawhub_url: ""
    clawhub_token: ""
    git_repo: ""
EOF
fi

# Ensure .intent/tools.yaml declares pentest tools.
INTENT_DIR="/workspace/.intent"
TOOLS_YAML="$INTENT_DIR/tools.yaml"
if [ ! -f "$TOOLS_YAML" ]; then
  mkdir -p "$INTENT_DIR"
  cat > "$TOOLS_YAML" << 'TOOLSEOF'
# Optional tools enabled for CTF worker
tools:
  - craft
  - nuclei_templates
  - task
  - agent
  - db
TOOLSEOF
fi

# Seed __default__ task with CTF coordinator if not customized.
DEFAULT_TASK_DIR="$INTENT_DIR/tasks/__default__"
DEFAULT_TASK_MD="$DEFAULT_TASK_DIR/TASK.md"
RESOURCE_DEFAULT="/opt/aide-for-pentest/resources/tasks/__default__/TASK.md"
if [ -f "$RESOURCE_DEFAULT" ] && [ ! -f "$DEFAULT_TASK_MD" ]; then
  mkdir -p "$DEFAULT_TASK_DIR"
  cp "$RESOURCE_DEFAULT" "$DEFAULT_TASK_MD"
fi

exec aide "$@"
