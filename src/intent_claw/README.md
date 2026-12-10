# intent_claw

User-facing agent layer on top of `intent_core`.

## Modules

| Module | Description |
|--------|-------------|
| `agent/` | AgentLoop + ContextBuilder |
| `memory/` | Workspace `memory.md` and `history.md` runtime files |
| `session/` | JSONL persistence with metadata |
| `channels/` | DingTalk / Feishu / Telegram adapters |
| `gateway/` | FastAPI HTTP gateway |
| `skills/` | SKILL.md prompt assets |
| `patterns/` | YAML pattern execution |
| `hooks/` | Lifecycle hooks (Shell / Python) |
| `sandbox/` | Docker sandbox + MTP RPC |
| `cron/` | Scheduled tasks (SQLite) |

## Memory Files

- **memory.md**: Long-term facts, overwritten by LLM during consolidation
- **history.md**: Append-only timeline with UTC timestamps

```python
memory.read_long_term()              # full memory.md text
memory.write_long_term(new_content)  # overwrite
memory.append_history("summary")     # [YYYY-MM-DD HH:MM] summary
```

## Session JSONL Format

First line is metadata, followed by message dicts:

```jsonl
{"_type": "metadata", "id": "cli:direct", "created_at": "..."}
{"role": "user", "content": "hello"}
{"role": "assistant", "content": "hi"}
```

## Execution Entrypoints

- `AgentLoop.handle(request)` is the single execution entrypoint — all requests (chat, task, HITL) go through this
- Session context is automatically restored via `SessionManager.get_or_create(session_id)` from JSONL — no explicit resume mechanism needed
- HITL resolution is metadata injection (`HITL_RESOLUTION_KEY`) on the same execution path
- Interactive `aide chat` uses the same outbound event path as channels and gateway, including streamed `TEXT_DELTA` and `NODE_RESULT`

## Workspace Structure

```
~/.aide/workspaces/<workspace>/
├── .aide/
│   ├── workspace.db
│   ├── sessions/
│   ├── memory.md
│   └── history.md
├── skills/
└── patterns/
```

