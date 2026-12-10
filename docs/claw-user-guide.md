# Claw 用户手册

Claw 是 CTEM 平台的 AI 代理管理系统，提供任务调度、会话管理、技能配置、记忆持久化和人工审批（HITL）等功能。

---

## 目录

1. [核心概念](#核心概念)
2. [快速开始](#快速开始)
3. [任务管理](#任务管理)
4. [PRR 工作流](#prr-工作流)
5. [会话管理](#会话管理)
6. [技能管理](#技能管理)
7. [记忆系统](#记忆系统)
8. [定时调度](#定时调度)
9. [API 参考](#api-参考)

---

## 核心概念

### Workspace（工作空间）

每个 CTEM 项目对应一个 Workspace，包含独立的：
- 任务配置和执行历史
- 技能文档库
- 记忆存储
- Agent 配置（AGENTS.md, SOUL.md 等）
- 定时调度

Workspace 由 `project-{uuid}` 标识，随项目自动创建。

### Task（任务）

可重用的执行模板，定义了 Agent 要做什么、怎么调度、如何管理会话。

| 属性 | 说明 |
|------|------|
| `name` | 任务名称（唯一标识） |
| `mainline` | Task 主提示词 |
| `session_mode` | 会话模式：`new` / `persistent` / `rolling` |
| `cron_expr` | 定时表达式（五字段 cron，留空为手动） |
| `enabled` | 是否启用定时调度 |

### Session（会话）

一次任务执行产生一个 Session，包含完整的对话历史、工具调用和报告。

**会话模式**：
- **new**：每次执行创建全新会话（适合一次性任务）
- **persistent**：所有执行共用同一个会话（适合持续对话）
- **rolling**：按日期滚动，同一天的执行共用会话（适合日报/监控）

### Skill（技能）

Markdown 格式的专业知识文档，Agent 在执行时参考。

- **Always-on**：每次执行都自动注入
- **On-demand**：Agent 按需选择使用

### Memory（记忆）

跨会话的持久化知识库，以 `- **key**: content` 格式存储在 workspace 的 `memory.md` 中。Agent 在执行时自动加载。

---

## 快速开始

### 前置条件

- CTEM 平台已部署（前端 + teamserver + aide gateway）
- 至少一个项目已创建
- LLM API 密钥已配置（Executor）

### 通过 UI 创建并执行任务

1. 登录 CTEM 平台
2. 左侧导航选择 **Claw → 任务**
3. 点击右上角 **新建任务**
4. 填写任务信息：
   - 名称：`my-first-task`
   - 描述：`测试任务`
   - 提示词模板：`请简单回复确认你在线`
   - 触发方式：手动
   - 会话模式：每次新建
5. 点击 **创建**
6. 在任务卡片上点击 **立即执行**
7. 等待执行完成，点击 **详情** 查看结果

### 通过 API 执行

```bash
# 设置变量
WS="your-workspace-id"
BASE="http://localhost:8200"

# 创建任务
curl -X POST "$BASE/workspaces/$WS/tasks" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "hello-task",
    "description": "测试任务",
    "session_mode": "new",
    "mainline": "你好，请确认在线"
  }'

# 执行任务（返回 session_id）
curl -X POST "$BASE/workspaces/$WS/tasks/{task_id}/run"

# 查看执行结果
curl "$BASE/workspaces/$WS/sessions/{session_id}/history"
```

---

## 任务管理

### 创建任务

**UI 操作**：Claw → 任务 → 新建任务

**API**：
```bash
POST /workspaces/{ws}/tasks
{
  "name": "asset-discovery",
  "description": "资产发现任务",
  "mainline": "执行攻击面资产发现...",
  "session_mode": "rolling",       # new | persistent | rolling
  "cron_expr": "0 9 * * *",        # 每天 9 点（留空为手动）
  "enabled": true,                  # 是否启用定时
  "publish_outbound": true          # 是否推送到前端
}
```

### 执行任务

**手动执行**：
```bash
POST /workspaces/{ws}/tasks/{task_id}/run
# 返回：{ accepted: true, session_id: "task:asset-discovery:a1b2c3d4" }
```

**自由对话**（不绑定特定任务）：
```bash
POST /workspaces/{ws}/trigger
{
  "prompt": "帮我分析最近的漏洞扫描结果",
  "channel": "api",
  "session_id": "api:my-session"
}
```

### 更新任务

```bash
PUT /workspaces/{ws}/tasks/{task_id}
{ "description": "更新后的描述", "cron_expr": "0 */6 * * *" }
```

### 删除任务

```bash
DELETE /workspaces/{ws}/tasks/{task_id}
```

### 查看任务的执行历史

```bash
GET /workspaces/{ws}/tasks/{task_id}/sessions
# 返回关联的所有 session 列表
```

---

## PRR 工作流

PRR（Plan-Review-Report）是 Agent 与人工协作的标准流程。

### 流程概述

```
用户下发任务
    ↓
Agent 分析 → 调用 submit_plan() 提交执行计划
    ↓
系统暂停，等待人工审批
    ↓
人工审批（批准 / 拒绝 / 反馈修改意见）
    ↓
Agent 继续执行 → 调用 submit_review() 提交复核结果
    ↓
人工确认 → Agent 输出最终报告 submit_report()
```

### 触发 Plan 审批

Agent 在任务执行中主动调用 `submit_plan(title, content)` 工具：

```bash
# 通过 API 触发需要 plan 的任务
POST /workspaces/{ws}/trigger
{
  "prompt": "请分析攻击面现状，先提交执行计划等待审批",
  "channel": "api",
  "session_id": "prr-demo"
}
```

### 查看 Plan 内容

```bash
GET /workspaces/{ws}/sessions/api:prr-demo/history
# 返回中 report_type="plan", report_title="...", report_content="..."
```

### 审批操作

**批准并继续**：
```bash
POST /workspaces/{ws}/trigger
{
  "prompt": "approve",
  "resume_session": "api:prr-demo"
}
```

**拒绝或反馈修改意见**：
```bash
POST /workspaces/{ws}/trigger
{
  "prompt": "计划不完整，请补充步骤3的具体工具选型",
  "resume_session": "api:prr-demo"
}
```

### Report 类型

| report_type | 含义 | 触发工具 |
|-------------|------|----------|
| `plan` | 执行计划，等待审批 | `submit_plan()` |
| `review` | 复核结果，等待确认 | `submit_review()` |
| `report` | 最终报告 | `submit_report()` |
| 自定义 | 任意类型 | `submit_report(report_type="analysis")` |

### UI 操作

在 **Claw → 任务 → 任务详情** 页面：
- 待审批的 Plan/Review 会显示在消息流中
- 点击 **批准** / **拒绝** / **反馈** 按钮操作
- 支持输入详细修改意见后提交

---

## 会话管理

### 列出所有会话

```bash
GET /workspaces/{ws}/sessions
# 返回所有 session ID 列表
```

### 查看会话历史

```bash
GET /workspaces/{ws}/sessions/{session_id}/history
```

返回：
```json
{
  "id": "api:prr-demo",
  "messages": [
    {"role": "user", "content": "..."},
    {"role": "assistant", "content": "..."}
  ],
  "task_id": "bfb2c15bf267",
  "trigger": "manual",
  "report_type": "plan",
  "report_title": "E2E Plan Test",
  "report_content": "# 执行计划..."
}
```

### SSE 实时流

连接实时事件流，监听 Agent 执行过程：

```bash
curl -N "http://localhost:8200/workspaces/{ws}/sessions/{sid}/stream"
```

**事件类型**：

| 事件 | 数据 | 说明 |
|------|------|------|
| `text_delta` | `{content: "..."}` | Agent 文本输出（流式） |
| `tool_call` | `{id, name}` | 工具调用开始 |
| `tool_call_done` | `{id, name, code}` | 工具调用完成 |
| `tool_result` | `{tool_call_id, content}` | 工具返回结果 |
| `mtp_tool_call` | `{call_id, tool_name, args}` | MTP 工具执行 |
| `mtp_tool_call_done` | `{call_id, result, duration_ms}` | MTP 工具完成 |
| `task_event` | `{task_name, event_name, data}` | 自定义任务事件 |
| `done` | - | Turn 完成 |

### 恢复会话

在已有会话基础上继续对话：

```bash
POST /workspaces/{ws}/trigger
{
  "prompt": "继续上次的分析",
  "resume_session": "api:my-session"
}
```

---

## 技能管理

### 技能格式

技能是 Markdown 文件，可包含 YAML frontmatter：

```markdown
---
trigger: 当用户提到"攻击面"或"资产发现"时使用
---
# EASM 操作指南

## 被动发现
使用 `mapping passive` 命令进行被动资产收集...

## 主动扫描
使用 `mapping active` 命令进行主动端口扫描...
```

### 列出技能

```bash
GET /workspaces/{ws}/skills
```

### 创建/更新技能

```bash
PUT /workspaces/{ws}/skills/my-skill
{
  "content": "# My Skill\n\nSkill content...",
  "description": "技能描述",
  "always": false
}
```

### 删除技能

```bash
DELETE /workspaces/{ws}/skills/my-skill
```

### Always-on vs On-demand

- **Always-on** (`always: true`)：每次 Agent 执行都会加载，适合核心规则
- **On-demand** (`always: false`)：Agent 根据任务需要自行选择，适合专业技能

在 UI 中点击技能卡片上的开关图标可快速切换。

---

## 记忆系统

### 记忆类型

| 类型 | 文件 | 用途 |
|------|------|------|
| Memory | `memory.md` | 长期事实与共享运行时状态 |
| History | `history.md` | append-only 时间线 |

### 查看记忆

```bash
# 原始内容
GET /workspaces/{ws}/memory

# 结构化条目
GET /workspaces/{ws}/memory/entries
```

### 添加记忆

```bash
POST /workspaces/{ws}/memory/entries
{
  "key": "项目架构",
  "content": "antgroup4 使用 3 层 Neo4j 图数据库存储资产关系"
}
```

### 更新记忆

```bash
PUT /workspaces/{ws}/memory/entries/项目架构
{
  "key": "项目架构",
  "content": "antgroup4 使用分布式 Neo4j 集群，3 个数据库实例"
}
```

### 删除记忆

```bash
DELETE /workspaces/{ws}/memory/entries/项目架构
```

### UI 操作

在 **Claw → 记忆** 页面：
- **条目管理** tab：以卡片形式管理记忆条目
- **源码编辑** tab：直接编辑 `memory.md` 原始内容
- 点击 **新增** 添加条目
- 悬停卡片显示编辑/删除按钮

---

## 定时调度

### Cron 表达式

使用标准五字段 cron 格式：`分 时 日 月 周`

| 表达式 | 含义 |
|--------|------|
| `0 9 * * *` | 每天 9:00 |
| `0 9 * * 1` | 每周一 9:00 |
| `0 */6 * * *` | 每 6 小时 |
| `*/30 * * * *` | 每 30 分钟 |
| `0 9 * * 1-5` | 工作日 9:00 |

### 创建定时任务

在创建任务时设置 `cron_expr` 字段：

```bash
POST /workspaces/{ws}/tasks
{
  "name": "daily-scan",
  "cron_expr": "0 9 * * *",
  "enabled": true,
  "session_mode": "rolling",
  "mainline": "执行每日攻击面扫描"
}
```

### 启用/禁用调度

```bash
# 启用
PUT /workspaces/{ws}/tasks/{task_id}/enable

# 禁用
PUT /workspaces/{ws}/tasks/{task_id}/disable
```

### 查看调度状态

```bash
GET /workspaces/{ws}/cron
# 返回：{ jobs: [{ id, name, next_run, trigger_type }] }
```

### UI 操作

在 **Claw → 任务** 页面：
- 定时任务显示 cron 表达式和 **启用/暂停** 按钮
- 在 **Claw → 概览** 页面查看 Cron Slots 计数
- 暂停的任务显示"已暂停"标签

---

## API 参考

### 基础信息

| 项目 | 值 |
|------|-----|
| Gateway 地址 | `http://localhost:8200` |
| CTEM 代理路径 | `/claw/*` → 去掉前缀转发到 Gateway |
| 认证 | 无（内部服务间通信） |

### 端点总览

#### Workspace

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/workspaces` | 列出所有工作空间 |
| GET | `/workspaces/{ws}` | 获取工作空间详情 |
| GET | `/workspaces/{ws}/status` | 运行状态 |
| POST | `/workspaces/{ws}/start` | 启动 Agent Loop |
| POST | `/workspaces/{ws}/stop` | 停止 Agent Loop |
| POST | `/workspaces/{ws}/trigger` | 执行 prompt / 恢复会话 |
| GET | `/workspaces/{ws}/files` | 列出配置文件 |
| GET | `/workspaces/{ws}/files/{name}` | 读取配置文件 |

#### Task

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/workspaces/{ws}/tasks` | 列出所有任务 |
| POST | `/workspaces/{ws}/tasks` | 创建任务 |
| GET | `/workspaces/{ws}/tasks/{id}` | 任务详情 |
| PUT | `/workspaces/{ws}/tasks/{id}` | 更新任务 |
| DELETE | `/workspaces/{ws}/tasks/{id}` | 删除任务 |
| POST | `/workspaces/{ws}/tasks/{id}/run` | 执行任务 |
| PUT | `/workspaces/{ws}/tasks/{id}/enable` | 启用调度 |
| PUT | `/workspaces/{ws}/tasks/{id}/disable` | 禁用调度 |
| GET | `/workspaces/{ws}/tasks/{id}/sessions` | 任务的会话列表 |

#### Session

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/workspaces/{ws}/sessions` | 列出所有会话 |
| GET | `/workspaces/{ws}/sessions/{sid}/history` | 会话消息历史 |
| GET | `/workspaces/{ws}/sessions/{sid}/stream` | SSE 实时流 |

#### Skill

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/workspaces/{ws}/skills` | 列出技能 |
| PUT | `/workspaces/{ws}/skills/{name}` | 创建/更新技能 |
| DELETE | `/workspaces/{ws}/skills/{name}` | 删除技能 |

#### Memory

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/workspaces/{ws}/memory` | 读取原始内容 |
| PUT | `/workspaces/{ws}/memory` | 写入原始内容 |
| GET | `/workspaces/{ws}/memory/entries` | 列出条目 |
| POST | `/workspaces/{ws}/memory/entries` | 添加条目 |
| PUT | `/workspaces/{ws}/memory/entries/{key}` | 更新条目 |
| DELETE | `/workspaces/{ws}/memory/entries/{key}` | 删除条目 |

#### Cron

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/workspaces/{ws}/cron` | 列出调度任务 |
| DELETE | `/workspaces/{ws}/cron/{job_id}` | 删除调度任务 |

#### Channel

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/channels` | 列出所有频道 |
| PUT | `/channels/{name}` | 创建/更新频道 |
| DELETE | `/channels/{name}` | 删除频道 |
| POST | `/channels/{name}/restart` | 重启频道 |

#### Health

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health` | 健康检查 |

---

## 常见问题

### Q: 如何查看 Agent 正在执行什么？

连接 SSE 实时流：
```bash
curl -N "http://localhost:8200/workspaces/{ws}/sessions/{sid}/stream"
```
或在 UI 中打开任务详情页面，自动订阅 SSE。

### Q: 任务执行超时怎么办？

Agent 执行由 LLM 响应速度决定，通常 30-120 秒完成。如果长时间无响应：
1. 检查 Executor 配置（LLM API key 是否有效）
2. 查看 Gateway 日志
3. 尝试重启 Workspace（概览页 → 停止 → 启动）

### Q: 如何让 Agent 始终遵循某些规则？

使用 Always-on 技能。在 **Claw → 技能** 中创建技能并开启 Always-on 开关，或通过 API：
```bash
PUT /workspaces/{ws}/skills/my-rules
{
  "content": "# 规则\n- 所有输出必须使用中文\n- 敏感数据需要脱敏",
  "always": true
}
```

### Q: 如何在多个项目间共享技能？

使用全局技能：
```bash
PUT /resources/skills/shared-skill
{
  "content": "# 共享技能...",
  "description": "所有项目可用",
  "always": false
}
```

### Q: Session ID 的命名规则是什么？

| 模式 | 格式 | 示例 |
|------|------|------|
| new | `task:{name}:{uuid8}` | `task:scan:a1b2c3d4` |
| persistent | `task:{name}` | `task:monitor` |
| rolling | `task:{name}:{YYYY-MM-DD}` | `task:daily:2026-03-22` |
| API trigger | `api:{session_id}` | `api:my-session` |

---

*最后更新：2026-03-23*
