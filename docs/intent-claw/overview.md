# intent_claw

`intent_claw` 是 `intent_core` 之上的用户交互层，负责 workspace 生命周期、统一执行链、session 持久化、hooks、connectors、channels 和 gateway。

## 模块概览

```text
agent/       AgentLoop + ContextBuilder
channels/    CLI / DingTalk / Feishu / Telegram adapters
connector/   connector discovery, jobs, dedup, persistence
cron/        APScheduler wrapper
gateway/     FastAPI API surface
hooks/       lifecycle hooks
memory/      long-term memory + daily logs
patterns/    named pattern execution
recorder.py  EventBus -> workspace.db tracing
scheduler.py SessionScheduler with per-session locks
session/     JSONL session persistence
tools/       workspace-scoped tool namespace
workspace/   WorkspaceManager + catalog + lifecycle
```

## 当前执行模型

统一执行链：

```text
input source
    -> ExecutionRequest
    -> ExecutionGateway.deliver()
    -> WorkspaceManager.ensure_started()
    -> SessionScheduler.submit()
    -> AgentLoop.handle()
```

说明：

- `AgentLoop.handle()` 是唯一公开执行入口。
- `resume_session()` 只是 `handle()` 的便捷封装。
- 交互式 `aide chat`、channels、gateway 和 connectors 共享同一套 outbound 语义。

## 快速开始

### 交互式 CLI

```bash
aide chat -w D:/repo/my-project
```

常用命令：

- 直接输入文本：普通对话
- `/new`：清空当前对话并归档旧上下文
- `/run <pattern> [input]`：执行 named pattern
- `/quit`：退出

session 恢复：

```bash
aide chat -w D:/repo/my-project --session direct
aide chat -w D:/repo/my-project --session cli:direct
aide chat -w D:/repo/my-project --jsonl D:/tmp/session.jsonl
```

当前 CLI 规则：

- `--session direct` 会归一化为线程 `cli:direct`
- `--session cli:direct` 会直接恢复该 conversation
- 交互式 CLI 会渲染 `TEXT_DELTA`、`NODE_RESULT`、`FINAL`

### Gateway

```bash
aide gateway -p 8000
```

详见 [intent_gateway.md](./intent_gateway.md)。

### Workspace 管理

```bash
aide workspace attach D:/repo/my-project
aide workspace new D:/repo/new-project
aide workspace list
aide workspace show my-project
```

## Workspace 结构

当前实现区分：

- `config root`：skills / patterns / connectors / hooks / tools 的配置根
- `data root`：sessions、memory、workspace.db、connector results 的数据根

data root 关键结构：

```text
<data_root>/
├── .aide/
│   ├── workspace.db
│   └── sessions/
├── memory/
├── sessions/          # connector markdown reports 等用户可见输出
├── skills/
├── patterns/
├── connectors/
└── tools/
```

## Session 与持久化

### JSONL sessions

JSONL 文件位于 `.aide/sessions/`，首行是 metadata：

```jsonl
{"_type": "metadata", "id": "cli:direct", "created_at": "..."}
{"role": "user", "content": "hello"}
{"role": "assistant", "content": "hi"}
```

### workspace.db

`WorkspaceRecorder` 会把 agent/runtime 事件写入 `workspace.db`。

主要表：

- `sessions`
- `agent_events`

Schema 说明：

- `sessions` 表仍有 `chat_id` 列
- 这只是当前物理 schema 的保留字段
- 请求和执行模型使用的是 `session_id`

## Prompt 构造

当前 prompt 体系遵循两条原则：

- `intent-claw` 统一拥有顶层 assistant identity
- channel 只保留事实性来源信息，不再切换不同平台的人设或规则

普通对话里：

- `system prompt` 由 `ContextBuilder.build_system_prompt()` 统一构造
- 当前用户输入会先经过 chat prompt compiler，再作为 `user prompt`
- session 历史会单独作为 `message_history` 传给 executor，而不是拼进 system prompt

pattern / APG 里：

- 顶层仍然复用同一个 Claw system prompt
- 每个 APG 节点的 `user prompt` 由 `intent-core` 提供的 APG `PromptCompiler` 单独编译

当前统一的是底层 composable compiler 能力；`claw/chat/apg` 分别在调用方组装各自的 compiler，而不是在 core 层按 scene 分流。

binding 语义也已经统一为“外部上下文 -> workspace”的通用映射，可用于 issue、thread、group、channel 等不同场景，而不是 DingTalk 特化流程。

详见 [prompt-construction.md](./prompt-construction.md)。

## Hooks

当前支持的关键事件：

- `before_message`
- `before_turn`
- `before_node`
- `node_approval`
- `before_pattern`
- `before_tool_use`
- `before_connector_job`
- `after_message`
- `after_turn`
- `after_node`
- `after_pattern`
- `after_tool_use`
- `after_connector_job`

详见 [hooks.md](./hooks.md)。

## Connectors

connector job 通过统一执行链处理每条 event。

当前保证：

- connector metadata 进入 request scope
- `shell()` 会把 request metadata 注入子进程 `AIDE_*` env
- 不会修改全局 `os.environ`
- `before_connector_job` 改写 workspace 后，执行与持久化都会切换到新的 runtime

## Recorder 与 EventBus

workspace 启动时会创建 recorder，并通过 `AgentLoop.bind_event_bus()` 统一重绑：

- `event_bus`
- executor event bus
- streaming bridge
- tool context event bus
- HITL bridge

这样 recorder 接管后，session 归属和 outbound 流都保持一致。

## 进一步阅读

- [prompt-construction.md](./prompt-construction.md)
- [concepts.md](./concepts.md)
- [unified-execution-gateway.md](./unified-execution-gateway.md)
- [scheduling-architecture.md](./scheduling-architecture.md)
- [workspace-lifecycle.md](./workspace-lifecycle.md)
- [hooks.md](./hooks.md)
- [hitl-bridge.md](./hitl-bridge.md)
- [test-intent-claw.md](./test-intent-claw.md)

