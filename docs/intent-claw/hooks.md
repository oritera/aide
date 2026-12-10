# Hooks 生命周期钩子

intent_claw 的 hook 契约以 `intent_core.models.hooks` 为准。当前文档只描述现有事件和 payload 结构。

## 统一 payload 结构

每次 dispatch 给 handler 的 payload 都由两部分组成：

### 公共 envelope

- `hook_event_name`
- `session_id`
- `workspace`
- `cwd`

说明：

- `hook_event_name` 总是由 dispatcher 注入。
- 其他字段按调用点是否可用决定。
- 当前请求语义使用 `session_id`。

### 事件专有字段

各事件的专有字段在 `HOOK_EVENT_KEYS` 中定义。

## 事件分类

### 修改型事件

这些事件可以 `BLOCK`、`MODIFY` 或 `CONTINUE`：

- `before_message`
- `before_turn`
- `before_node`
- `before_memory_save`
- `before_pattern`
- `before_tool_use`
- `before_connector_job`
- `node_approval`

### 只读事件

这些事件只用于观察和记录：

- `after_message`
- `after_turn`
- `after_node`
- `after_pattern`
- `after_tool_use`
- `after_connector_job`
- `on_error`
- `session_end`

## 返回值

统一返回 `HookResult`：

```python
class HookResult(BaseModel):
    action: HookAction = HookAction.CONTINUE
    reason: str = ""
    data: dict[str, Any] = {}
    error: bool = False
```

语义：

- `CONTINUE`：继续执行
- `BLOCK`：阻断执行
- `MODIFY`：把 `data` 回写给调用方

## 常见 payload

### before_message

```json
{
  "hook_event_name": "before_message",
  "session_id": "cli:direct",
  "content": "hello",
  "channel": "cli"
}
```

### after_message

```json
{
  "hook_event_name": "after_message",
  "session_id": "cli:direct",
  "content": "hello",
  "response": "hi"
}
```

### before_pattern

```json
{
  "hook_event_name": "before_pattern",
  "name": "repo_report",
  "path": ".../patterns/repo_report.yaml",
  "user_input": "analyze this repo"
}
```

### before_connector_job

```json
{
  "hook_event_name": "before_connector_job",
  "connector": "github",
  "workspace": "demo",
  "job_id": "abc123",
  "events": [...]
}
```

补充说明：

- connector 事件的首条 `event.metadata` 会被平铺到 payload 顶层。
- 如果 `before_connector_job` 通过 `data.workspace` 改写 workspace，后续执行、去重、结果持久化和 markdown 导出都会切换到新的 workspace runtime。

### after_connector_job

```json
{
  "hook_event_name": "after_connector_job",
  "connector": "github",
  "workspace": "demo",
  "job_id": "abc123",
  "status": "completed",
  "error": ""
}
```

`workspace` 表示最终生效的 workspace，而不是 trigger 时的原始值。

## Python handler

Python handler 通过 dispatcher 注册，签名通常是：

```python
@hooks.on(HookEvent.BEFORE_MESSAGE)
def rewrite(event: str, payload: dict) -> HookResult | dict | None:
    ...
```

允许的返回：

- `HookResult`
- `dict`
- `None`

## Shell handler

Shell handler 从 stdin 读取 JSON payload，从 stdout 返回 JSON。

约定：

- stdin：完整 payload
- stdout：可选的 `HookResult` JSON
- 环境变量：可从 `HOOK_EVENT` 或 payload 中读取当前事件名

## 当前事件字段速查

| 事件 | 主要字段 |
|------|----------|
| `before_message` | `content`, `channel`, `session_id` |
| `after_message` | `content`, `response`, `session_id` |
| `before_turn` | `message`, `session_len` |
| `after_turn` | `message`, `response` |
| `before_node` | `node_id`, `node_name`, `node_type`, `prompt` |
| `after_node` | `node_id`, `node_name`, `output`, `error` |
| `node_approval` | `node_id`, `node_name`, `output`, `raw_response`, `message` |
| `before_pattern` | `name`, `path`, `user_input` |
| `after_pattern` | `name`, `result` |
| `before_tool_use` | `code` |
| `after_tool_use` | `code`, `stdout`, `error` |
| `before_connector_job` | `connector`, `workspace`, `job_id`, `events` |
| `after_connector_job` | `connector`, `workspace`, `job_id`, `status`, `error` |

## 与 HITL 的关系

- `node_approval` 是 HITL 的 hook 入口。
- channel 模式下，`HumanInputBridge.ask()` 会发出 `HUMAN_INPUT_REQUEST` outbound 事件。
- CLI 无 channel 时，`AgentLoop` 会回退到同步 `input()` 审批。

详细流程见 [hitl-bridge.md](./hitl-bridge.md)。
