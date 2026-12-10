# Handoff：通用交接机制

> Handoff 是 IOA 协议之上的 L2 应用层消息模式，实现任意 Node 之间的工作交接。
> 不引入新的协议概念，不修改 space/send/read 工具面，通过 envelope `content_type: "handoff"` 约定实现。

---

## 1. 定位

### 1.1 与 Checkpoint、Subagent 的关系

| 维度 | Checkpoint | Subagent | **Handoff** |
|------|-----------|----------|-------------|
| 边界 | Session 内部 | 同 Task 内 | **跨一切边界** |
| 参与方 | Action → Eval | Parent → Child | **Any Node → Any Node** |
| 方向 | 单向提交 + 同步审阅 | 单向委派 | **语义交接，fire-and-forget** |
| 协议层 | L2（应用模式） | L2（应用模式） | **L2（应用模式）** |
| 上下文 | Session 内共享 | Parent 注入 | **message + context_ref** |

### 1.2 协议层级

```
L0（域层）:   Space                          ← 通信域/隔离容器
L1（原语层）: Node    Message    Ref          ← 身份/内容/引用路由
L2（应用层）: Checkpoint, Subagent, Handoff   ← envelope content_type 约定
```

---

## 2. Content Schema

Handoff 是**纯语义**的。字段明确建模，协议类型放在 Message envelope。
没有生命周期（accept/complete），没有 handoff_id。
发送即遗忘——发送方交接后不再关心。

### 2.1 Pydantic 模型（协议源头）

```python
class Handoff(BaseModel):
    model_config = ConfigDict(extra="allow")

    title: str = ""
    message: str = ""
```

`message` 是自然语言交接正文。
上下文关系通过 Message envelope 中的 `refs.messages` 表达。

### 2.2 类型源头

IOA 的 skill/schema 是协议源头。Aide 的 Pydantic 模型和前端 TypeScript 类型
是该规范的 Python/TS 实现。IOA 承载 `content_type`、message content 和 refs。

---

## 3. 路由模式

完全依赖现有的 `refs.nodes`：

| 模式 | refs.nodes | 说明 |
|------|-----------|------|
| 指定交接 | `[target_node_id, receiver_node_id]` | 传输层可达并由接收端解析目标任务 |
| 广播交接 | `[receiver_node_id]` | 接收端可见，任务路由走默认策略 |
| 多目标交接 | 每个 target 一条消息 | 每条消息独立携带自己的 title/message |

---

## 4. 发送端：handoff() 工具

AI 通过 MTP 工具 `handoff()` 发送交接消息：

```python
@tool()
async def handoff(message, title="", *, target_node_id=None, space_id=None) -> str:
    """Hand off work to another agent. Fire and forget."""
```

- 组装 `Handoff` model 内容
- 通过 IOA `send(..., content_type="handoff")` 发送，`refs.nodes` 设定路由

---

## 5. 接收端：HandoffChannel

接收端由系统代码硬编码实现，**不通过 AI 工具主动查询**。

### 5.1 架构

`HandoffChannel` 是标准的 `BaseChannel` 子类，与 Telegram/DingTalk 完全同构：

```
IOA inbox (GET /nodes/{id}/inbox?after=...)
    ↓  polling (可配置间隔，默认 5s)
HandoffChannel._poll_inbox()
    ↓  格式化为可读文本
BaseChannel._handle_message(sender_id, session_id, content)
    ↓  创建 ExecutionRequest
ExecutionGateway.submit_input()
    ↓
SessionScheduler → AgentLoop → AI 看到用户消息
```

### 5.2 关键设计

- **Node 身份**：每个 workspace 注册 `aide.handoff.{workspace}` 节点。发送方通过 `refs.nodes` 放入接收节点和可选目标任务节点。
- **Session 路由**：`session_id = handoff:{sender_node}`。同一发送方的消息保持会话连续性。
- **内容格式化**：IOA 消息被格式化为结构化但可读的文本，AI 直接理解并行动。
- **仅接收**：`send()` 是 no-op。AI 回复走 workspace 的正常 outbound 通道。

### 5.3 Workspace 配置

在 workspace channels 中添加：

```json
{"type": "handoff", "poll_interval": 5.0}
```

可选配置：
- `claw.ioa.base_url`：IOA 服务器地址，统一由 `aide.yaml` 提供
- `node_name`：自定义节点名（默认 `aide.handoff.{workspace}`）
- `poll_interval`：轮询间隔秒数（默认 5.0）

---

## 6. IOA Server 增强

以下是两个通用的 IOA Server 能力增强，不与 Handoff 耦合。

### 6.1 跨 Space Inbox 查询

```
GET /nodes/{id}/inbox?after=&limit=
```

查询所有 Space 中 `refs.nodes` 包含该 Node ID 的消息。返回 `MessageRecord`（含 `space_id`）。

### 6.2 Per-Node SSE 通知流

```
GET /nodes/{id}/sse
```

当新消息的 `refs.nodes` 包含该 Node 时，SSE 流推送通知。

---

## 7. 上下文传递

### 7.1 第一层：message（自然语言正文）

自包含的自然语言交接正文，足够接收方冷启动。

### 7.2 第二层：context_ref（深度回溯入口）

接收方可通过同一 workspace space 中的 message 引用回溯完整工作上下文。

---

## 8. 与 Checkpoint 的关系

| 维度 | Checkpoint | Handoff |
|------|-----------|---------|
| 边界 | Session 内 | 跨一切边界 |
| 角色 | Action → Eval，固定 | 任意 Node → 任意 Node |
| 同步性 | 同步（pause → resume） | 异步（fire-and-forget） |
| 上下文 | Session 内隐式共享 | message + context_ref 显式传递 |
| 生命周期 | submit → feedback | 无（纯语义） |

Handoff 不替代 Checkpoint。Checkpoint 在 session 内的同步审阅场景中仍然是最自然的选择。
