# intent_claw 测试手册

本文档只记录当前测试结构和推荐回归命令，不再保留旧实现阶段的测试命名分析。

## 测试分层

### 核心单元测试

这些测试用于锁定统一执行链和 request context：

- `tests/test_session_resume.py`
- `tests/test_channel_agent_loop.py`
- `tests/test_workspace_tools.py`
- `tests/test_connector_hooks.py`
- `tests/test_cli_chat_command.py`

覆盖重点：

- `AgentLoop.handle()` / `resume_session()`
- streaming bridge
- outbound kinds
- request metadata context
- connector workspace reroute
- shell env 注入隔离
- CLI session 归一化

### 集成测试

这些测试验证跨组件协作：

- `tests/test_cron_connector_e2e.py`
- `tests/test_claw_integration.py`
- `tests/test_bootstrap_workspace.py`
- `tests/test_gateway_enhanced.py`
- `tests/test_scheduler.py`

覆盖重点：

- workspace bootstrap
- cron -> gateway -> agent
- connector -> gateway -> agent
- scheduler shutdown / spawn
- gateway 路由和 CRUD

### 渠道与外部适配测试

代表性文件：

- `tests/test_dingtalk_channel_e2e.py`
- `tests/test_workspace_isolation_e2e.py`
- `tests/test_workspace_git_binding.py`

覆盖重点：

- channel outbound 行为
- workspace 隔离
- git/project 绑定

### 真实 AI / 条件性测试

部分测试在没有可用模型时会自动 `skip`。

这类测试通常验证：

- 真正的 message history 恢复
- 真实 pattern / approval 行为
- 闭环 connector 场景

## 推荐回归命令

### 本次核心回归

```bash
pytest tests/test_session_resume.py -q
pytest tests/test_channel_agent_loop.py -q
pytest tests/test_connector_hooks.py -q
pytest tests/test_workspace_tools.py -q
pytest tests/test_cli_chat_command.py -q
```

### 统一执行链回归

```bash
pytest tests/test_cron_connector_e2e.py -q
pytest tests/test_claw_integration.py -q
pytest tests/test_bootstrap_workspace.py -q
```

### 更大范围回归

```bash
pytest tests/test_gateway_enhanced.py tests/test_scheduler.py -q
```

## 变更时应该优先看的断言

### 执行入口

- 所有路径都应走 `ExecutionGateway -> SessionScheduler.submit() -> AgentLoop.handle()`
- 不要再引入旁路执行方法

### Session 语义

- 锁键始终是 `{channel}:{session_id}`
- `resume_from_session` 使用完整 conversation id
- CLI thread key 归一化后应稳定

### Outbound 语义

- `TEXT_DELTA` 不能重复发布
- `NODE_RESULT` 必须保留 `node_id`
- `FINAL` 必须与请求 session 对齐

### Connector 语义

- `before_connector_job` 改写 workspace 后，执行和持久化都必须切换
- connector metadata 只能进入 request scope / subprocess env，不能污染全局进程环境

## 文档与测试的一致性要求

当以下契约变化时，应同步更新本目录文档和对应测试：

- `ExecutionRequest` 字段
- `TriggerRequest` 字段
- outbound kind 集合
- hook payload 字段
- CLI session 规则
- workspace lifecycle
