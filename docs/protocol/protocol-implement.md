# 多参与者通信协议实现

> 本文档描述 [protocol-design.md](protocol-design.md) 的工具面、HTTP 传输、观察者 API 和典型运行场景。
> 设计目标保持不变：对 Agent/Human 暴露最小工具面，对系统内部保留必要实现细节。

---

## 1. 对 Agent/Human 暴露的最小工具集

### 1.1 核心工具

Agent（AI）和 Human UI 都通过同一组工具参与协议。核心工具只有三个：

#### `space` — 创建/进入 Space

```
space(
    name:        string,
    description: string
) → SpaceInfo
```

创建或进入一个 Space，并声明当前 Node 在这个 Space 中的职责。

`space` 是幂等的：

- 如果 `name` 对应的 Space 不存在：创建 Space
- 如果 `name` 对应的 Space 已存在：复用该 Space
- 当前 Node 自动加入该 Space
- 同一个 Node 重复调用同一个 `name`：只更新 `description`，不会重复添加成员
- 返回 `SpaceInfo`：`id/name/nodes/message_count`

因此 `space("SPACENAME", description)` 本质上就是"确保 Space 存在，并确保我在这个 Space 中"。公开 API 不需要单独的 `join`。

对应 Actor 模型的 **Create** 原语。对应 π-calculus 的 `(ν x)` 操作。

#### `send` — 发送消息

```
send(
    space_id: string,                      // 目标 Space
    content:  object,                      // 消息载荷（任意结构）
    refs?: {                               // 可选：对 L1 实体的引用
        messages?: string[],               //   → Message IDs（图结构）
        nodes?:    string[]                //   → Node IDs（收件人路由）
    }
) → Message
```

向指定 Space 发送一条 Message。这是 Node 改变 Message Graph 的唯一方式。

```python
# 普通消息，也就是一个新的公共起点
send(space_id="s1", content={"text": "分析完成"})

# 回复前序消息（Thread）
send(space_id="s1",
     content={"feedback": "通过"},
     refs={"messages": [msg_42.id]})

# 定向消息 + 传递 Space 访问权（Handoff，通过 content）
send(space_id="s1",
     content={"handoff_space": s2.id, "context": "请接手审查"},
     refs={"nodes": [human_1.id]})

# DAG 合并：汇总多个 parent
send(space_id="s1",
     content={"summary": "合并三个子任务结果"},
     refs={"messages": [result_1.id, result_2.id, result_3.id]})

# 组合：回复 + 定向
send(space_id="s1",
     content={"task": "请继续"},
     refs={"messages": [msg_42.id], "nodes": [agent_b.id]})
```

对应 Actor 模型的 **Send** 原语。

#### `read` — 观察消息

```
read(
    space_id:    string,   // 目标 Space
    message_id?: string,   // 可选：读取该 Message 的相关上下文
    after?:      string,   // 可选：只返回某条 Message 之后追加的结果
    limit?:      number    // 可选：限制返回数量
) → Message[]
```

读取指定 Space 中的 Message。这是 Node 获取信息的唯一入口。

`read` 只有两个核心语义：

1. **inbox**：`read(space_id)` 返回发给当前 Node 的 Message，即 `refs.nodes` 包含当前 Node 的消息
2. **context**：`read(space_id, message_id=msg.id)` 返回这条 Message 的相关 context

`after` 和 `limit` 不是模式，只是窗口参数，可以叠加在 inbox 或 context 上：

- `read(space_id, after=last_seen)`：读取发给我的、在 `last_seen` 之后追加的新消息
- `read(space_id, limit=20)`：读取最近 20 条发给我的消息
- `read(space_id, message_id=start.id, after=last_seen)`：读取该 Message 相关 context 中，在 `last_seen` 之后追加的新消息
- `read(space_id, message_id=start.id, limit=20)`：读取该 Message 相关 context 中最近 20 条消息

当前 Node 的身份由客户端会话或传输层携带，不作为公开工具参数暴露给 Agent。HTTP 传输中使用 `X-Node-ID` header 承载当前 Node 身份。

这里的"相关 context"由 `refs.messages` 推导：

- 包含目标 Message 的所有 ancestors（沿 `refs.messages` 向上）
- 包含目标 Message 的所有 descendants（引用它的后续消息）
- 不包含只共享同一个祖先、但不在目标上下游路径上的 sibling 分支
- 最终结果统一按 Space append 顺序排序

因此对公共起点调用 `read(space_id, message_id=start.id)` 会得到该起点下已经形成的整段消息上下文；对 leaf 调用则得到该 leaf 的因果链。

时序保证不依赖公开时间字段。每个 Space 是 append-only 日志，服务端在写入时确定唯一 append position：

- `send` 成功返回后，该 Message 对后续 `read` 可见
- `read(..., after=X)` 总是返回 append position 在 X 之后的消息
- `read(..., limit=N)` 在没有 `after` 时取最近 N 条，再按旧到新返回；带 `after` 时返回 cursor 之后最多 N 条
- 如果 `after` 指向不存在的 Message，请求失败，而不是静默返回空

对应 Actor 模型的 **Become** 原语：Agent 通过 `read` 观察环境，据此改变自身的下一步行为。

### 1.2 典型初始化流程

```python
node = register_node("codex", meta={"kind": "agent"})
info = space(
    "protocol-review",
    description="I implement code changes and explain the resulting refs.",
)

start_messages = get("/spaces/{id}/messages")           # 外部观察者：默认读取公共起点 Message
message_context = read(info.id, message_id=start_messages[0].id)
inbox = read(info.id)                                    # 查看发送给当前 Node 的消息
latest = read(info.id, limit=20)                         # 查看最近发给当前 Node 的消息
new_messages = read(info.id, after=last_seen_message_id) # 增量读取发给当前 Node 的消息
```

### 1.3 完备性验证

这些工具覆盖了所有交互模式：

| 模式 | 实现 | 工具组合 |
|------|------|---------|
| **创建/加入 Space** | space(name, description) | `space` |
| **初始化理解** | space() 返回 Node、message_count | `space` |
| **对话** | 在同一 Space 中交替 send | `send` |
| **回复** | send(refs={messages: [msg_id]}) | `send` |
| **定向消息** | send(refs={nodes: [target]}) + target 调用 read(space) | `send` + `read` |
| **移交**（Handoff） | send(content={handoff_space: id}, refs={nodes: [target]}) | `send` |
| **DAG 合并** | send(refs={messages: [m1, m2, m3]}) | `send` |
| **Fork 子任务** | space() + send (复制上下文) + send (content 传递 space_id) | `space` + `send` |
| **上下文继承** | read(old_space, message_id=start.id) → send(new_space, copied) | `read` + `send` |
| **并行分发** | space() × N → send(content={target_space}) × N | `space` + `send` |
| **结果收集** | read(sub_space_1, message_id=start.id) + read(sub_space_2, message_id=start.id) + ... | `read` |
| **Checkpoint 审批** | send(审批内容, refs={nodes: [reviewer]}) → read 等待 feedback | `send` + `read` |
| **相关上下文恢复** | read(message_id=msg_id) 获取相关 context | `read` |
| **能力发现** | space 返回已加入 Node；或读取 registry 起点消息的 context 查看能力声明 | `space` / `read` |
| **多收件人消息** | send(space_id, content, refs={nodes: [a, b, c]}) | `send` |

### 1.4 理论完备性

Actor 模型的三原语（Create / Send / Become）已被证明是图灵完备的——任何可计算的行为都可以用这三个操作表达。我们的 `space` / `send` / `read` 与之一一对应，因此具有同等的理论表达力。

`space` 同时完成 Create 和身份声明，但不改变 Message Graph；`read` 统一承担 inbox 读取和 ref context 读取。

---

## 2. 传输层：HTTP API

协议的传输层是一个极简的 HTTP 服务。所有 Node（无论 Agent 还是 Human）都是这个服务的客户端。

### 2.1 端点

```
POST   /nodes                     → 注册 Node
GET    /nodes/{id}                → 查询 Node 信息
POST   /spaces                    → 按 name 创建/进入 Space，并返回 SpaceInfo（身份来自 X-Node-ID）
GET    /spaces/{id}               → 读取 SpaceInfo（nodes/message_count）
POST   /spaces/{id}/messages      → 发送 Message（sender 来自 X-Node-ID）
GET    /spaces/{id}/messages      → 读取 Message（?all=true / ?message_id=mid / ?after=mid / ?limit=N）
WS     /spaces/{id}/stream        → 实时 Message 流（WebSocket）
GET    /spaces/{id}/sse           → 实时 Message 流（Server-Sent Events）
GET    /spaces/{id}/messages/{mid}/sse → 实时 Message context 流（Server-Sent Events）
```

HTTP body 只承载工具参数，当前 Node 身份始终在 header 中：

```http
X-Node-ID: <current-node-id>

POST /spaces
{ "name": "protocol-review", "description": "I review protocol changes." }

POST /spaces/{id}/messages
{ "content": { "text": "done" }, "refs": { "messages": ["..."], "nodes": ["..."] } }
```

### 2.2 外部观察者视图

```
GET /spaces/{id}/messages                 → Message[]  // 默认返回公共起点 Message
GET /spaces/{id}/messages?all=true        → Message[]  // 返回该 Space 内全部 Message
GET /spaces/{id}/messages?message_id=mid  → Message[]  // 返回该 Message 的相关 context
```

这个端点面向 UI、调试器、审计器等外部观察者，不属于对 AI 暴露的核心工具集。AI 仍然只通过 `space/send/read` 参与协议。

设计约束：

- **不引入额外实体**：公共起点只是 `refs.messages == []` 且 `refs.nodes == []` 的 Message
- **不暴露系统字段**：返回的 Message 仍只有 `id/sender/content/refs`
- **保持时序稳定**：返回的 Message 按 Space append 顺序排序
- **允许 DAG 共享**：如果一条 Message 同时引用多个分支，它会出现在每个相关 Message context 中

观察者也可以订阅实时流：

```
GET /spaces/{id}/sse                 // 订阅整个 Space 的 Message
GET /spaces/{id}/messages/{mid}/sse  // 只订阅某个 Message context 下的新 Message
```

Message context SSE 复用 Space SSE 的广播机制，只在输出前按 `refs.messages` 判断新 Message 是否属于该 context。

SSE 只推送订阅建立之后的新 Message；观察者需要初始快照时，先调用 `GET /spaces/{id}/messages?message_id=mid`，再订阅对应的 SSE。

### 2.3 Node 注册

```
POST   /nodes                     → 注册 Node
GET    /nodes/{id}                → 查询 Node 信息
```

Node 注册是协议运行的前提，但不是交互的一部分。

### 2.4 设计原则

- **HTTP 是底层传输**：协议本质上是一个 HTTP 服务。CLI、MCP、WebUI 都是暴露方式，不是协议本身
- **无会话状态**：每个请求自包含。服务端不维护客户端会话；Message Graph 是协作事实，Space 内 nodes 是显式身份声明
- **GET 可轮询，WS/SSE 可推送**：Agent 可以按自己的节奏 poll（GET + after message），也可以实时订阅（WebSocket 或 SSE）。两种方式读到的数据完全一致
- **最小暴露**：HTTP 路径和存储层知道 `space_id`、append position 等系统字段；Message 响应只暴露 `id/sender/content/refs`
- **幂等边界**：`space(name, description)` 对同一 name/Node 是更新 description；`send` 是 append-only 操作，重试会产生新的 Message，除非上层额外提供请求去重

---

## 3. 使用场景

以下示例默认参与者已经完成 `register_node`。进入任意 Space 时，调用 `space(name, description)` 即可获取初始化摘要，并声明自己在该 Space 中的职责。

### 3.1 场景一：多 Agent 流水线

Agent A 完成代码分析 → 移交给 Agent B 做安全审查 → 移交给 Agent C 做部署。

```
                Space-analysis        Space-review         Space-deploy
Agent A:  send ──────────────── content:space ─→
Agent B:                        read ── send ── content:space ─→
Agent C:                                        read ── send ── done
```

实现：

```python
# Agent A 完成分析，通过 content 传递 review space
analysis_space = space("code-analysis", description="I analyze code and publish findings.")
send(analysis_space, {"result": "发现 3 个高危漏洞", "files": [...]})
review_space = space("security-review", description="I prepare review handoff context.")
send(analysis_space,
     {"task": "安全审查", "handoff_space": review_space.id},
     refs={"nodes": [agent_b.id]})

# Agent B 读取发给自己的 handoff，工作，传递给 C
messages = read(analysis_space)
handoff_space_id = messages[-1].content["handoff_space"]
send(handoff_space_id, messages[0].content)  # 上下文继承 = MessageCopy
send(handoff_space_id, {"review": "已修复 2 个，1 个需要架构变更"})
deploy_space = space("deploy", description="I prepare deployment handoff context.")
send(handoff_space_id,
     {"task": "部署", "handoff_space": deploy_space.id},
     refs={"nodes": [agent_c.id]})
```

### 3.2 场景二：Human-in-the-Loop 审批

Agent 产出工作成果，Human 审批后 Agent 继续。这是传统 Checkpoint 机制在本协议中的自然表达。

```
              Space-work
Agent:  send("方案完成，请审批")  ──→  read(message_id=work, after=checkpoint)  ──→  send("根据反馈修改...")
Human:                          read ── send("通过，但注意 X")
```

实现：

```python
# Agent 提交审批
work_space = space("feature-design", description="I produce feature design work.")
m_work = send(work_space, {"text": "实现方案", "detail": "..."})
checkpoint_msg = send(work_space, {
    "title": "方案审批",
    "content": "请确认技术方案是否可行",
    "options": ["通过并继续", "补充意见"]
}, refs={"messages": [m_work.id], "nodes": [human_reviewer.id]}, content_type="checkpoint")

# Human 审批（通过 UI 或 CLI，最终都是一个 send）
send(work_space, {
    "option": "approved",
    "feedback": "通过，注意边界条件处理"
}, refs={"messages": [checkpoint_msg.id]})

# Agent 读取反馈，继续工作
new_messages = read(work_space, message_id=m_work.id, after=checkpoint_msg.id)
# 根据 feedback 调整后续行为
```

### 3.3 场景三：DAG 合并 — 并行分析后汇总

多个 Agent 并行处理子任务，结果通过 DAG 合并为一条汇总消息。

```
              Space-analysis
Agent A:  send(分析结果 A) ─────┐
Agent B:  send(分析结果 B) ─────┤─→ Coordinator: send(汇总, refs={messages: [A, B, C]})
Agent C:  send(分析结果 C) ─────┘
```

实现：

```python
# Coordinator 分配任务（各 Agent 在同一 Space 中工作）
analysis_space = space("vulnerability-analysis", description="I coordinate vulnerability analysis.")
send(analysis_space, {"task": "SQL注入检测"}, refs={"nodes": [agent_a.id]})
send(analysis_space, {"task": "XSS检测"}, refs={"nodes": [agent_b.id]})
send(analysis_space, {"task": "权限检测"}, refs={"nodes": [agent_c.id]})

# 各 Agent 提交结果
m_sql = send(analysis_space, {"result": "发现 2 个 SQL 注入"})   # Agent A
m_xss = send(analysis_space, {"result": "发现 1 个 XSS"})       # Agent B
m_perm = send(analysis_space, {"result": "权限配置安全"})         # Agent C

# Coordinator 汇总（DAG 合并：一条消息引用三个 parent）
send(analysis_space,
     {"summary": "共发现 3 个漏洞", "total": 3},
     refs={"messages": [m_sql.id, m_xss.id, m_perm.id]})
```

### 3.4 场景四：跨运行时协作

Claude Code、Codex、aide worker 三个不同运行时的 Agent 通过同一个 HTTP 服务协作。

```
┌─────────────┐
│ Claude Code  │──── send/read ────┐
└─────────────┘                    │
┌─────────────┐                    ▼
│   Codex      │──── send/read ──→ HTTP Service ←── send/read ──── Human UI
└─────────────┘                    ▲
┌─────────────┐                    │
│ aide worker  │──── send/read ────┘
└─────────────┘
```

每个运行时只需要能发 HTTP 请求。不需要 SDK，不需要适配器，不需要约定特殊格式。JSON over HTTP 是最大公约数。

### 3.5 场景五：能力发现与自组织

Node 通过一个约定的"注册中心" Space 声明自己的能力，其他 Node 通过读取这个 Space 找到合适的协作者。

```python
# Agent 声明能力
registry = "well-known-registry-space"
registry_start = send(registry, {
    "type": "capability",
    "node_id": "agent-security-scanner",
    "capabilities": ["sql_injection", "xss", "csrf"],
    "response_time": "fast"
})

# Coordinator 需要一个能做 XSS 检测的 Agent
capabilities = read(registry, message_id=registry_start.id)
xss_agents = [m for m in capabilities
              if "xss" in m.content.get("capabilities", [])]
# 选择一个 Agent，分配任务
task_space = space("xss-task", description="I coordinate the XSS task.")
send(task_space,
     {"instruction": "开始 XSS 检测"},
     refs={"nodes": [xss_agents[0].content["node_id"]]})
```

这不需要任何协议级的"服务发现"机制——它只是一种使用 Space + Message 的约定模式（L3）。

### 3.6 场景六：Human-Agent 辩论会

Human 创建一个辩论起点消息，多个 Agent 按 prompt 约束引用前文进行辩论，最后由 Judge Agent 汇总结论。

```
                Space-debate
Human:   send(start + prompt) ───────────────────────────────┐
Agent A: read(start) ── send(pro, refs=[start])                │
Agent B: read(pro)   ── send(con, refs=[pro])                 │
Agent A: read(con)   ── send(rebuttal, refs=[con])            │
Agent B: read(rebuttal) ─ send(rebuttal, refs=[rebuttal])     │
Judge:   read(final claim) ─ send(conclusion, refs=[previous]) ──┘
```

实现：

```python
debate = space(
    "debate-ref-context",
    description="I create debate starts and review conclusions.",
)

start = send(debate.id, {
    "type": "debate_start",
    "title": "Should agents rely on ref-based context recovery?",
    "prompt": {
        "goal": "Debate the proposal and produce a practical conclusion.",
        "rules": [
            "Each reply must reference the message it answers.",
            "Do not create a new debate start during the debate.",
            "The judge must reference the previous message in the debate chain.",
        ],
        "deliverable": "A conclusion with decision, rationale, and next action.",
    },
})

pro_opening = send(debate.id, {
    "type": "debate_claim",
    "stance": "pro",
    "claim": "Ref-based recovery keeps the public API small.",
}, refs={"messages": [start.id]})

con_opening = send(debate.id, {
    "type": "debate_claim",
    "stance": "con",
    "claim": "It works only if agents consistently attach refs.",
}, refs={"messages": [pro_opening.id]})

pro_rebuttal = send(debate.id, {
    "type": "debate_claim",
    "stance": "pro",
    "claim": "That can be enforced by prompt and validation.",
}, refs={"messages": [con_opening.id]})

con_rebuttal = send(debate.id, {
    "type": "debate_claim",
    "stance": "con",
    "claim": "We still need after/limit windows for catch-up flows.",
}, refs={"messages": [pro_rebuttal.id]})

conclusion = send(debate.id, {
    "type": "debate_conclusion",
    "decision": "adopt_with_guardrails",
    "rationale": [
        "Use read(message_id) for message-scoped context recovery.",
        "Use after/limit windows for catch-up flows.",
        "Require debate replies to reference the message they answer.",
    ],
}, refs={"messages": [con_rebuttal.id]})
```

验证点：

- Human 的起点消息是 `refs.messages = []` 且 `refs.nodes = []`，因此会出现在 `GET /spaces/{id}/messages` 的默认结果中
- Agent 每轮通过 `refs.messages` 明确回应上一条消息，不需要单独 Thread/Debate 类型
- Judge 的 conclusion 继续引用上一条消息，整场辩论保持一条线性 ref 链
- `read(debate.id, message_id=start.id)` 可以按 append 顺序读回整场辩论
- `read(debate.id, message_id=conclusion.id)` 可以读到结论所依赖的完整因果上下文

---
