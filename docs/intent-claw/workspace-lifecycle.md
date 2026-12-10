# Workspace 生命周期

本文档描述当前 workspace 从创建到停止的完整生命周期。

## 1. 创建

workspace 创建由 `WorkspaceManager.create_workspace()` 完成。

当前约束：

- 必须提供 `project_root`
- CLI 应使用 `aide workspace attach` 或 `aide workspace new`
- 同名 workspace 如果 `project_root` 相同，会按幂等处理

创建时会做这些事：

1. 写入 workspace catalog record
2. 解析 config root 和 data root
3. 建立 workspace identity
4. 同步 skills / patterns / connectors / tools

## 2. 配置根与数据根

当前实现区分两个根目录：

### config root

- 存放 workspace 配置资源
- attach 模式通常是项目内的 `.workspace/`
- loader 从这里发现 skills / patterns / connectors / hooks / tools

### data root

- 存放 runtime 数据
- 包括 `.aide/workspace.db`、`.aide/sessions/`、memory、markdown reports
- recorder、session manager、connector store 都依赖它

## 3. 启动

`start_workspace(name)` 会创建 `WorkspaceInstance`。

启动过程：

1. 解析 config root / data root
2. 初始化 workspace DB
3. 创建 `AgentLoop`
4. 创建 `SessionScheduler`
5. 创建并启动 `WorkspaceRecorder`
6. 调用 `AgentLoop.bind_event_bus(recorder.recording_bus)`
7. 注册 gateway bindings
8. 注册 workspace connector cron
9. 注册 workspace event triggers

启动后，`get_status()` 会看到：

- `enabled=True`
- `loop_running=True`
- 对应的 cron job ids
- event subscriptions 状态

## 4. ensure_started

业务代码不应自己判断 workspace 是否已运行，统一通过：

```text
WorkspaceManager.ensure_started(name)
```

它会：

- 已启动时直接返回现有 `SessionScheduler`
- 未启动时自动启动后再返回

这也是 `ExecutionGateway.deliver()` 获取 executor 的唯一入口。

## 5. 运行期组件

每个已启动 workspace 持有：

- `AgentLoop`
- `SessionScheduler`
- `WorkspaceRecorder`
- event trigger handlers
- connector cron registrations

这些对象都绑定到同一个 workspace 边界。

## 6. 资源同步

`sync_workspace_resources(name)` 会把 catalog 中声明的资源同步到 config root。

管理范围：

- skills
- patterns
- connectors
- tools

同步后：

- 不再受 catalog 管理的托管文件会被移除
- connector manager 会 reload 当前 workspace connectors

## 7. 触发执行

workspace 启动后，所有请求都进入统一执行链：

```text
ExecutionGateway.deliver()
    -> ensure_started()
    -> SessionScheduler.submit()
    -> AgentLoop.handle()
```

这适用于：

- CLI chat
- gateway trigger
- channel inbound
- connector event
- event trigger
- spawn

## 8. 停止

`stop_workspace(name)` 会做这些事：

1. 解除 gateway bindings
2. 清理 workspace connector cron
3. 停止 `WorkspaceInstance`
4. 关闭 scheduler 主循环和后台任务
5. 停止 recorder
6. 标记 workspace `enabled=False`

停止后 catalog record 仍保留，但运行时实例被释放。

## 9. 删除

`delete_workspace(name)` 的语义是：

1. 如果正在运行，先 stop
2. 删除 workspace record

注意：

- 删除 catalog record 不等于删除项目目录
- attach/new 创建的外部项目根目录不会被自动移除

## 10. 恢复启动

平台启动时，`WorkspaceManager.start()` 会恢复所有 `enabled=True` 的 workspace。

恢复过程与手工 `start_workspace()` 相同：

- 创建实例
- 恢复 bindings
- 恢复 connector cron
- 恢复 event triggers

如果恢复失败：

- 记录错误日志
- 把该 workspace 标记为 `enabled=False`

## 11. 与 connector 的关系

connector runtime 按 workspace 解析：

- config root 决定 connector 发现范围
- data root 决定 dedup、cursor、job result 和 session markdown 的持久化位置

如果 connector hook 在 job 级别改写了 workspace：

- job 的可见性会切换到新的 workspace data root
- 后续持久化不会再写回原 runtime

## 12. 当前生命周期图

```text
create
    -> sync resources
    -> start
    -> ensure_started / execute
    -> stop
    -> delete
```

