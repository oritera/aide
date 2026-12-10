# aide 设计文档

> 设计理念与决策原因。每个设计决策：问题 → 方案 → 为什么。
> 概念定义和代码细节见 [concepts.md](concepts.md)。

---

## 意图工程：从 Prompt 到 Intent

AI 工程经历了三代演变：

- **第一代：面向模型（Prompt Engineering）** — 优化输入文本，提高模型输出质量
- **第二代：面向 Agent（Context Engineering）** — 构建上下文，让 agent 具备与世界交互的能力
- **第三代：面向意图（Intent Engineering）** — 关注意图的理解、表达和执行

意图工程的特性是**与模型无关、与 Agent 无关**，它专注于三个核心问题：

1. **意图的理解** — 不是给 AI 全量文档，也不通过 RAG 基于词向量检索，而是像人类一样，通过少数索引让 AI 渐进发现解决问题所需的资料
2. **意图的表达** — 不再通过人类手动编写的 Prompt，而是通过可复用的文档树（Skill），将专家经验结构化为 AI 可执行的形式
3. **意图的执行** — 通过基础设施的 AI 友好化改造和 Agent Pattern 编排思维路径，保证 AI 坚决按照意图定义的流程执行

传统 Agent 的问题在于：自然语言 Prompt 对执行流程的约束力很弱。你可以告诉 agent"先做 A 再做 B"，但它可能跳过 A 直接做 C。这不是模型能力的问题，而是表达形式的问题——**自然语言天生缺乏对执行路径的强制约束**。

intent-claw 从这个问题出发，引入了三个关键创新：

- **Task** — 可复用的执行模板。将触发条件、思维模式、领域知识、会话策略绑定为声明式单元。所有执行都通过 Task 管道统一调度。
- **Agent Pattern** — 高维度的思维框架。不控制 AI 做什么，而是优化 AI 怎么思考。AI 在框架内自主决策，而非被逐步牵引。
- **MTP（Meta Tooling Protocol）** — 元工具协议。一个用来组合调用其他工具的工具。持久化 Python 执行环境，让 agent 通过代码而非对话来编排工具。

### 为什么需要意图工程

AI Coding 的成功依赖三个条件：训练语料极大、LLM 擅长语言、基础设施丰富。但在垂直领域这三个条件都不成立：

- **工具不友好** — 垂直领域工具为人类设计，不像 `git`、`npm` 那样有结构化的输入输出
- **隐性知识多** — 专家经验大量存在于人脑中，LLM 训练材料稀缺，极易产生幻觉
- **大数据不稳定** — 涉及大规模数据处理和关联分析，AI 在大数据任务上稳定性极差

传统解决方案——给 AI 全量文档、用 RAG 检索、让 AI 自己摸索——全部失效。意图工程提供了不同的思路：**不让 AI 成为领域专家，而是让领域专家的意图通过工程化手段可靠地被 AI 执行。** 这本质上是一种专家工程——需要垂类领域的人类专家主导过程，将专业问题转换为通用问题。

---

## Claw 是什么

2025 年底，一个围绕个人 AI 助手的开源生态悄然成型。它的名字来自一只龙虾——**Molty**。龙虾一生不断蜕壳（molt），每次蜕壳都意味着成长。这个隐喻成为了整个社区的精神内核：**agent 应该像龙虾一样，不断蜕壳、不断进化。**

社区的口号不是"消灭一切"，而是"EXFOLIATE!"——蜕旧壳，长新甲。

### intent-claw 的定位

intent-claw 不是另一个 Claw 的复刻。它在 Claw 哲学的基础上走了一条不同的路：

> **其他 Claw 是「消息驱动的对话 agent」—— 收消息、处理、回消息。
> intent-claw 是「Workspace 驱动的项目 agent」—— agent 存在于项目中，有身份、有记忆、有工作流、有团队。**

一句话概括区别：其他 Claw 的核心是 **agent loop**，intent-claw 的核心是 **workspace**。

---

## 三条设计主线

aide 的设计围绕三条主线展开，每条主线回答一个核心问题：

| 主线 | 核心问题 | 设计立场 |
|------|----------|----------|
| **Workspace** | AI 存在于哪里？ | AI First — Agent 不是工具，是项目成员 |
| **Pattern** | Agent 如何思考？ | 思维优先 — 不控制做什么，优化怎么想 |
| **人机交互** | 用户如何参与？ | 关键点介入 — 人在关键点拍板，不在过程中干扰 |

---

### 主线一：Workspace First — AI 作为项目成员

**问题**：传统 Agent 是「会话优先」的。用户发一条消息，agent 处理完就结束。没有项目上下文，没有记忆，没有身份，每次对话从零开始。

**方案**：以 Workspace 为第一公民。Workspace 不是配置项，而是 Agent 的存在基础——它绑定到真实世界的实体（Git 仓库、项目、运维环境）。Agent 有了身份（AGENTS.md）、有了记忆（`memory.md`/`history.md`）、有了资源边界（Skills/Patterns/Tools）。

#### 关键设计决策

**1. 边界即安全**

Workspace 的资源列表是白名单。Agent 只能使用 Workspace 声明过的 Skills、Patterns、Tools。这不是限制，而是安全——防止 Agent 访问不该接触的能力。

**2. 三层资源发现**

资源存在于三个层级：Workspace 本地 > 全局资源库 > Builtin 默认。高层覆盖低层。这样 Workspace 可以定制行为（覆盖 builtin），同时全局资源库提供共享复用。

为什么不是两层（builtin + workspace）？因为需要一个全局层来管理跨 Workspace 共享的资源，避免每个 Workspace 都复制一份。

**3. Task 作为执行的原子单元**

所有执行——无论来自 Channel 消息、Cron 定时、Connector 事件还是 API 调用——都通过 Task 管道。即使没有显式 task_id，也走 `__default__` task。

为什么不允许"裸执行"（直接调 AgentLoop）？因为 Task 管道统一了 session identity 解析、knowledge overlay、evaluate mode 配置。如果允许旁路，这些逻辑都要在旁路中重复实现。

**4. Session 三种模式**

- `new`：一次性执行，互不干扰
- `persistent`：长期项目，跨执行共享上下文
- `rolling`：按日滚动，适合定期任务

为什么不是只有 persistent？因为很多任务不需要历史上下文（扫描任务每次独立执行更好），强制共享反而引入噪音。为什么不是只有 new？因为某些场景（持续对话、长期项目）需要跨执行的记忆。

**5. 存储语义：文件是真相**

Session 存为 JSONL 文件，数据库是可重建的索引。Task 的定义存为 TASK.md 文件，可以用 Git 管理版本。

为什么不是 DB 优先？因为文件可以用 Git 追踪变更，可以复制到其他环境，可以人类可读地审查。数据库擅长查询但不擅长版本控制和可移植性。

**6. MTP 替代 MCP**

传统方式：每个工具注册为独立的 tool_call，50 个工具 = 100K token 的 schema 定义。Agent 每次调用一个工具，数据在 context 中反复搬运。

MTP 方式：一个 `python_exec` 入口，Agent 写 Python 代码编排工具调用。变量留在 RAM，`dir()` + `help()` 渐进发现。

为什么？因为在垂直领域（如安全攻防），工具数量多且需要编排（A 的输出是 B 的输入）。传统方式的多轮 tool_call 导致 context 爆炸和数据丢失。代码编排天然支持变量传递和流程控制。

**7. 统一路由链路**

所有消息——Channel、Cron、Connector、workspace_send——都走同一条 `ExecutionGateway → TaskRouter → SessionScheduler → AgentLoop` 链路。

为什么不为 Cron 或 Connector 建立专用通道？因为专用通道意味着重复实现 session 管理、task 解析、HITL 拦截等逻辑。统一链路确保所有执行享受同一套基础设施。

---

### 主线二：Pattern — 思维框架而非脚本

**问题**：自然语言 Prompt 对执行路径的约束力弱。你可以告诉 agent"先做 A 再做 B"，但它可能跳过 A 直接做 C。这不是模型能力的问题，而是表达形式的局限。

**方案**：用 APG（Agent Pattern Graph）定义思维框架。YAML 声明节点和边，边的条件是自然语言。AI 在框架内自主决策——框架约束"经过哪些思维步骤"，AI 决定"每个步骤具体做什么"。

#### 关键设计决策

**1. 自然语言边条件（非确定性路由）**

边的条件是自然语言（如"信息充分"、"质量满意"），AI 在运行时根据上下文判断是否满足。

为什么不是布尔表达式？因为 Agent 的决策本质上是语义判断，不是形式逻辑。"分析是否充分"无法用代码精确表达。自然语言条件让 AI 利用自己的理解能力做出判断，这正是 LLM 的强项。

这也是 Pattern 区别于传统 Workflow 的根本——**Pattern 是概率性的思维引导，Workflow 是确定性的流程控制**。

**2. Overlay 机制：Pattern 保持纯粹**

Pattern 本身不包含领域知识。领域差异全部由 Task 通过 overlay 注入（task_md 注入知识，node_context 覆盖 prompt，node_evaluate_modes 配置审批策略）。

为什么？因为同一个 ralphloop Pattern 应该能驱动安全扫描、代码审查、日报生成等完全不同的任务。如果 Pattern 包含领域知识，就失去了复用性。Overlay 让 Pattern 成为纯粹的思维框架，领域差异在 Task 层面处理。

**3. Supervisor FSM vs APG Node 的分离**

运行时有两层节点：用户定义的 APG Node（思维步骤）和框架固定的 Supervisor Node（执行机器：IntentNode/RunNode/EvalNode/EndNode）。

为什么分两层？因为 APG Node 是"要思考什么"（用户定义），Supervisor Node 是"如何执行思考"（框架保证）。分离让框架可以在不改变用户 Pattern 的情况下改进执行逻辑（如添加 checkpoint 支持、改进评估策略）。

**4. intent-core 不知道 intent-claw 的存在**

GraphRunner 属于 intent-core，只消费 SubGraph + metadata。所有编排层概念（Task、Workspace、Skill）通过 metadata 透传。

为什么？因为 intent-core 是通用的 APG 运行时，不应该绑定到特定的编排框架。这样 intent-core 可以被其他编排层复用，也可以单独用于简单场景（如 `aide run` 直接执行 Pattern）。

---

### 主线三：人机交互 — 人在关键点介入

**问题**：AI 全自动执行不可信（可能犯错、可能越权），全程人工监督太低效（失去 AI 的价值）。需要在两个极端之间找到平衡。

**方案**：Checkpoint 三态审批。在关键决策点（而非每一步）引入人类审批，每个节点可独立配置审批策略（人类审批 / 跳过 / AI 自审）。

#### 关键设计决策

**1. 统一 Checkpoint 机制**

所有人机交互都是 checkpoint + pause + resume。没有异步桥接（旧的 HumanInputBridge 已删除）。

为什么删除异步桥接？因为异步桥接引入了复杂的 Future 管理和竞态条件。Checkpoint 机制更简单——Action 产出 checkpoint 后立即退出，EvalNode 负责等待和判断。状态管理从并发 Future 简化为顺序的 metadata 读写。

**2. Per-node 审批粒度**

每个节点独立配置审批策略，而非全局开关。

为什么？因为不同节点的风险不同。"生成报告"可以自动通过，"执行扫描"需要人类确认。全局开关要么太宽松（高风险操作自动执行），要么太严格（每一步都要人工批准）。

**3. 三态设计**

- `__hitl__`：人类审批
- `__skip__`：跳过审批
- prompt 名称：AI 辩证审批（用指定评审标准）

为什么有 AI 辩证审批？因为很多审批可以由 AI 自己完成（如代码风格检查、格式验证），但需要明确的评审标准。直接跳过审批丢失了质量保证，人类审批又太重。AI 辩证审批用结构化的评审标准（Prompt 资源）驱动 AI 自评，是中间路线。

**4. Channel vs Connector 的分离**

Channel 被动接收人类消息（双向管道），Connector 主动拉取系统事件（单向采集 + 去重）。

为什么分离？因为两者的生命周期和语义完全不同。Channel 是长连接（bot 持续在线），Connector 是批处理（定时拉取）。Channel 需要双向通讯（收消息 + 回消息），Connector 只需要产生 ExecutionRequest。去重逻辑（游标机制）只有 Connector 需要。合并它们会导致接口臃肿。

**5. Checkpoint 是节点边界**

Checkpoint 在 Action 执行完毕后暂停（EvalNode 阶段），不是 Action 中途暂停。

为什么？因为中途暂停需要保存和恢复 Action 的执行上下文（局部变量、MTP heap 状态、LLM 对话历史），复杂且脆弱。节点边界暂停只需要保存 PendingCheckpoint 到 metadata，简单可靠。Action 通过 `request_early_exit()` 提前结束自己，控制权自然转移到 EvalNode。

---

## 设计原则

**1. 不增加抽象，复用已有机制**

Workspace Channel 就是普通 Channel + routing 短路。`workspace_send()` 就是 `gateway.deliver()`。Task 的 `__default__` 让无 task_id 的消息也走统一管道。不为特殊场景发明新概念。

**2. 所有通讯走同一链路**

Channel、Cron、Connector、workspace_send 全部汇入 `ExecutionGateway → TaskRouter → SessionScheduler → AgentLoop`。没有特殊通道，没有旁路。

**3. Workspace 是边界，不是容器**

Workspace 是执行隔离、身份、记忆、安全的边界——不仅仅是存放文件的目录。

**4. Task 是执行的原子单元**

所有执行都通过 Task 管道。Task 将触发、思维模式、知识、会话策略绑定为声明式模板。

**5. 专家主导，AI 执行**

意图工程本质上是专家工程。领域专家定义能力（Skill）、流程（Pattern）、任务模板（Task）和知识。AI 负责可靠执行，而非自行发明策略。

**6. 类型系统替代 Prompt**

Overlay 用结构化绑定替代自然语言约束。类型系统不会幻觉、不会遗漏、不会因上下文过长而遗忘。

**7. 声明式优先，命令式兜底**

Task 用 YAML/JSON 声明，Pattern 用 YAML 声明，资源用列表声明。需要时才写 Python。

---

## 系统架构

### 总体分层

```
intent-lang (实验性)   Python DSL: State + Intent 代数
       ↓
intent-core            APG 运行时：解析 YAML 图，驱动 AI 逐节点执行
       ↓
intent-claw            编排层：Workspace, Task, Session, Channel, Checkpoint
       +
MTP                    持久化工具执行协议
       +
aide                   CLI 工具
       +
intent-viewer          React 实时可视化
```

- **intent-lang**（实验性）—— Python DSL，用 State（事实集合）和 Intent（状态变换算子）描述目标
- **intent-core** —— APG 运行时。解析 YAML 图定义，驱动 AI 逐节点执行，不知道编排层的存在
- **intent-claw** —— 编排层。Workspace 管理、Task 管道、会话持久化、多通道接入、人机协作
- **MTP** —— Meta Tooling Protocol，持久化 Python 执行替代多轮函数调用
- **aide** —— CLI 工具，对话、执行 pattern、管理 workspace 和资源
- **intent-viewer** —— React 组件库，实时可视化 APG 执行图

### 核心执行链路

无论消息来自哪里，最终都汇入同一条链路：

```
消息源（CLI / Channel / Connector / Cron / workspace_send）
    ↓
ExecutionGateway（L1: channel+session_id → Workspace）
    ↓
TaskRouter（L2: RouteRule → task_id）
    ↓
SessionScheduler（session lock + task apply）
    ↓
AgentLoop（加载资源、构建上下文）
    ↓
PatternExecutor（解析 YAML → 应用 Overlay → 创建 GraphRunner）
    ↓
GraphRunner（Supervisor FSM: IntentNode → RunNode → EvalNode → EndNode）
```

### 运行模式

- **单 Workspace runtime**：`aide workspace run <workspace>`，面向一个 Workspace 的长期运行
- **Gateway**：`aide gateway`，面向多 Workspace 的统一 API 和平台管理
- 两种模式复用同一条执行内核，区别是对外暴露的运行边界

---

## 延伸阅读

| 文档 | 内容 |
|------|------|
| [概念词典](concepts.md) | 每个概念的精确定义、代码职责、存储语义、并发语义 |
| [功能架构](architecture.md) | 完整架构图、执行流程图、模块清单 |
