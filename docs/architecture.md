# aide 功能架构

> 多入口、统一路由、Task 驱动、Pattern 执行 — AI-native Intent Execution Framework

## 全局架构总览

```mermaid
graph TB
    subgraph Actors["使用者"]
        U1["👤 终端用户<br/>Telegram / DingTalk / Feishu"]
        U2["👨‍💻 开发者<br/>CLI / Pattern / Skill"]
        U3["🔧 管理员<br/>HTTP API"]
        U4["🌐 外部系统<br/>GitHub / Webhook"]
        U5["⏰ 定时调度<br/>Cron"]
    end

    subgraph Entry["接入层"]
        CLI["CLI<br/>aide chat / run / skill"]
        CH["Channels<br/>Telegram · DingTalk<br/>Feishu · GitHub"]
        API["HTTP API<br/>FastAPI Gateway"]
        CRON["CronScheduler<br/>APScheduler"]
        CONN["Connectors<br/>事件采集器"]
    end

    subgraph Routing["路由层"]
        GW["ExecutionGateway<br/>统一入口网关"]
        L1["Layer 1: IngressBinding<br/>channel:session → workspace"]
        L2["Layer 2: TaskRouter<br/>RouteRule → task_id"]
    end

    subgraph TaskPipeline["Task 管道"]
        RESOLVE["TaskStore.get()<br/>加载 TaskRecord"]
        APPLY["_apply_task()<br/>注入 PatternExecutionSpec"]
        SESS["Session Identity<br/>new / persistent / rolling"]
    end

    subgraph WorkspaceExec["Workspace 执行"]
        WE["SessionScheduler<br/>per-session 串行锁"]
        AL["AgentLoop<br/>执行引擎"]
        HITL["HumanInputBridge<br/>PPR 人机协作"]
    end

    subgraph PatternExec["Pattern 执行"]
        PE["PatternExecutor<br/>图遍历 + overlay"]
        EX["GraphRunner<br/>Pydantic AI / Claude Code"]
        LLM["LLM Providers<br/>OpenAI · Anthropic"]
        TOOLS["MTP Tools<br/>持久化 Python 执行"]
    end

    subgraph Resources["资源管理"]
        SK["Skills<br/>builtin + workspace .md"]
        PT["Patterns<br/>builtin + workspace .yaml"]
        TM["MTP Namespaces<br/>工具注册表"]
        MM["MarkdownMemory<br/>memory.md + history.md"]
        REG["RegistryManager<br/>HTTP + Git 多源"]
    end

    subgraph Observability["观测"]
        EB["ContextAwareEventBus<br/>事件 + 上下文快照"]
        REC["WorkspaceRecorder<br/>SQLite 执行追踪"]
        HK["HookDispatcher<br/>BEFORE / AFTER 钩子"]
    end

    subgraph Storage["持久化"]
        GDB["Global SQLite<br/>tasks · routes · cron · workspaces"]
        WDB["Workspace SQLite<br/>sessions · events"]
        JSONL["Session JSONL<br/>消息历史"]
        MD["Markdown<br/>memory.md · history.md"]
    end

    U1 --> CH
    U2 --> CLI
    U3 --> API
    U4 --> CH & CONN
    U5 --> CRON

    CLI & CH & API --> GW
    CRON & CONN --> GW

    GW --> L1 --> L2

    L2 --> RESOLVE --> APPLY --> SESS --> WE

    WE --> AL
    AL --> PE --> EX --> LLM
    EX --> TOOLS
    AL -.-> HITL

    AL -.-> SK & PT & TM & MM

    AL -.-> EB --> REC
    AL -.-> HK

    REC --> WDB
    AL --> JSONL
    MM --> MD
    RESOLVE --> GDB

    REG -.->|"install"| SK

    style Actors fill:#e8f5e9,stroke:#388e3c
    style Entry fill:#e3f2fd,stroke:#1565c0
    style Routing fill:#fff8e1,stroke:#f9a825
    style TaskPipeline fill:#fff3e0,stroke:#ef6c00
    style WorkspaceExec fill:#fce4ec,stroke:#c62828
    style PatternExec fill:#f3e5f5,stroke:#6a1b9a
    style Resources fill:#e0f2f1,stroke:#00695c
    style Observability fill:#fafafa,stroke:#616161
    style Storage fill:#efebe9,stroke:#4e342e
```

## 核心执行链路

所有请求无论来源，都遵循同一条 **两层路由 + Task 管道 + Pattern 执行** 路径：

```mermaid
flowchart LR
    A["消息源<br/>CLI / Channel<br/>Connector / Cron"] --> B["ExecutionGateway"]
    B --> C["L1: Binding<br/>→ workspace"]
    C --> D["L2: RouteRule<br/>→ task_id"]
    D --> E["SessionScheduler<br/>session lock"]
    E --> F["AgentLoop"]
    F --> G["PatternExecutor<br/>图遍历"]
    G --> H["GraphRunner<br/>LLM + Tools"]

    style B fill:#fff8e1,stroke:#f9a825
    style C fill:#fff8e1,stroke:#f9a825
    style D fill:#fff3e0,stroke:#ef6c00
    style E fill:#fce4ec,stroke:#c62828
    style G fill:#f3e5f5,stroke:#6a1b9a
```

## 请求生命周期

```mermaid
sequenceDiagram
    participant T as 触发源<br/>(CLI/Channel/Cron/Connector)
    participant GW as ExecutionGateway
    participant L1 as Layer 1<br/>IngressBinding
    participant L2 as Layer 2<br/>TaskRouter
    participant WE as SessionScheduler
    participant HITL as HumanInputBridge
    participant AL as AgentLoop
    participant PE as PatternExecutor
    participant EX as Executor + LLM
    participant MTP as MTP Tools

    T->>GW: ExecutionRequest

    GW->>L1: resolve(channel, session_id)
    L1-->>GW: workspace

    GW->>L2: match(source_type, source_name, content)
    L2-->>GW: TaskRecord (or __default__)

    GW->>WE: submit(request + PatternExecutionSpec)
    Note over WE: 获取 per-session 锁

    WE->>WE: check hitl.try_resolve()
    alt HITL 回复
        WE-->>HITL: resolve pending Future
        Note over WE: 短路返回，唤醒 Pattern
    else 正常请求
        WE->>AL: handle(request)
        AL->>PE: execute_pattern(spec)
        PE->>EX: 逐节点执行

        loop Tool Calling
            EX->>MTP: python_exec(code)
            MTP-->>EX: result
        end

        opt 需要人类决策
            PE->>HITL: review_plan(plan) / ask(options)
            HITL-->>T: ClawOutboundEvent(HUMAN_INPUT_REQUEST)
            Note over HITL: Future 挂起等待
            T->>GW: 用户回复
            GW->>WE: try_resolve → Future set
            HITL-->>PE: Pattern 继续
        end

        EX-->>AL: result
        AL-->>WE: ClawOutboundEvent(FINAL)
    end

    WE-->>T: 回复到 Channel
    Note over WE: 释放 session 锁
```

## 两层路由机制

```mermaid
graph TB
    REQ["ExecutionRequest<br/>{channel, session_id, content}"]

    subgraph L1["Layer 1 — IngressBinding → Workspace"]
        direction LR
        B1["telegram:user_123 → workspace-A"]
        B2["dingtalk:group_456 → workspace-B"]
        B3["github:repo_789 → workspace-C"]
        B4["* (fallback) → default workspace"]
    end

    subgraph L2["Layer 2 — RouteRule → Task"]
        direction LR
        R1["source=channel:telegram + /报告/ → report-task"]
        R2["source=connector:github + /issue/ → triage-task"]
        R3["(no match) → __default__ pass-through"]
    end

    subgraph WS["Workspace 内 Task"]
        T1["report-task<br/>pattern=reflection<br/>session=rolling"]
        T2["triage-task<br/>pattern=ralphloop<br/>session=persistent"]
        TD["__default__<br/>直接透传"]
    end

    REQ --> L1
    L1 -->|"哪个 Workspace?"| L2
    L2 -->|"哪个 Task?"| WS

    style L1 fill:#e3f2fd,stroke:#1565c0
    style L2 fill:#fff3e0,stroke:#ef6c00
    style WS fill:#e8f5e9,stroke:#388e3c
```

## Task 管道

```mermaid
graph TB
    subgraph TaskDef["TaskRecord — 执行模板"]
        TD["name · enabled · description"]
        TRIGGER["触发<br/>cron_expr · RouteRule"]
        PATTERN["思维模式<br/>pattern: ralphloop / reflection / ..."]
        KNOWLEDGE["领域知识<br/>task_md: Markdown 指令"]
        SESSION["会话策略<br/>session_mode: new / persistent / rolling"]
        EXEC["执行参数<br/>max_steps · context_mode<br/>node_context"]
    end

    subgraph Triggers["5 种触发方式"]
        T1["🖱️ 手动 POST /tasks/{id}/run"]
        T2["⏰ 定时 cron_expr"]
        T3["🔗 Connector RouteRule"]
        T4["💬 Channel 消息匹配"]
        T5["🌐 API 外部调用"]
    end

    subgraph Pipeline["Task → Pattern → Execution"]
        SPEC["to_execution_spec()<br/>→ PatternExecutionSpec"]
        OVERLAY["Pattern Overlay<br/>task_md · bindings · max_steps"]
        PE["PatternExecutor 图遍历"]
    end

    T1 & T2 & T3 & T4 & T5 --> TD
    TD --> SPEC --> OVERLAY --> PE

    style TaskDef fill:#fff3e0,stroke:#ef6c00
    style Triggers fill:#e3f2fd,stroke:#1565c0
    style Pipeline fill:#f3e5f5,stroke:#6a1b9a
```

## Pattern 执行引擎

```mermaid
graph TB
    subgraph Patterns["内置 Pattern"]
        direction TB
        RL["ralphloop<br/>行动 → 评估 → 重试"]
        RF["reflection<br/>起草 → 批评 → 改进"]
        EPE["explore_plan_execute<br/>探索 → 规划 → 执行"]
        PAE["plan_and_execute<br/>规划 → 逐步执行"]
        RS["research<br/>调研 → 综合 → 输出"]
    end

    subgraph Overlay["Task Overlay"]
        TASK_MD["task_md<br/>注入领域知识"]
        BINDINGS["node_context<br/>覆盖节点 prompt"]
        CTX["context_mode<br/>continuous / isolated"]
        MAX["max_steps<br/>执行步数限制"]
    end

    subgraph Execution["节点执行"]
        NODE["SubGraph 节点"]
        LLM["LLM 推理"]
        MTP["MTP python_exec"]
        HITL["HITL ask/approve/review"]
        SKILL["Skill 上下文注入"]
    end

    Patterns --> Overlay --> NODE
    NODE --> LLM
    NODE --> MTP
    NODE --> HITL
    NODE --> SKILL

    style Patterns fill:#f3e5f5,stroke:#6a1b9a
    style Overlay fill:#fff3e0,stroke:#ef6c00
    style Execution fill:#e3f2fd,stroke:#1565c0
```

**Pattern 流程详解**：

```mermaid
flowchart LR
    subgraph ralphloop["ralphloop — 尝试-评估循环"]
        R1["行动"] --> R2["评估"]
        R2 -->|"未通过"| R1
        R2 -->|"通过"| R3["完成"]
    end
```

```mermaid
flowchart LR
    subgraph reflection["reflection — 自我反思"]
        F1["起草"] --> F2["自我批评"]
        F2 -->|"有问题"| F3["改进"] --> F2
        F2 -->|"满意"| F4["完成"]
    end
```

```mermaid
flowchart LR
    subgraph epe["explore → plan → execute"]
        E1["探索"] --> E2["评估就绪"]
        E2 -->|"信息不足"| E1
        E2 -->|"就绪"| E3["规划"]
        E3 --> E4["执行"] --> E5["检查"]
        E5 -->|"未完成"| E4
        E5 -->|"完成"| E6["结果"]
    end
```

| Pattern | 思维模式 | 适用场景 |
|---------|----------|----------|
| `ralphloop` | 尝试 → 评估 → 重试 | 探索性任务，不确定最优路径 |
| `reflection` | 起草 → 批评 → 改进 | 需要质量迭代的输出（报告、代码） |
| `plan_and_execute` | 规划 → 逐步执行 → 验证 | 明确目标的多步骤任务 |
| `explore_plan_execute` | 探索 → 规划 → 执行 | 需要先了解环境再行动 |
| `research` | 调研 → 综合 → 输出 | 信息收集和分析 |

## PPR 人机协作流程

```mermaid
graph TB
    subgraph HITL["HumanInputBridge — 4 种交互模式"]
        Q["question<br/>ask(msg, options)<br/>用户选择"]
        A["approval<br/>request_approval(msg)<br/>approve / reject"]
        P["plan<br/>review_plan(plan)<br/>approve / revise"]
        C["confirm<br/>简单确认继续"]
    end

    subgraph Mechanism["机制"]
        PUB["发布 ClawOutboundEvent<br/>kind=HUMAN_INPUT_REQUEST"]
        FUT["Future 挂起<br/>_pending[channel:session_id]"]
        TRY["try_resolve()<br/>SessionScheduler 拦截回复"]
        RES["Future.set_result()<br/>唤醒 Pattern 节点"]
    end

    subgraph Flow["典型 PPR 流程"]
        F1["Pattern 生成计划"]
        F2["hitl.review_plan()"]
        F3["用户审批"]
        F4["approve → 继续执行"]
        F5["revise → 注入反馈，重新规划"]
    end

    Q & A & P & C --> PUB --> FUT
    TRY --> RES

    F1 --> F2 --> F3
    F3 --> F4
    F3 --> F5 --> F1

    style HITL fill:#fce4ec,stroke:#c62828
    style Mechanism fill:#fff3e0,stroke:#ef6c00
    style Flow fill:#e8f5e9,stroke:#388e3c
```

## 资源管理体系

```mermaid
graph TB
    subgraph Discovery["三层资源发现（高优先级 → 低）"]
        WS["Workspace 本地<br/>.aide/skills/ · .aide/patterns/"]
        GL["全局资源库<br/>ResourceStore (SQLite)"]
        BT["Builtin 默认<br/>resources/*/builtin/"]
    end

    subgraph Loaders["Loader 体系"]
        SL["SkillsLoader<br/>.md + SKILL.md frontmatter"]
        PL["PatternLoader<br/>.yaml / .yml"]
        CL["ConnectorLoader<br/>.py 动态导入"]
        TML["WorkspaceToolManager<br/>MTP namespace"]
    end

    subgraph Catalog["聚合 + 分发"]
        CAT["CatalogBuilder<br/>collect → deduplicate → Catalog"]
        REG["RegistryManager"]
        HTTP["HttpRegistry<br/>ClawHub API"]
        GIT["GitRegistry<br/>Git 仓库"]
    end

    subgraph Activate["运行时激活"]
        ACT["WorkspaceToolManager.activate()<br/>context manager"]
        CTX["设置 WorkspaceContext<br/>MTP Instance · Registry<br/>exec CWD"]
    end

    WS --> SL & PL & CL & TML
    GL --> CAT
    BT --> SL & PL
    SL & PL & CL & TML --> CAT

    REG --> HTTP & GIT
    REG -.->|"search/install"| WS

    CAT --> ACT --> CTX

    style Discovery fill:#e0f2f1,stroke:#00695c
    style Loaders fill:#e3f2fd,stroke:#1565c0
    style Catalog fill:#fff3e0,stroke:#ef6c00
    style Activate fill:#f3e5f5,stroke:#6a1b9a
```

## 记忆管理

```mermaid
graph TB
    subgraph Store["MarkdownMemory 存储"]
        CORE["memory.md<br/>工作区长期事实<br/>(可覆写)"]
        HIST["history.md<br/>时间线事件"]
    end

    subgraph Ops["操作"]
        WRITE["store(key, content, category)"]
        READ["recall(query, limit)<br/>关键词评分 top-N"]
        LT["read/write_long_term()<br/>直接操作 memory.md"]
        APPEND["append_history(entry)<br/>时间戳追加"]
    end

    subgraph Inject["注入 AgentLoop"]
        LOADER["MemoryLoader<br/>min_relevance 过滤<br/>max_entries 截断"]
        PROMPT["→ System Prompt<br/>记忆上下文段"]
    end

    WRITE --> CORE
    READ --> CORE
    LT --> CORE
    APPEND --> HIST
    LOADER --> CORE
    LOADER --> PROMPT

    style Store fill:#e8f5e9,stroke:#388e3c
    style Ops fill:#e3f2fd,stroke:#1565c0
    style Inject fill:#fff3e0,stroke:#ef6c00
```

## Channels 消息通道

```mermaid
graph TB
    subgraph Channels["消息通道 (双向)"]
        TG["Telegram Bot<br/>Polling"]
        DT["DingTalk<br/>Stream SDK"]
        FS["Feishu<br/>Stream SDK"]
        GH["GitHub<br/>Webhook"]
        CL["CLI<br/>prompt_toolkit"]
        AP["API Channel<br/>HTTP"]
    end

    subgraph Inbound["Inbound"]
        IN["用户消息 / 群 @bot<br/>Issue/PR 事件<br/>命令行输入"]
    end

    subgraph Process["处理"]
        GW["ExecutionGateway"]
        AL["AgentLoop → Pattern → LLM"]
    end

    subgraph Outbound["Outbound"]
        OUT["ClawOutboundEvent<br/>→ Channel.send()"]
    end

    IN --> Channels --> GW --> AL --> OUT --> Channels

    style Channels fill:#e3f2fd,stroke:#1565c0
    style Process fill:#fff3e0,stroke:#ef6c00
```

## Connector 事件采集

```mermaid
graph TB
    subgraph Sources["外部事件源"]
        S1["GitHub Issues"]
        S2["Email"]
        S3["Custom API"]
        S4["RSS"]
    end

    subgraph Pipeline["ConnectorManager 管道"]
        FETCH["BaseConnector.fetch()<br/>拉取事件列表"]
        HOOK_B["BEFORE hook 分发"]
        DEDUP["filter_new_events()<br/>游标去重"]
        JOB["ConnectorJobExecutor<br/>sequential / parallel"]
        HOOK_A["AFTER hook 分发"]
    end

    subgraph Output["输出"]
        GW["→ ExecutionGateway.deliver()"]
        STORE["ConnectorStore 持久化"]
        CURSOR["游标更新 (SUCCESS/ERROR)"]
        MD["sessions/{connector}/{date}/"]
    end

    Sources --> FETCH --> HOOK_B --> DEDUP --> JOB --> HOOK_A
    JOB --> GW
    JOB --> STORE & CURSOR & MD

    style Sources fill:#e8f5e9,stroke:#388e3c
    style Pipeline fill:#e3f2fd,stroke:#1565c0
    style Output fill:#f3e5f5,stroke:#6a1b9a
```

## 执行观测

```mermaid
graph LR
    subgraph Source["事件源"]
        AL["AgentLoop"]
        PE["PatternExecutor"]
        MTP["MTP Tools"]
    end

    subgraph Bus["ContextAwareEventBus"]
        PUB["publish(event)"]
        SNAP["捕获 RequestContext 快照"]
        META["注入 task_id · workspace"]
    end

    subgraph Record["WorkspaceRecorder"]
        SUB["subscribe all events"]
        WRITE["write AgentEventRecord"]
        DB["workspace.db (SQLite)<br/>SessionRecord + AgentEventRecord"]
    end

    subgraph Hooks["HookDispatcher"]
        BEF["BEFORE_*<br/>顺序 · 可阻止/修改"]
        AFT["AFTER_*<br/>并行 · 仅观测"]
    end

    Source --> PUB --> SNAP --> META --> SUB --> WRITE --> DB
    Source -.-> BEF & AFT

    style Bus fill:#fff3e0,stroke:#ef6c00
    style Record fill:#f3e5f5,stroke:#6a1b9a
    style Hooks fill:#fafafa,stroke:#616161
```

## Teams 多 Agent 协作

```mermaid
graph TB
    subgraph Team["TeamManager"]
        TI["TeamInfo<br/>name · members[]"]
        PS["ProfileStore<br/>workspace 注册<br/>role · services[]"]
        PJ["ProjectStore<br/>共享上下文<br/>leader · log[]"]
    end

    WS1["workspace-scanner"] -.->|"register(role=scanner)"| PS
    WS2["workspace-analyzer"] -.->|"register(role=analyzer)"| PS
    PS -.->|"discover(role=scanner)"| WS1

    WS1 -->|"workspace_send()"| GW["ExecutionGateway"] --> WS2
    PJ -.->|"add_log_entry()"| LOG["协作日志"]

    style Team fill:#e0f2f1,stroke:#00695c
```

## 数据持久化

```mermaid
graph TB
    subgraph Global["全局 SQLite (intent.db)"]
        D1["TaskRecord — 任务模板"]
        D2["RouteRule — 路由规则"]
        D3["CronJob — 定时任务"]
        D4["WorkspaceRecord — 工作空间元数据"]
        D5["ResourceRecord — 全局资源索引"]
        D6["IngressBinding — 入口绑定"]
    end

    subgraph PerWS["Workspace SQLite (workspace.db)"]
        W1["SessionRecord — 会话元数据"]
        W2["AgentEventRecord — 执行事件追踪"]
    end

    subgraph Files["文件存储"]
        F1["sessions/{id}.jsonl — 消息历史"]
        F2["memory.md — 工作区记忆"]
        F3["history.md — 历史时间线"]
        F4["sessions/{connector}/{date}/ — Connector 输出"]
    end

    subgraph Config[".aide/ 目录"]
        C1["skills/ — Skill .md 文件"]
        C2["patterns/ — Pattern .yaml 文件"]
        C3["connectors/ — Connector .py 插件"]
        C4["tools/infra.yaml — MTP 注册"]
        C5["AGENTS.md — 身份与指令"]
    end

    style Global fill:#f3e5f5,stroke:#6a1b9a
    style PerWS fill:#fce4ec,stroke:#c62828
    style Files fill:#e3f2fd,stroke:#1565c0
    style Config fill:#e8f5e9,stroke:#388e3c
```

## Workspace 生命周期

```mermaid
stateDiagram-v2
    [*] --> Created: aide workspace create
    Created --> Attached: aide workspace attach
    Attached --> Started: ensure_started()

    state Started {
        [*] --> Idle
        Idle --> Executing: ExecutionRequest
        Executing --> WaitHITL: HITL 请求
        WaitHITL --> Executing: 用户回复
        Executing --> Idle: 完成
    }

    Started --> Stopped: stop
    Stopped --> Started: restart
    Stopped --> [*]: delete
```

## 部署拓扑

```mermaid
graph TB
    subgraph Client["客户端"]
        CLI["aide CLI"]
        TG["Telegram"]
        DT["DingTalk"]
        FS["Feishu"]
        GH["GitHub"]
        WEB["HTTP Client"]
    end

    subgraph Server["aide Gateway"]
        FAST["FastAPI"]
        SCHED["CronScheduler"]
        WM["WorkspaceManager"]

        subgraph WS1["Workspace A"]
            AL1["AgentLoop"]
            MTP1["MTP (Local)"]
        end

        subgraph WS2["Workspace B"]
            AL2["AgentLoop"]
            MTP2["MTP (Docker Sandbox)"]
        end
    end

    subgraph External["外部服务"]
        OAI["OpenAI API"]
        ANT["Anthropic API"]
        DOCK["Docker Engine"]
        HUB["ClawHub Registry"]
    end

    CLI & TG & DT & FS & GH & WEB --> FAST

    FAST --> WM
    SCHED --> WM
    WM --> WS1 & WS2

    AL1 --> OAI
    AL2 --> ANT
    MTP2 --> DOCK
    WM -.-> HUB

    style Client fill:#e8f5e9,stroke:#388e3c
    style Server fill:#fff3e0,stroke:#ef6c00
    style External fill:#fce4ec,stroke:#c62828
```

---

## 模块清单

```
intent_claw/
├── agent/          # AgentLoop 执行引擎 · 事件桥接 · 上下文管理
├── channels/       # CLI · API · Telegram · DingTalk · Feishu · GitHub · Webhook
├── connector/      # BaseConnector · ConnectorManager · Job 执行 · 游标去重
├── context.py      # RequestContext + ContextAwareEventBus (ContextVar)
├── cron/           # CronJob 持久化 · CronStore
├── gateway/        # FastAPI 应用工厂 · 依赖注入 · REST API 路由
├── hitl.py         # HumanInputBridge — Future 驱动的 PPR 人机协作
├── hooks/          # HookDispatcher · BEFORE/AFTER 生命周期钩子
├── ingress/        # ExecutionGateway (L1) · ChannelManager · Binding 缓存
├── lib/            # 公共工具库
├── memory/         # MarkdownMemory · MemoryLoader
├── models/         # Task · Execution · Session · Workspace · HITL · Route · ...
├── paths.py        # 资源路径常量
├── patterns/       # PatternLoader · PatternExecutor · builtin 图定义
├── protocols.py    # ResourceDiscoverer · SessionSchedulerPort · AgentLoopPort
├── recorder.py     # WorkspaceRecorder — EventBus → SQLite 追踪
├── registry/       # RegistryManager · HttpRegistry · GitRegistry
├── route/          # TaskRouter (L2) · RouteRule · RouteStore
├── sandbox/        # Docker 隔离执行 · 自定义镜像构建
├── scheduler.py    # SessionScheduler — per-session 锁 · Task 解析 · HITL 拦截
├── session/        # SessionManager (JSONL) · session identity 解析
├── skills/         # SkillsLoader — builtin + workspace .md 发现
├── store.py        # 全局 SQLite · WorkspaceRecord · ResourceRecord
├── task/           # TaskStore · TaskManager · Task CRUD
├── teams/          # TeamManager · ProfileStore · ProjectStore
├── tool_manager.py # WorkspaceToolManager — MTP namespace · activate()
└── workspace/      # WorkspaceManager · CatalogBuilder · ResourceStore
```

## 路径速查表

| 使用者 | 入口 | 路径 | 能力 |
|--------|------|------|------|
| 终端用户 | Telegram / DingTalk / Feishu | Channel → Gateway → L1 → L2 → Task → Pattern → LLM | 自然语言对话，AI 执行任务，结果回复到聊天 |
| 开发者 | `aide chat` | CLI → Gateway → AgentLoop | 本地交互式 AI 对话 |
| 开发者 | `aide run` | CLI → Pattern 直接执行 | 指定 pattern + 输入执行 |
| 管理员 | REST API | HTTP → WorkspaceManager / TaskManager | Workspace CRUD · Task CRUD · Route 配置 |
| 外部系统 | GitHub Webhook | Channel → L1 → L2 → Task | Issue/PR 自动处理 |
| 外部系统 | Connector | ConnectorManager → Gateway → Task | 批量事件采集 + 处理 |
| 定时调度 | Cron | CronScheduler → Gateway → Task | 定时巡检、自动报告 |
| AI Agent | AgentLoop 内部 | MTP Tools + HITL | 文件读写、任务管理、人机协作 |
| 多 Agent | workspace_send() | Gateway.deliver(workspace=target) | 跨 workspace 协作 |

