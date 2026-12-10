# Unified Execution Gateway

本文档描述当前统一执行管线，而不是迁移计划。

## 目标

无论请求来自哪里，都走同一条执行路径：

- CLI
- HTTP trigger
- channel inbound message
- connector event
- event trigger
- spawn task

## 统一入口

### 跨 workspace

跨 workspace 入口只有一个：

```text
ExecutionGateway.deliver(request)
```

它负责：

- 基于 binding 或 routing 解析 workspace
- 调用 `WorkspaceManager.ensure_started()`
- 把请求交给目标 workspace 的 `SessionScheduler.submit()`

### workspace 内

workspace 内入口也只有一个：

```text
SessionScheduler.submit(request)
```

它负责：

- per-session lock
- HITL reply 快速消费
- 调用 `AgentLoop.handle()`

### 单次执行

单次执行入口：

```text
AgentLoop.handle(request)
```

它负责：

- session / history 恢复
- request context
- hooks
- executor / pattern 调用
- session 持久化
- outbound 发布

## 各来源如何接入

### CLI

交互式 `aide chat` 和 one-shot 模式都直接构造 `ExecutionRequest`。

当前 CLI 语义：

- `session_id` 使用 thread key，例如 `direct`
- `resume_from_session` 使用完整 conversation id，例如 `cli:direct`
- 交互式 CLI 订阅 outbound 事件并渲染 `TEXT_DELTA`、`NODE_RESULT`、`FINAL`

### Channels

channel 通过 `BaseChannel._handle_message()` 构造请求：

- `publish_outbound=True`
- `metadata.sender_id`
- `metadata.media`
- 其他平台字段进入 `metadata`

### Connectors

connector 每条 event 都被包装成统一请求：

- `source = connector.config.name`
- `channel = connector.config.name`
- `session_id = event.key or index`
- `metadata = event.metadata`

如果 connector hook 改写了 workspace：

- 执行会切换到新的 workspace runtime
- dedup / cursor / job result / markdown export 也一起切换

### Event triggers

workspace 级 `event_triggers` 在启动时注册为 EventBus handler。

命中后仍然会进入：

```text
ExecutionGateway.deliver()
```

不会直接调用 `AgentLoop`。

## Request-scoped context

`AgentLoop.handle()` 执行时会设置这些 request context：

- `current_session_id`
- `channel`
- `session_id`
- request metadata
- current hitl bridge

这些上下文被以下组件使用：

- recorder
- streaming bridge
- tools
- shell tool env 注入
- HITL

## Event bus 绑定

当前 `AgentLoop` 通过 `bind_event_bus()` 管理 event bus 绑定。

这个方法会统一重绑：

- `self.event_bus`
- streaming bridge
- executor.event_bus
- tool manager 的 event bus
- HITL bridge 的 event bus

因此 recorder 接管 event bus 时不会再留下半绑定状态。

## Outbound 一致性

当前 outbound 语义在所有入口上一致：

- `TEXT_DELTA`
- `NODE_RESULT`
- `FINAL`
- `HUMAN_INPUT_REQUEST`

不再存在“CLI 直接 print 最终结果、gateway/channel 才有流式事件”的双轨语义。

## Resume 语义

统一支持两种恢复来源：

- `resume_from_session`
- `resume_from_jsonl`

`resume_session()` 只是 `AgentLoop.handle()` 的便利封装，不是另一条执行链。

## 当前管线图

```text
input source
    -> ExecutionRequest
    -> ExecutionGateway.deliver()
    -> WorkspaceManager.ensure_started()
    -> SessionScheduler.submit()
    -> AgentLoop.handle()
    -> executor / pattern
    -> JSONL + workspace.db + outbound events
```

## 设计结果

- session 串行化只有一处
- outbound 发布只有一套语义
- recorder 绑定只有一处
- CLI / channel / gateway / connector 行为只剩输入适配差异
