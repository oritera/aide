# intent_claw Gateway API

`intent_claw.gateway` 是基于 FastAPI 的 HTTP 入口，负责 workspace 管理、统一触发、channel CRUD、connector 管理和资源管理。

## 启动

```bash
aide gateway -p 8000
```

## 路由分组

### Platform

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/health` | 健康检查 |

### Workspaces

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/workspaces/catalog` | 聚合 catalog |
| `GET` | `/workspaces` | 列出 workspaces |
| `POST` | `/workspaces` | 创建 workspace |
| `GET` | `/workspaces/{name}` | 读取 workspace |
| `PUT` | `/workspaces/{name}` | 更新 workspace |
| `DELETE` | `/workspaces/{name}` | 删除 workspace |
| `POST` | `/workspaces/{name}/start` | 启动 workspace |
| `POST` | `/workspaces/{name}/stop` | 停止 workspace |
| `GET` | `/workspaces/{name}/status` | 获取运行状态 |
| `POST` | `/workspaces/{name}/trigger` | 触发统一执行 |
| `GET` | `/workspaces/{name}/sessions` | 列出 JSONL sessions |
| `GET` | `/workspaces/{name}/skills` | 列出 workspace skills |
| `PUT` | `/workspaces/{name}/skills/{skill}` | 写入 skill |
| `DELETE` | `/workspaces/{name}/skills/{skill}` | 删除 skill |
| `GET` | `/workspaces/{name}/patterns` | 列出 workspace patterns |
| `PUT` | `/workspaces/{name}/patterns/{pattern}` | 写入 pattern |
| `DELETE` | `/workspaces/{name}/patterns/{pattern}` | 删除 pattern |
| `GET` | `/workspaces/{name}/cron` | 列出 workspace cron jobs |
| `POST` | `/workspaces/{name}/cron` | 创建 workspace cron |
| `DELETE` | `/workspaces/{name}/cron/{job_id}` | 删除 workspace cron |

### Channels

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/channels` | 列出 channel 配置和运行状态 |
| `GET` | `/channels/{name}` | 读取 channel 配置 |
| `PUT` | `/channels/{name}` | 创建或更新 channel |
| `DELETE` | `/channels/{name}` | 删除 channel |
| `POST` | `/channels/{name}/restart` | 重启 channel |

### Webhooks

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/webhooks/{channel_name}` | 按 channel 转发 webhook |

### Global Resources

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/resources/skills` | 列出全局 skills |
| `GET` | `/resources/skills/{name}` | 读取全局 skill |
| `PUT` | `/resources/skills/{name}` | 写入全局 skill |
| `DELETE` | `/resources/skills/{name}` | 删除全局 skill |
| `GET` | `/resources/patterns` | 列出全局 patterns |
| `GET` | `/resources/patterns/{name}` | 读取全局 pattern |
| `PUT` | `/resources/patterns/{name}` | 写入全局 pattern |
| `DELETE` | `/resources/patterns/{name}` | 删除全局 pattern |
| `GET` | `/resources/connectors` | 列出全局 connectors |
| `GET` | `/resources/connectors/{name}` | 读取全局 connector |
| `PUT` | `/resources/connectors/{name}` | 写入全局 connector |
| `DELETE` | `/resources/connectors/{name}` | 删除全局 connector |
| `GET` | `/resources/tools` | 列出全局 tools |
| `GET` | `/resources/tools/{name}` | 读取 tool 定义 |
| `PUT` | `/resources/tools/{name}` | 写入 tool 定义 |
| `DELETE` | `/resources/tools/{name}` | 删除 tool 定义 |

### Registry

只有配置了 skill registry 时才可用：

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/registry/search` | 搜索 skills |
| `GET` | `/registry/skills/{slug}` | 获取 registry skill 详情 |
| `POST` | `/registry/install/{slug}` | 安装 skill 到 workspace |

### Connectors

connector 路由前缀是 `/workspaces/{workspace}/connectors`：

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `` | 列出 connectors |
| `POST` | `/reload` | 重新发现 connectors |
| `GET` | `/{name}` | 获取 connector 信息 |
| `POST` | `/{name}/trigger` | 触发 connector job |
| `GET` | `/jobs` | 列出 jobs |
| `GET` | `/jobs/{job_id}` | 获取 job |
| `GET` | `/jobs/{job_id}/results` | 获取 job results |
| `POST` | `/jobs/{job_id}/cancel` | 取消 job |
| `GET` | `/jobs/{job_id}/stream` | SSE 订阅 job 进度 |

## 关键请求体

### TriggerRequest

```json
{
  "prompt": "hello",
  "channel": "api",
  "session_id": "api:trigger",
  "publish_outbound": false,
  "task_id": "",
  "metadata": {},
  "resume_session": null
}
```

字段说明：

- `session_id`：规范化完整 session ID，例如 `api:thread-1`。
- `publish_outbound=true` 时会把结果同步发布为 outbound 事件。
- `task_id`：显式指定要执行的 task；未指定时由路由规则或显式 `__default__` task 决定。
- `resume_session`：恢复已有对话，必须传完整 session ID，例如 `api:thread-1` 或 `github:issue-42`。

### WorkspaceCreate

当前创建 workspace 时必须提供 `project_root`。

常用字段：

```json
{
  "name": "my-project",
  "project_root": "D:/repo/my-project",
  "description": "Project workspace",
  "skills": [],
  "patterns": [],
  "tools": [],
  "connectors": [],
  "bindings": [],
  "event_triggers": []
}
```

## 常用示例

### 创建并启动 workspace

```bash
curl -X POST http://localhost:8000/workspaces ^
  -H "Content-Type: application/json" ^
  -d "{\"name\":\"demo\",\"project_root\":\"D:/repo/demo\"}"

curl -X POST http://localhost:8000/workspaces/demo/start
```

### 触发一次普通对话

```bash
curl -X POST http://localhost:8000/workspaces/demo/trigger ^
  -H "Content-Type: application/json" ^
  -d "{\"prompt\":\"hello\",\"session_id\":\"api:demo\"}"
```

### 恢复已有会话

```bash
curl -X POST http://localhost:8000/workspaces/demo/trigger ^
  -H "Content-Type: application/json" ^
  -d "{\"prompt\":\"继续\",\"resume_session\":\"api:api-demo\"}"
```

### 显式执行 task

```bash
curl -X POST http://localhost:8000/workspaces/demo/trigger ^
  -H "Content-Type: application/json" ^
  -d "{\"prompt\":\"analyze this repo\",\"session_id\":\"api:repo-report\",\"task_id\":\"task-123\"}"
```

### 创建 workspace cron

```bash
curl -X POST http://localhost:8000/workspaces/demo/cron ^
  -H "Content-Type: application/json" ^
  -d "{\"cron_expr\":\"*/10 * * * *\",\"prompt\":\"status check\",\"name\":\"health\"}"
```

### 触发 connector 并订阅进度

```bash
curl -X POST http://localhost:8000/workspaces/demo/connectors/github/trigger

curl http://localhost:8000/workspaces/demo/connectors/jobs/<job_id>/stream
```

## 当前契约要点

- HTTP 触发最终仍走统一执行链：`ExecutionGateway -> SessionScheduler.submit() -> AgentLoop.handle()`
- webhook 路径是 `/webhooks/{channel_name}`
- 请求模型使用 `session_id`
- connector SSE 只用于 job progress；普通对话的流式输出依赖 outbound 事件，不通过 TriggerRequest 自带 `stream` 字段
