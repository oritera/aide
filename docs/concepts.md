# aide 概念词典

> 概念语义的规范文档。每个概念：定义 → 职责边界 → 关键不变量。

---

## 概览

### 设计理念：AI-First + Fail-Fast

aide 的架构围绕一个核心假设：**AI 是主要决策者，人类是高价值场景的显式参与者**。

| 原则 | 含义 | 反模式 |
|------|------|--------|
| **AI-First** | AI 自主评估是默认路径；人类审批是显式升级，不是默认守门 | 所有 checkpoint 默认等人 |
| **Fail-Fast** | 路由/资源找不到就报错，不静默兜底 | 多级 fallback chain 吞错误 |
| **显式声明** | 所有行为通过 Task/Pattern/Route 声明，不依赖隐式推断 | "猜"用户想要什么 |
| **分层覆盖** | 资源按 Builtin（基座）→ 全局 → Workspace（定制）做**声明式解析**；高层覆盖低层。这是公开规则，不是失败后的兜底 | 查找失败后静默切到另一条路径 |
| **`__default__` 是默认 Task** | 每个 Workspace 的零配置起点和默认 task，不是"出错后才启用的兜底" | 把 `__default__` 当 fallback |

> **"No silent fallback"规则**：除非某处**明确注明原因**，核心系统中不保留静默降级路径。配置缺失、路由失败、资源缺失时，应立即报错并给出明确诊断信息；只有像资源分层解析这类**事先声明的规则**，才不视为 fallback。

### 三层领域隔离

aide 的代码分为三层，每层有严格的领域边界：

| 层 | 包 | 职责 | 领域知识 |
|----|-----|------|---------|
| **Core** | `intent_core` | 纯 Pattern 执行引擎——SubGraph 解析、节点调度、Executor 抽象、事件总线 | **零领域知识**。不知道 Task/Workspace/Skill 的存在 |
| **Claw** | `intent_claw` | 通用 Workspace 管理——Task/Session/路由/Channel/工具注册/MTP 生命周期 | **零领域知识**。不知道渗透测试/代码审查/数据分析是什么 |
| **Workspace Tools** | `resources/tools/{name}/`、各 workspace 的 `.aide/tools/` | 领域专业知识——工具实现、领域提取器、专业 prompt | **所有领域知识在这里**。CTF flag 提取、代码审查规则等 |

**关键不变量**：
- `intent_core` 对 `intent_claw` 零运行时导入（仅 `TYPE_CHECKING`）
- `intent_core` 和 `intent_claw` 中**不得包含任何领域特定逻辑**（如 CTF flag 正则、特定产品漏洞检测、行业术语解析）
- 领域特定的事实提取、进度检测、记忆策略通过 **hook/callback 注入**，不硬编码在 core/claw 中
- Workspace Tools 是 MTP 工具脚本，通过 `python_exec` 在 MTP Instance 中执行，core/claw 只提供加载和注册机制

> 判断规则：如果一段代码删除后，某个特定领域（如渗透测试）不能工作但其他领域不受影响，那它就是领域知识，必须放在 Workspace Tools 层。

---

### 四条主线

| 主线 | 核心问题 | 概念 |
|------|----------|------|
| **Workspace — AI 的存在** | Agent 存在于哪里 | Workspace, Task, Session, 两层路由, Skill, Prompts, Memory, MTP |
| **Pattern — Agent 的思维** | Agent 如何思考 | Pattern/SubGraph, Node, Edge, Overlay, GraphRunner |
| **IoA — Agent 的连接** | Agent 如何协作 | Space(L0), Node/Message/Ref(L1), Team/Checkpoint/Handoff/Subagent(L2) |
| **人机交互 — 用户的心智** | 用户如何参与 | Channel, Connector, Checkpoint |

### 存储语义总表

| 概念 | 真相 (Source of Truth) | 索引 (Index) | 重建规则 |
|------|----------------------|-------------|----------|
| Session | JSONL 文件 `sessions/{id}.jsonl` | workspace.db `SessionRecord` | DB 可删重建 |
| Task | 混合：TASK.md 存定义，DB 存运行状态 | intent.db `TaskRecord` ↔ `tasks/{name}/TASK.md` | 文件 → DB 双向同步 |
| Workspace | 工作区文件树（`project_root` / `.aide/` / `AGENTS.md` 等） | intent.db `WorkspaceRecord` | 文件是主真相，DB 可删重建；不允许无文件 workspace |
| Resources | 磁盘文件 | intent.db `ResourceRecord` | 文件是主真相，DB 存索引 |
| Tools | `_builtin.yaml` + `.aide/tools.yaml` + `{name}/infra.yaml` | Registry（内存） | 每次启动从文件重建 |

### IoA 协议栈

| 层 | 名称 | 实体 | 职责 |
|----|------|------|------|
| **L0** | 域层 | **Space** | 通信域——所有交互发生的隔离容器，定义参与者集合和内容 schema 约束 |
| **L1** | 原语层 | **Node, Message, Ref** | 协议原语——身份（谁）、内容（说什么）、引用/路由（给谁/关联什么） |
| **L2** | 应用层 | **Team, Checkpoint, Handoff, Subagent** | 应用模式——在 L0/L1 之上通过 content schema 约定的业务语义 |

**设计原则**：
- L0/L1 由 Go 服务（`chainreactors/internet-of-agent`）实现，aide 通过 `IOAClient` HTTP 接入
- L2 不引入新的协议概念，仅通过 `content` 字段的 schema 约定实现语义区分
- 每个 L2 模式的首条消息携带 `content_schema` 设置到 Space，后续消息自动校验
- Node 身份是内部传输细节；应用层使用 `task_id` 作为公开语义身份

### 并发模型总表

| 隔离层级 | 机制 | 粒度 | 说明 |
|----------|------|------|------|
| Workspace | 独立 SessionScheduler | per-workspace | 不同 Workspace 互不影响 |
| Session | asyncio.Lock | per-session | 同一 session 严格串行，不同 session 并行 |
| MTP heap | 无独立锁 | per-workspace 共享 | 安全性依赖 session 锁 |
| EventBus | 无锁 | per-request 元数据隔离 | RequestContext 区分来源 |
| spawn() | 独立 asyncio.Task | per-spawn | 无 session 锁，自有超时 |

---

## 主线一：Workspace — AI 的存在

### 1.1 Workspace（工作空间）

**一句话**：Agent 存在的世界——身份、记忆、能力、资源的隔离边界。

| 是 | 不是 |
|----|------|
| 执行隔离边界（不同 Workspace 的 Session/Task/Memory 默认互不可见） | 不是纯 DB 虚拟对象（每个 Workspace 必须落在真实文件树上） |
| Agent 的身份来源（AGENTS.md） | 不是 Agent 实例（一个 Workspace 同时处理多个 Session） |
| 资源的白名单作用域 | 不是进程隔离（沙箱由 `aide worker --sandbox` 负责） |

**职责分工**：
- `WorkspaceManager`：工厂 + 生命周期 + 全局资源 CRUD
- `SessionScheduler`：per-session 串行锁 + Task 解析 + 执行调度
- `WorkspaceInstance`：运行时上下文容器（AgentLoop + Executor + ToolManager + Recorder）

**生命周期**：`create/attach → start → running → stop → delete`

**关键不变量**：
- Workspace 必须对应真实文件树；不存在“只有 DB 记录、没有文件根”的 workspace
- Workspace 的资源列表是白名单——Agent 只能使用声明过的 Skills/Patterns/Tools
- 工具声明：`.aide/tools.yaml` 列出额外启用的 `namespace/toolset`（如 `toolsets: [aide/craft, mtp/browser]`），默认 toolset 总是加载
- 三层资源分层覆盖：Builtin（基座）→ 全局资源库 → Workspace 本地（定制），高层覆盖低层；这是**声明式资源解析规则**，不是失败后的 fallback
- 每个 Workspace 拥有独立的 SessionScheduler、MTP Instance 和隔离的 Registry

---

### 1.2 Task（任务模板）

**一句话**：可复用的执行模板——将"何时触发 + 怎么想 + 知道什么 + 会话策略"绑定为声明式单元。

| 是 | 不是 |
|----|------|
| 持久化的执行模板（SQLModel + TASK.md） | 不是一次具体执行（Task 是模板，Execution 是实例） |
| Pattern + 知识 + 会话策略的绑定 | 不是 Pattern（Task 选择 Pattern 并注入知识） |
| 所有执行的入口（包括 `__default__` 基座任务） | 不是 Cron Job（cron 只是触发方式之一） |

**核心字段**：

| 类别 | 字段 | 语义 |
|------|------|------|
| 思维 | `pattern` | 选择思维模式（ralphloop, reflection, epe...） |
| 知识 | `task_md`, `node_context` | 领域知识注入 + 特定节点 prompt 覆盖 |
| 会话 | `session_mode`, `context_mode` | 会话复用策略 + 上下文传递模式 |
| 审批 | `default_evaluate_mode`, `default_evaluate_resources`, `node_evaluate_modes`, `node_evaluate_resources` | 默认审批策略 + 节点级审批覆盖 + 对应评审资源 |
| 触发 | `cron_expr`, `routes` | 定时触发 + Layer 2 路由规则 |

**Overlay 注入**：Task 通过 `to_execution_spec()` 生成 `PatternExecutionSpec`，携带所有 overlay 传递给 `PatternExecutor`：

| Overlay | 作用 |
|---------|------|
| `task_md` | 全局领域知识注入每个节点 |
| `node_context` | 特定节点的 prompt 覆盖 |
| `context_mode` | 控制 heap 跨节点持久性 |
| `default_evaluate_*`, `node_evaluate_*` | 默认审批策略、节点级审批覆盖，以及对应评审资源 |

**关键不变量**：
- 所有执行都走 Task 管道——即使没有显式 task_id，也会使用 `__default__` 基座任务（不是 fallback，是 Workspace 的零配置起点）
- `__default__` 基座任务在 Workspace 创建时自动生成
- PatternExecutionSpec 是 Task 和 PatternExecutor 之间的唯一接口

---

### 1.3 Session（会话）

**一句话**：一次或多次交互的对话线程——消息历史的持久化容器。

| 是 | 不是 |
|----|------|
| 跨多次执行的持久对话线程 | 不是单次执行（Execution 是瞬时的） |
| 消息历史的 append-only 存储 | 不决定何时创建（Task 的 session_mode 决定） |

**三种模式**（语义是“这次执行应生成新 session，还是复用旧 session”；字符串格式只是实现细节，不是概念契约）：

| 模式 | 会话策略 | 语义 |
|------|----------|------|
| `new` | 生成新 session_id | 每次执行开启新线程 |
| `persistent` | 返回稳定的 session_id | 跨所有执行共享同一线程 |
| `rolling` | 返回时间窗口内稳定的 session_id | 按日滚动复用 |

**关键不变量**：
- JSONL 文件是不可变真相——DB 可以删除并从文件重建
- 同一 session 内永远只有一个请求在执行（session 锁保证）
- Session ID 由 Task 的 session 策略在请求处理开始时解析一次，执行过程中不变

---

### 1.4 两层路由

**一句话**：所有消息经过两层路由——Layer 1 找 Workspace，Layer 2 找 Task。

```
消息 → L1 (ExecutionGateway: channel+session_id → Workspace)
                    ↓
         L2 (TaskRouter: RouteRule → task_id)
                    ↓
         SessionScheduler → AgentLoop
```

**Layer 1 — 绑定解析**（非 fallback chain，找不到即报错）：
1. 内存绑定缓存 `_bindings[(channel, session_id)]`
2. DB 查询 `BindingStore`
3. Workspace Channel 的 `routing.default_workspace` 直接绑定（显式配置，非兜底）
4. 无匹配 → **立即报错**（不静默降级）

首次请求时自动绑定：`gateway.deliver()` → `bind_workspace(workspace, channel, session_id)`。

**Layer 2 — Task 解析**（显式路由，非 fallback chain）：
1. 请求中显式 `task_id` → 直接使用
2. `RouteRule` 匹配（按 priority DESC 排序，`exclusive` 标志短路）
3. 无显式 task 且无路由命中 → 使用 `__default__` 默认 task（Workspace 的零配置起点，不是"找不到时的兜底"）
4. 若 `__default__` 缺失或被禁用 → **立即报错**（配置错误，不静默降级）

**路由键**：`(workspace, ingress_kind, source_name)`
- `ingress_kind="channel"` → `source_name = request.channel`
- `ingress_kind="connector"` → `source_name = request.source`
- `ingress_kind="internal"`（spawn/event_bus）→ **跳过 L2 路由**

**多 Task 匹配**：Router 返回多个 task_id 时，`asyncio.gather()` 并行执行所有匹配 Task。这是**并行扇出**，不是 fallback。

**关键不变量**：
- 所有通讯（Channel、Cron、Connector、workspace_send）都走同一条路由链路
- internal 请求跳过 L2；若未显式指定 task，则落到 `__default__` 默认 task
- Workspace Channel 是普通 Channel + `routing.default_workspace` 显式绑定

**统一执行路径**：
```
CLI / API / Channel / Connector / HITL
  → gateway.deliver(ExecutionRequest)
    → SessionScheduler.submit()      ← task 解析 + session 锁
      → AgentLoop.handle()            ← 唯一执行入口
        → _execute_task_request()     ← pattern 执行 + session 持久化
```
- 没有独立的 chat/session 路径——chat 就是走 `__default__` 基座任务
- HITL 恢复通过 metadata 注入（`HITL_RESOLUTION_KEY`），走同一条执行路径

---

### 1.5 Skill（专家知识）

**一句话**：领域专家经验的结构化编码——目录结构，包含 SKILL.md + frontmatter + 支撑文件 + 依赖声明。

**结构**：
```
skills/{skill_name}/
├── SKILL.md          # 主文件（frontmatter 元数据 + Markdown 内容）
├── examples/         # 示例文件（可选）
└── *.md              # 支撑文档（可选）
```

**三层分层覆盖**（Builtin 是基座，Workspace 是定制）：
1. Builtin 基座：`aide/resources/skills/builtin/`
2. 全局资源库：`~/.aide/resources/skills/`
3. Workspace 本地：`{workspace}/.aide/skills/`

高层覆盖低层同名资源。某一层未定义时直接按分层解析命中已有层；这是显式规则，不是静默降级。

---

### 1.6 Prompts（提示词资源）

**一句话**：纯 `.md` 文件的 LLM 指令文本——无元数据，用于评审标准、节点 prompt 绑定、系统提示。

**引用方式**：`prompt:quality`（显式）、`skill:reviewer`（Skill）、`quality`（裸名默认为 prompt）。

**搜索路径**（分层覆盖，同 Skill）：Builtin → 全局 → Workspace。未在高层定义时按该顺序解析已有层；这是显式规则，不是 fallback。

**用途**：Task 评审标准、节点 prompt 绑定、系统提示（identity_claw.md 等）。

---

### 1.7 Memory（长期记忆）

**一句话**：Agent 的跨 session 持久记忆——claw 提供底层存储和 prompt 自动注入，工具层提供读写 API；严格按 Workspace 隔离。

| 类型 | 文件 | 操作模式 |
|------|------|----------|
| 工作区记忆 | `memory.md` | 可覆写 |
| 历史时间线 | `history.md` | Append-only |

**分层职责**：
- **claw 层**（`memory/loader.py`）：底层 API（read/write/recall/append_history）+ prompt 构建时自动注入相关记忆。不调 LLM，不做总结/提取。
- **工具层**（`resources/tools/memory.py`）：暴露给 Agent 的读写工具（`memory_write`、`memory_search`、`commit_progress` 等）。Agent 通过 MTP 工具自主管理记忆。
- **知识提取/总结**：不由 claw 内置。由 Pattern 的节点或 MTP 工具触发（workspace 自行配置）。

**检索机制**：`recall(query, limit)` 分词匹配评分，返回 top-N，按 `min_relevance` 过滤后注入 prompt。

**与 Craft 的区别**：
- **Memory** = 运行时状态（事实、进度、坐标），claw 层管理，自动注入 prompt；严格随 workspace 隔离
- **Craft** = 持久化知识（playbook、案例、教训），workspace 工具层管理（`craft_save`/`craft_recall`），不自动注入

---

### 1.8 MTP（Meta Tooling Protocol）

**一句话**：持久化 Python 执行环境——Agent 通过 `python_exec` 写代码编排工具，变量留在 RAM。

**职责分工**：
- `WorkspaceToolManager`：工具目录发现 + 隔离 Registry 构建 + Instance 生命周期
- `Instance`：MTP 执行运行时（heap + 注册表）
- `Registry`：工具注册表（namespace 过滤），每个 Workspace 独立实例（不使用全局单例）

**工具目录结构**（目录是资源位置，运行时暴露 `namespace/toolset`）：
```
resources/tools/
├── _builtin.yaml          # 声明总是加载的工具名
├── fs/                    # 每个工具一个目录
│   ├── infra.yaml         # 工具声明（type, name, path, description）
│   └── fs.py              # 工具实现
├── craft/                 # optional 工具
│   ├── infra.yaml
│   └── craft.py
└── browser/               # 多文件工具
    ├── infra.yaml
    └── __init__.py ...
```

**工具分层**（三层加载，不依赖文件复制）：

| 层级 | 来源 | 加载方式 | 示例 |
|------|------|---------|------|
| **builtin** | `resources/tools/_builtin.yaml` 声明 | 总是加载默认 toolset | `mtp/fs`, `aide/memory`, `aide/checkpoint` |
| **workspace-selected** | workspace `.aide/tools.yaml` 声明 | 按 `namespace/toolset` 启用 | `aide/craft`, `mtp/browser`, `aide/task_pool` |
| **workspace-local** | `.aide/tools/{name}/infra.yaml` | workspace 本地自定义 | 项目特定工具 |

**ToolManager 加载流程**：
```
_create_isolated_registry()           # 空 Registry（不用全局单例）
  → _load_tool_resources(all_builtin) # 加载 resources/tools/*/infra.yaml
  → _read_workspace_toolsets()        # .aide/tools.yaml 声明 namespace/toolset
  → _load_workspace_local_tools()     # .aide/tools/*/infra.yaml
  → _build_filtered_registry()        # 按 config.tool_namespaces 过滤
```

**MCP 服务**：每个 Workspace 启动一个持久 HTTP MCP 服务（`WorkspaceMCPServer`），所有 executor（PydanticExecutor、CodexExecutor、ClaudeCodeExecutor）通过同一 MCP URL 路由工具调用。

**工具描述（渐进发现）**：`python_exec` 的 tool description 使用 summary 模式——每个工具只输出 `- name: 一行描述`，不输出完整签名。Agent 通过 `help(tool)` 在运行时获取详细文档。

**关键不变量**：
- 每个 Workspace 使用独立 Registry——不读取全局 `~/.mtp/infra.yaml`，避免跨 workspace 污染
- MTP heap 非线程安全——必须在 session 锁内操作
- 每个 Workspace 有且仅有一个本地 MTP Instance
- MTP 与 sandbox 无关——sandbox 是 worker 级概念（`aide worker --sandbox`），MTP 始终进程内运行
- `activate()` 通过 ContextVar 设置线程局部上下文
- 工具声明是白名单——workspace 只能使用默认 toolset + 显式声明的 workspace toolset + 本地自定义

---

## 主线二：Pattern — Agent 的思维

### 2.1 Pattern / SubGraph（思维模式）

**一句话**：YAML 声明的有向图，定义 AI 的思维框架——不控制做什么，优化怎么想。

| 是 | 不是 |
|----|------|
| 可复用的思维模板 | 不是脚本（不逐步牵引 AI，给框架让 AI 自主决策） |
| 节点 + 边的有向图（YAML 声明） | 不是 Workflow（Workflow 是确定性 if-else，Pattern 是概率性思维引导） |
| 纯粹的思维结构（不含领域知识） | 不是 Task（Task 选择 Pattern 并注入知识） |

**内置 Pattern**：

| Pattern | 思维方式 | 适用场景 |
|---------|----------|----------|
| `ralphloop` | 行动 → 评估 → 重试/完成 | 探索性任务 |
| `reflection` | 起草 → 批评 → 改进 | 质量迭代 |
| `explore_plan_execute` | 探索 → 规划 → 执行 | 先了解再行动 |
| `plan_and_execute` | 规划 → 执行 → 验证 | 目标明确的多步骤 |
| `research` | 调研 → 综合 → 输出 | 信息收集分析 |

**图结构约束**：恰好 1 个 Intention 节点（入口）、≥1 个 Result 节点（出口）、所有节点 ID 唯一。`SubGraph.validate_structure()` 在解析时强制执行。

---

### 2.2 Node（节点）

**一句话**：Pattern 图中的执行单元——三种类型各有明确职责。

| 类型 | 职责 | 数量约束 |
|------|------|----------|
| **Intention** | 解析用户输入，提取结构化参数 | 恰好 1 个（入口） |
| **Action** | 调用工具、执行核心逻辑 | 1~N 个 |
| **Result** | 定义交付标准（不执行），触发终止 | ≥1 个（出口） |

> **Evaluation 类型**已废弃（向后兼容保留为 Action 别名）。路由评估由框架的 EvalNode 自动完成，Pattern 不需要显式定义评估节点。

**Result 节点语义**：Result 节点的 prompt 不是执行指令，而是**交付标准**——描述什么条件下算完成。EvalNode 在每次路由决策时读取交付标准，当条件满足时路由到 Result 节点触发终止。

**核心字段**：`id`, `type`(NodeType), `name`, `prompt`(Action 的执行指令 / Result 的交付标准), `input/output`(类型化 I/O), `edges`(出边列表), `history`(是否包含对话历史)。

**APG Node vs Supervisor Node**：

| | APG Node | Supervisor Node |
|---|----------|-----------------|
| 定义者 | 用户在 YAML 中声明 | 框架固定（IntentNode/RunNode/EvalNode/EndNode） |
| 语义 | 思维步骤（"探索环境"、"生成报告"） | 执行机器（"调用 LLM"、"路由选择"） |
| 数量 | 每个 Pattern 不同 | 固定 4 个 |

---

### 2.3 Edge（边）

**一句话**：节点之间的条件转移——条件是自然语言，由 AI 运行时评估。

**核心字段**：`to_node`(目标节点 ID), `condition`(自然语言条件)。

**关键语义**：边的条件不是布尔表达式，而是语义判断（如"信息充分"、"质量满意"）。AI 在运行时根据上下文选择满足条件的边。这是 Pattern 区别于 Workflow 的根本——**非确定性路由**。

---

### 2.4 Overlay 机制

**一句话**：Task 对 Pattern 的运行时修改——注入知识、覆盖 prompt、调整审批策略，让 Pattern 保持纯粹。

**实现方式**：`PatternExecutionSpec` 的配置写入 SubGraph 的 metadata，运行时由各 prompt section 按优先级读取。优先级从低到高：Node 名称 → Node prompt → Task 知识(task_md) → 动态上下文 → Node 规则 → Bound prompts(node_context) → Guardrail。

**关键不变量**：
- Pattern YAML 本身不包含领域知识——所有领域差异通过 Overlay 注入
- 同一个 Pattern 通过不同 Task 的 overlay，可以驱动完全不同的业务

---

### 2.5 GraphRunner（意图执行器）

**一句话**：Pattern 图的运行时引擎——Supervisor FSM 驱动 LLM 逐节点执行。

**Supervisor FSM 循环**：
```
IntentNode（解析意图）→ RunNode（执行 Action：LLM + MTP）→ EvalNode（路由选择）
    → Result 节点 → EndNode（返回结果）
    → 非 Result → RunNode（继续下一个 Action / 自环重试）
```

**EvalNode 路由决策依据**（三要素）：
1. **Action Output**——当前 action 节点的执行结果（message + data）
2. **Checkpoints**——action 执行过程中提交的检查点（过程记录，不影响控制流）
3. **Delivery Conditions**——Result 节点的 prompt（交付标准）+ Task 知识（task_md）

EvalNode 只做路由——不存在隐式的 revise（重执行）或 reject（终止）。重试通过 Pattern 的自环边（action → 自身）实现，终止通过路由到 Result 节点实现。

**关键不变量**：
- IntentNode **不触发** EvalNode——解析意图后直接进入第一个 Action（RunNode）
- EvalNode 只插入在 **Action 节点之后**
- GraphRunner 属于 `intent-core`——**不知道 Task/Workspace 的存在**
- 所有编排层概念（task_md, evaluate_modes, prompt_bindings）通过 SubGraph.metadata 透传
- GraphRunner 只消费 SubGraph + Executor + metadata

---

### 2.6 AgentResponse（执行返回语义）

**一句话**：`AgentResponse` 是全链路唯一返回契约；executor 只产出原始文本，结构化摘要由 oracle 后处理提取。

**核心规则**：
- `AgentResponse` 从 GraphRunner → PatternExecutor → AgentLoop → SessionScheduler → Gateway **全程传递，不降级**
- str 转换仅在 Channel 发布时发生：`_publish_final()` → `to_markdown()`——**唯一降级点**
- Executor 返回原始文本（`message` 字段），oracle 层通过 `_enrich_response()` 提取 `title` 和 `summary`
- 结构化数据（如 `EvalDecision`）不通过 executor 输出传递，而是通过 IntentContext mailbox（工具写入，节点消费）
- 不存在独立的"直聊"路径——所有请求统一走 Task 解析 → Pattern 执行

---

## 主线三：IoA — Agent 的连接

> IoA（Internet of Agent）是 aide 的分布式 Agent 通信基础设施。所有 Agent 间协作——团队广播、检查点审批、工作交接、子任务委派——都构建在 IoA 协议栈之上。

### 3.0 IoA 协议总览

**一句话**：三层协议栈——Space 提供通信域，Node/Message/Ref 提供原语，应用模式通过 content schema 约定语义。

```
┌──────────────────────────────────────────────────────────────┐
│  L2 应用层   Team │ Checkpoint │ Handoff │ Subagent          │
│              (content schema 约定，不引入新协议概念)            │
├──────────────────────────────────────────────────────────────┤
│  L1 原语层   Node(身份) │ Message(内容) │ Ref(引用/路由)      │
│              (通信原语，所有 L2 模式的构建块)                   │
├──────────────────────────────────────────────────────────────┤
│  L0 域层     Space(通信域)                                    │
│              (隔离容器，定义参与者集合 + content_schema 约束)    │
└──────────────────────────────────────────────────────────────┘
                            │
                    Go Server (chainreactors/internet-of-agent)
```

**L0 — Space（通信域）**：

| 是 | 不是 |
|----|------|
| 所有交互发生的隔离容器 | 不是 Workspace（Space 是通信域，Workspace 是执行域） |
| 参与者集合的定义 | 不是权限系统（加入 Space = 可读写） |
| content_schema 的作用域 | 不是消息存储（消息属于 Space 但 Space 不仅是存储） |

Space 是 IoA 的最基础概念——没有 Space，Node 无法通信、Message 无处发送。每个 L2 应用模式在使用时创建自己的 Space 实例。

**L1 — Node / Message / Ref（协议原语）**：

| 原语 | 语义 | aide 映射 |
|------|------|-----------|
| **Node** | 通信参与者身份 | `aide.task.{workspace}.{task_id}` — Task 的 IoA 投影 |
| **Message** | 结构化内容载体（sender + content + refs） | 所有 L2 交互的基本单元 |
| **Ref** | 消息间引用 + 节点路由 | `refs.nodes` = 定向路由，`refs.messages` = 上下文引用 |

Node 身份是**内部传输细节**——应用层使用 `task_id` 作为公开语义身份，`IOAClient.node_id` 由框架自动绑定（`ensure_task_ioa_node()`）。

**L2 — 应用模式**：

| 模式 | content schema | 语义 | 生命周期 |
|------|---------------|------|----------|
| **Team** | `TeamMessageContent` | 团队广播/讨论 | 无（持续对话） |
| **Checkpoint** | `CheckpointSubmittedContent` / `CheckpointFeedbackContent` | 过程记录 + HITL 审批 | submit → feedback |
| **Handoff** | `Handoff` | 跨 Agent 工作交接 | fire-and-forget |
| **Subagent** | N/A（走 ExecutionRequest） | 父子委派 | spawn → complete/fail/timeout |

**关键不变量**：
- L2 不引入新协议概念——仅通过 `content` 字段的 JSON schema 实现语义区分
- Space 的 `content_schema` 在首条消息时设置，后续消息自动校验
- Node 注册/绑定对应用层透明——`task_ioa_context()` 上下文管理器封装所有 IoA 初始化
- IoA Server 是无状态服务，aide 是有状态客户端

---

### 3.1 Team（团队协作）

**一句话**：IoA L2 应用模式——通过 Space 广播实现多 Agent 团队协作。

| 是 | 不是 |
|----|------|
| IoA Space 的应用层封装 | 不是独立子系统（无 TeamManager/TeamStore） |
| Node 间的广播通信 | 不是点对点（点对点用 Handoff） |
| 同一 Workspace 内的协作机制 | 不是跨 Workspace（跨 Workspace 用 Handoff） |

**IoA 映射**：
- Team = `Space(name="aide.team.{workspace}.{team_name}")`
- Member = `Node` 加入 Space
- Broadcast = `send(space_id, TeamMessageContent)`
- Discovery = 按 Node metadata 过滤（role, service）

**工具接口**：
| 工具 | 语义 | IoA 操作 |
|------|------|----------|
| `team_create(name, desc)` | 创建团队 | `client.space()` |
| `team_send(team, msg)` | 广播消息 | `client.send(space_id, content)` |
| `team_read(team, limit)` | 读取历史 | `client.read(space_id)` |
| `team_members(team)` | 列出成员 | `space.nodes` → resolve task_id |
| `team_discover(role, service)` | 发现节点 | `list_nodes()` + metadata filter |

---

### 3.2 Checkpoint（过程记录 + HITL）

**一句话**：IoA L2 应用模式——Action 执行过程中的可检查工件，通过 IoA 消息传输，支持跨进程 HITL 审批。

| 是 | 不是 |
|----|------|
| EvalNode 路由决策的输入之一 | 不是控制流（不触发 early exit） |
| IoA Message 的 L2 应用 | 不是纯进程内机制（支持跨进程/跨 UI） |
| HITL 模式下人类参与的触发器 | 不是退出机制（HITL 目的是推进执行） |

**IoA 映射**：
- Checkpoint Space = per-action 消息链
- Submit = `send(space_id, CheckpointSubmittedContent)`
- Feedback = `send(space_id, CheckpointFeedbackContent)`
- 区分 via discriminated union：`type: "checkpoint"` vs `type: "feedback"`

**端到端流程**：
```
Action → submit_checkpoint(kind, title, content)
  → IoA send(CheckpointSubmittedContent) → Space
  → Action 继续/完成
  → EvalNode 收割 checkpoints + action output + delivery conditions
  → effective_mode 判断：
    → autoapprove: AI 直接路由
    → hitl: 暂停 → 人类通过 UI/Channel 发送 feedback
      → IoA send(CheckpointFeedbackContent) → 同一 Space
      → 恢复执行 → AI 路由
```

**关键不变量**：
- Checkpoint 是过程记录，不是控制流
- EvalNode 路由依据 = Action Output + Checkpoints + Delivery Conditions
- HITL 暂停只在 EvalNode 阶段
- 所有 HITL 交互都指向继续执行，不存在"退出"选项

---

### 3.3 Handoff（工作交接）

**一句话**：IoA L2 应用模式——跨一切边界的工作交接，fire-and-forget，发送方交接后不再关心。

| 是 | 不是 |
|----|------|
| 跨 Workspace、跨 Agent 的语义交接 | 不是 Subagent（无父子关系，无生命周期跟踪） |
| Fire-and-forget（发送即遗忘） | 不是 RPC（无 ack、无回调、无超时） |
| 纯内容传递（message + context_ref） | 不是控制流（接收方自行决定如何处理） |

**Content Schema**：
```python
class Handoff(BaseModel):
    type: Literal["handoff"]
    title: str = ""
    message: str = ""
    context_ref: str | None = None  # 可选：引用完整上下文的 message_id
```

**路由模式**（完全依赖 `refs.nodes`）：
| 模式 | refs.nodes | 说明 |
|------|-----------|------|
| 指定交接 | `[target_node_id]` | 定向发给特定 Node |
| 广播交接 | `[]` | Space 内所有成员可见 |
| 多候选交接 | `[a, b, c]` | 发给多个候选 Node |

**接收端**：`HandoffChannel`（标准 BaseChannel 子类）轮询 IoA inbox → 格式化为 ExecutionRequest → 走统一路由链路。Session 路由：`handoff:{sender_node}`。

**上下文传递两层**：
1. **message**（自然语言正文）——足够接收方冷启动
2. **context_ref**（深度回溯）——接收方可通过 `read(space_id, message_id)` 回溯完整上下文

---

### 3.4 Subagent（子任务委派）

**一句话**：同 Workspace 内的父子任务委派——父 Task spawn 子 Task，带超时和通知契约。

| 是 | 不是 |
|----|------|
| 同 Workspace 内的 parent→child 委派 | 不是跨 Workspace（跨 Workspace 用 Handoff） |
| 有生命周期管理（spawn/complete/fail/timeout/cancel） | 不是 fire-and-forget（有明确的完成通知） |
| Task 作为 role definition 被 spawn | 不是 Team（无广播，1:1 关系） |

**SubagentSpec（委派合同）**：
```python
class SubagentSpec(BaseModel):
    prompt: str           # 任务 prompt
    description: str      # 人类可读描述
    role: str             # 映射到 task name（通过 TaskStore.get_by_name()）
    task_id: str          # 显式 task ID override
    context_inheritance: "none|summary"  # 上下文继承模式
    timeout: float | None  # 执行超时
    notify: "completion|never"  # 完成通知策略
```

**生命周期**：`spawned → running → completed | failed | timed_out | cancelled`

**与 IoA 的关系**：
- Subagent 走 `ExecutionRequest` 内部路径，不走 IoA send()
- 完成通知通过 `SubagentResultEvent` → 父 Session 注入
- 但 Subagent 内部可以使用 IoA（team_send, checkpoint 等）

**关键不变量**：
- DelegationContext 通过 ContextVar 传播，不污染 EventRequestContext
- SessionScheduler 管理所有 spawn 的生命周期
- `allow_delegation` 可在 Task/Request 级别限制
- 子 Agent 拥有独立 Session，不与父共享消息历史

---

## 主线四：人机交互 — 用户的心智

### 4.1 Channel（消息通道）

**一句话**：消息进出的双向管道——被动接收用户消息，主动投递 Agent 回复。

**已实现**：CLI, HTTP API, Telegram, DingTalk, Feishu, GitHub, Webhook, **Handoff**。

**消息流**：
- Inbound：用户消息 → `_handle_message()` → `ExecutionRequest` → `gateway.deliver()`
- Outbound：`ClawOutboundEvent` → `channel.send()` → 平台特定格式

**Workspace Channel**：每个 Workspace 可拥有独立 bot 身份。通过 `routing.default_workspace` 显式绑定——收到的消息直接路由到所属 Workspace，跳过 L1 binding 查询。这是显式配置，不是 fallback。

**HandoffChannel**：标准 BaseChannel 子类，轮询 IoA inbox（`GET /nodes/{id}/inbox`），将 Handoff 消息格式化为 ExecutionRequest 走统一路由。与 Telegram/DingTalk 完全同构。

---

### 4.2 Connector（事件采集器）

**一句话**：主动拉取外部事件源，将事件转化为执行请求。

**核心流程**：`fetch()` → `filter_new_events()`（游标去重）→ `ConnectorJobExecutor` → `gateway.deliver()`。

---

> Checkpoint 的详细定义见主线三 §3.2。此处仅强调其在人机交互中的角色：HITL 模式下，Checkpoint 是人类参与的唯一触发点。

---

## 概念关系图

```
Workspace ─── 包含 ──→ Task ─── 选择 ──→ Pattern (SubGraph)
    │                    │                      │
    │                    │ 生成                  │ 由...组成
    │                    ↓                      ↓
    │            PatternExecutionSpec      Node + Edge
    │              (执行合同)                    │
    │                    │                      │ Overlay 修改
    ├── 包含 ──→ Skill   │                      │
    ├── 包含 ──→ Prompts │ 传递给                ↓
    ├── 包含 ──→ Memory  ↓               修改后的 SubGraph
    ├── 包含 ──→ MTP   PatternExecutor           │
    │                    │                      │
    ├── 绑定 ──→ Channel ↓                      ↓
    │              GraphRunner ──→ LLM + MTP Tools
    │                    │
    │                    │ 执行过程中
    │                    ↓
    └── 管理 ──→ Session ← 持久化消息历史
                    ↑
              Checkpoint（IoA L2 → HITL）
                    ↑
           Channel / Connector / HandoffChannel

═══════════════════════════════════════════════════
IoA 协议栈（跨 Workspace 通信基础设施）

  ┌─────────────────────────────────────────────┐
  │ L2: Team │ Checkpoint │ Handoff │ Subagent  │
  ├─────────────────────────────────────────────┤
  │ L1: Node ←──→ Message ←──→ Ref             │
  ├─────────────────────────────────────────────┤
  │ L0: Space                                   │
  └─────────────────────────────────────────────┘
       ↕                    ↕
  Task (IoA Node)     Workspace (IoA Space 归属)

  Task ──注册为──→ IoA Node (aide.task.{ws}.{task_id})
  Team ──映射为──→ IoA Space (aide.team.{ws}.{name})
  Handoff ──通过──→ IoA send() + refs.nodes 路由
  Checkpoint ──通过──→ IoA Space 消息链
```

---

## 易混淆概念辨析

| 易混淆对 | 区别 |
|----------|------|
| **Task vs Pattern** | Task = 做什么（触发+知识+策略），Pattern = 怎么想（思维流程图）。Task 选择 Pattern 并通过 overlay 注入差异。 |
| **Pattern vs Workflow** | Pattern 边条件是自然语言（非确定性，AI 运行时判断），Workflow 是布尔表达式（确定性分支）。 |
| **Channel vs Connector** | Channel 被动接收人类消息（双向），Connector 主动拉取系统事件（单向+去重）。 |
| **Skill vs Prompts** | Skill 是目录结构（SKILL.md + frontmatter + 依赖声明），Prompt 是纯 `.md` 文件（无元数据）。引用：`skill:name` vs `prompt:name`。 |
| **Session vs Execution** | Session 跨多次执行的持久线程（JSONL），Execution 单次处理过程（瞬时）。 |
| **MTP vs MCP** | MTP 有状态+代码编排+变量留 RAM，MCP 无状态+单次 tool_call+数据在 context 搬运。每个 Workspace 一个持久 MCP HTTP 服务暴露 python_exec，Executor 通过 MCP URL 路由。 |
| **builtin vs workspace toolsets** | `_builtin.yaml` 声明默认资源；`.aide/tools.yaml` 只声明额外启用的 `namespace/toolset`。资源目录名是内部加载细节，不是公开工具名。 |
| **APG Node vs Supervisor Node** | APG Node 是用户定义的思维步骤（YAML），Supervisor Node 是框架固定的执行机器（IntentNode/RunNode/EvalNode/EndNode）。EvalNode 只在 Action 后触发，IntentNode 不触发 EvalNode。 |
| **task_md vs Skill** | task_md 是 Task 内联的领域知识，Skill 是可复用的独立资源。两者都注入 prompt。 |
| **AgentResponse** | 全链路返回契约（不降级）；executor 只返回原始文本，结构化摘要由后处理提取。 |
| **`__default__` vs fallback** | `__default__` 是 Workspace 的**默认 task / 零配置起点**，不是"出错后才启用的兜底"。 |
| **AI 自审 vs HITL** | autoapprove = AI 直接路由（主路径）；hitl = 暂停等人回复后 AI 路由。HITL 目的是推进执行，不是退出。 |
| **Space vs Workspace** | Space 是 IoA 通信域（L0，消息容器），Workspace 是 aide 执行域（身份+资源+隔离）。一个 Workspace 内可存在多个 Space（team space, checkpoint space 等）。 |
| **IoA Node vs APG Node** | IoA Node 是通信身份（L1 原语，Task 在 IoA 网络中的投影），APG Node 是 Pattern 图中的思维步骤。两者无关。 |
| **Team vs Subagent** | Team = 多 Agent 广播协作（IoA Space，N:N），Subagent = 父子委派（1:1，有生命周期管理）。 |
| **Handoff vs Subagent** | Handoff = 跨边界交接（fire-and-forget，无生命周期），Subagent = 同 Workspace 委派（有 spawn/complete/timeout）。 |
| **Handoff vs Team** | Handoff = 定向工作转移（通常 1:1），Team = 持续广播讨论（N:N）。都是 IoA L2 应用模式。 |
| **IoA Node ID vs task_id** | Node ID 是内部传输细节（UUID），task_id 是公开语义身份。应用层只用 task_id，框架通过 `TaskIOANodeStore` 做映射。 |

