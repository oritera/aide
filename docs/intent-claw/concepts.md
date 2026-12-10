# intent_claw 核心概念

本文档描述当前实现。

## 语义边界

### Workspace

- `workspace` 是资源和运行时的边界。
- `WorkspaceManager` 负责 workspace 的创建、启动、停止、删除和资源同步。
- 一个 workspace 启动后会拥有独立的 `AgentLoop`、`SessionScheduler`、`WorkspaceRecorder` 和 connector runtime。

### Session

- `session_id` 是同一对话线程的键。
- 内部完整会话 ID 由 `{channel}:{session_id}` 组成，例如 `cli:direct`、`telegram:67890`、`github:owner/repo#42`。
- `SessionScheduler` 以 `{channel}:{session_id}` 为锁键，保证同一会话串行执行。

对于 subagent：

- 每个 subagent 也是独立的 `session_id`
- `parent_session_id` 只表达父子 delegation 关系
- `execution_id` 只表示该 session 内的一次具体执行，不承担会话身份语义

说明：
- 运行时和 API 都使用 `session_id`。
- `workspace.db` 的 `sessions` 表仍保留 `chat_id` 列名，用来存储该线程的原始键，这是当前持久化 schema 的保留字段，不代表新的请求模型仍使用 `chat_id`。

### Turn

- 一个 turn 就是一条 `ExecutionRequest` 对应的一次执行。
- turn 由 `AgentLoop.handle()` 处理。
- 如果启用了 outbound 发布，同一个 turn 会产出 `FINAL`、`TEXT_DELTA`、`NODE_RESULT` 或 `HUMAN_INPUT_REQUEST` 事件。

### Channel

- `channel` 表示消息来自哪里，例如 `cli`、`api`、`telegram`、`github`。
- channel 负责把外部平台字段翻译为 `ExecutionRequest`。
- 进入 `ExecutionGateway` 之后，执行链只关心 `workspace`、`channel`、`session_id`。

## 核心执行对象

### ExecutionRequest

统一执行信封，当前字段如下：

```python
class ExecutionRequest(BaseModel):
    source: str = ""
    channel: str
    session_id: str
    content: str
    task_id: str = ""
    publish_outbound: bool = False
    execution: PatternExecutionSpec | None = None
    job_id: str = ""
    metadata: dict[str, Any] = {}
```

字段含义：

- `task_id`：显式指定 task；否则由 `SessionScheduler` 通过路由规则或显式 `__default__` task 解析。
- `execution`：内部执行规范；进入 `AgentLoop` 前必须已经解析完成。
- `publish_outbound=True`：要求通过 `EventBus` 发布 outbound 消息，而不是只返回最终字符串。
- `metadata`：请求级上下文，例如 `sender_id`、`media`、`resume_from_session`、connector metadata。

### ExecutionGateway

- 负责把请求路由到目标 workspace。
- 路由优先级：
  1. workspace 绑定的 `(channel, session_id)`
  2. `RoutingConfig.routes`
  3. `RoutingConfig.default_workspace`
  4. gateway 默认 workspace

### SessionScheduler

- workspace 内唯一执行入口是 `submit()`。
- 它在进入 `AgentLoop.handle()` 前做两件事：
  1. 优先消费 pending HITL reply
  2. 获取 per-session lock

它还负责：

- `start_loop()`：消费 EventBus input channel
- `spawn()`：创建隔离的子 `AgentLoop` 执行后台任务
- `shutdown()`：统一关闭主循环、后台任务和 spawn 任务

### AgentLoop

`AgentLoop.handle()` 是当前唯一公开执行入口。

它负责：

- 加载或恢复会话历史
- 设置 request-scoped context
- 执行 hooks
- 调用 executor / pattern
- 把结果写回 JSONL session
- 在需要时发布 outbound 事件

辅助接口：

- `resume_session(prompt, session_id=..., jsonl_path=...)`
- `bind_event_bus(event_bus)`

## Prompt 编译

每次 LLM 调用的输入由三条独立的编译管线产生：

- **System Prompt** — `ContextBuilder.build_system_prompt()` → XML
- **Chat User Prompt** — `ContextBuilder.build_user_prompt()` → XML
- **APG Node Prompt** — `create_apg_compiler()` + claw `extra_sections` → XML

编译原语在 `intent_core.prompting`（`PromptSection` → `PromptCompiler` → `XmlPromptRenderer`）。
Claw 层通过 `ContextBuilder` 组装 system/user sections，通过 `PatternExecutor` 注入 APG workspace sections。

数据表现规则：

- 给 LLM：XML（`<tag>content</tag>`，section 内容不含 markdown heading）
- 给用户：Markdown
- 内部：Pydantic model（`PromptCompileContext`、`ClawContext`、`BuiltSection`）

Claw 特有的编译上下文通过 `PromptCompileContext.claw`（`ClawContext` typed model）传递，
不使用 untyped `extra` dict。

详细架构见 [prompt-construction.md](./prompt-construction.md)。

## Outbound 事件模型

当前 outbound 语义：

- `FINAL`：turn 的最终文本结果
- `TEXT_DELTA`：流式文本片段
- `NODE_RESULT`：pattern 节点输出摘要
- `HUMAN_INPUT_REQUEST`：请求人工回复

交互式 `aide chat`、Gateway channel 和 connector 共享同一套 outbound 语义。

## 持久化层

### Global DB

全局库是 `~/.aide/intent.db`，主要存：

- workspaces
- global resources
- cron jobs
- connector jobs / cursors

### Per-workspace DB

workspace 级数据库是 `data_root/.aide/workspace.db`，主要存：

- `sessions`
- `agent_events`

### JSONL sessions

- JSONL 文件位于 `data_root/.aide/sessions/`
- 首行是 metadata
- 后续每行是 `role/content` 消息

示例：

```jsonl
{"_type": "metadata", "id": "cli:direct", "created_at": "..."}
{"role": "user", "content": "hello"}
{"role": "assistant", "content": "hi"}
```

## Recorder

`WorkspaceRecorder` 订阅 runtime/agent 事件并写入 `workspace.db`。

关键点：

- 事件归属通过 `current_session_id` ContextVar 传播
- `AgentLoop` 在 request context 中注册 session
- recorder 支持从 DB 恢复历史，用于 `resume_session()`

## Connectors

connector 的每条 event 都会被翻译成一条统一执行请求：

- `channel = connector.config.name`
- `session_id = event.key or index`
- `metadata = event.metadata`

如果 `BEFORE_CONNECTOR_JOB` hook 改写了 `workspace`：

- 执行目标 workspace 会切换
- dedup / cursor / job results / markdown export 也会切换到新的 runtime

## Hooks

hook payload 使用统一的 envelope：

- `hook_event_name`
- `session_id`
- `workspace`
- `cwd`

不同事件再附加自己的专有字段。

详细契约见 [hooks.md](./hooks.md)。

## 当前主链路

```text
CLI / API / Channel / Connector
    -> ExecutionGateway.deliver()
    -> WorkspaceManager.ensure_started()
    -> SessionScheduler.submit()
    -> AgentLoop.handle()
    -> executor / pattern
    -> JSONL + workspace.db + outbound events
```

