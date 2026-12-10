# Scheduling Architecture

本文档描述当前的调度与串行化实现。

## 总览

当前主链路只有一套：

```text
ExecutionGateway.deliver()
    -> WorkspaceManager.ensure_started()
    -> SessionScheduler.submit()
    -> AgentLoop.handle()
```

公开执行入口是 `ExecutionGateway.deliver()`、`SessionScheduler.submit()` 和 `AgentLoop.handle()`。

## 组件职责

### ExecutionGateway

- 解析 workspace
- 把请求投递给目标 workspace 的 `SessionScheduler`

### WorkspaceManager

- 确保 workspace 已启动
- 创建 `WorkspaceInstance`
- 管理 recorder、bindings、connector cron 和 event triggers

### SessionScheduler

这是 workspace 内唯一调度器，负责：

- per-session 串行化
- EventBus input pump
- background submit
- spawn 子任务
- HITL reply 快速消费

### AgentLoop

- 处理单次请求
- 维护 request context
- 调用 executor / pattern
- 写回 session 和 outbound

## Per-session 串行化

锁键是：

```text
{channel}:{session_id}
```

因此：

- 同一 channel、同一 session 的请求严格串行
- 不同 session 可以并发
- connector event、CLI、channel、API 只要落到同一 key，就共享同一条串行路径

## submit() 语义

`SessionScheduler.submit()` 支持两种模式：

### wait=True

- 当前调用直接等待结果
- 返回最终字符串

### wait=False

- 创建后台任务
- 立即返回 `None`
- 任务错误通过日志暴露

## HITL 优先级

`SessionScheduler._submit_inner()` 的第一步不是拿锁，而是：

```text
hitl.try_resolve(channel, session_id, content)
```

如果命中 pending 审批回复：

- 不进入 `AgentLoop.handle()`
- 不获取 session lock
- 直接把回复投递给对应的 `Future`

这是当前避免 HITL 死锁的关键。

## EventBus input pump

`start_loop()` 会启动 `_input_pump()`：

1. 从 `event_bus.create_input_channel()` 读取 `ClawInboundEvent`
2. 转成 `ExecutionRequest`
3. 强制 `publish_outbound=True`
4. 通过 `submit(wait=False)` 走同一调度路径

这意味着 channel/gateway 的事件输入不会绕开 session lock。

## Spawn 任务

`spawn()` 用于后台独立任务：

- 创建子 `AgentLoop`
- 构造 `channel="subagent"`、新的 child `session_id`
- 返回 child `session_id`（`str`），通过 `snapshot()` / `wait_for_snapshot()` 查询状态

每个 subagent 本身就是一个独立 child session：

- 子会话用自己的 `session_id` 追踪
- `parent_session_id` 表达 delegation lineage
- 后续 `send_message(session_id, ...)` 会在同一 child session 上继续执行
- 底层每次实际执行仍会生成独立的 `execution_id` 用于 telemetry

## Outbound 行为

如果请求启用了 `publish_outbound`：

- `TEXT_DELTA` 由 streaming bridge 从 `TextPartEvent` 转发
- `NODE_RESULT` 由 pattern 执行期间的 `NodeOutputEvent` 转发
- `FINAL` 在 `handle()` 完成后发布

当前交互式 `aide chat`、channel 和 connector 都共享这套语义。

## 为什么当前模型更简单

### 没有双入口

所有执行都经过 `SessionScheduler.submit()`，不会再出现：

- 一条路径有 session lock，另一条没有
- 一条路径会发 outbound，另一条只返回最终文本
- 一条路径可恢复 recorder 上下文，另一条丢失 session 归属

### 锁边界清晰

- workspace 解析在 gateway 层
- 串行化在 scheduler 层
- 单次执行在 agent 层

每层只做一件事。

## 关键实现点

- `SessionScheduler._get_session_lock()`
- `SessionScheduler._submit_inner()`
- `SessionScheduler._input_pump()`
- `SessionScheduler.spawn()`
- `AgentLoop.bind_event_bus()`

这些点共同保证当前调度模型的一致性。
