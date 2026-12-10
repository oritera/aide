<div align="center">

# aide

### General-Purpose Agent Runtime for Goal-Driven Execution

<p>
  <a href="https://zc.tencent.com/hackathon" target="_blank" rel="noopener noreferrer">
    <img src="./README/badge.png" alt="Tencent Security Testing / aide-for-pentest" height="55" />
  </a>
  &nbsp;&nbsp;&nbsp;&nbsp;
  <a href="https://www.chainreactors.ai" target="_blank" rel="noopener noreferrer">
    <img src="./README/chainreactors.png" alt="ChainReactors" height="45" />
  </a>
</p>

<p>
  <strong>For Future 战队 / TCH2（TCH 腾讯云黑客松第二届智能渗透挑战赛）/ 线上第 7 名，50/54 解题率</strong>
</p>

</div>

## Intro

**当前的 `aide` 更接近通用 Agent Runtime 的设计。**

它将**通用执行内核**与**领域场景适配**彻底解耦：核心层提供声明式执行图（APG）、多执行器调度、持久化工具运行时（MTP）以及类 Claw 的 Workspace / Session / HITL / Channel 编排；具体业务能力则以 `profiles/<domain>` 场景 Profile（overlay）的方式按需装配，而不是把特定领域的逻辑写死在运行时里。

> **通用 Agent 运行时 + 场景 Profile = 可迁移的智能渗透系统（以及任意领域 Agent 系统）。**

## 背景与场景落地

上一届比赛中，方案在 [tinyctfer](https://github.com/chainreactors/tinyctfer)：用轻量的工程约束验证 Agent 解题流程。

这一届比赛分裂出两条路线：

- [Cairn](https://github.com/oritera/Cairn)：面向渗透测试本质的智能渗透系统。
- `aide`：从通用 Agent 运行时出发，通过场景 Profile（overlay）适配 pentest/CTF 工作流。

此前公开的 `aide-for-pentest` 是第二条路线的场景骨架；现在 `aide` core/runtime 已正式开源，原 `aide-for-pentest` 的全部场景适配内容完整保留在 [`profiles/pentest`](./profiles/pentest/README.md) 中：

1. 基于 Kali 的 Docker worker（[`profiles/pentest/Dockerfile.worker`](./profiles/pentest/Dockerfile.worker)），内置常用安全工具。
2. `nuclei-templates` 与 `nuclei_templates` 工具，用于检索 nuclei 模板。
3. `ctf-ops` skill，负责回连策略、模板入口、工具速查和共享状态协议。
4. CTF task/pattern 组合：coordinator + ant/explorer/ralph 三类 worker。

**参考文章**：
- [Less Than Nothing - 从本质的本质出发，AI攻防的另一条路](https://mp.weixin.qq.com/s/ebtZwdySLTKmv4oDfQuwGQ)
- [TCH智能渗透赛: 你的下一个渗透 AI 为什么一定要是渗透 AI？](https://mp.weixin.qq.com/s/OwCNu9TNXerMEXpnZDnnRQ)

---

## Architecture & Core Modules

```mermaid
flowchart TB
    subgraph Entry["Entry & Domain Profiles"]
        CLI["aide CLI / HTTP & AOP Gateway"]
        PROF["profiles/pentest (Domain Profile / Overlay)"]
    end

    subgraph Claw["intent-claw (Orchestration Layer)"]
        GW["ExecutionGateway · Workspaces · Sessions · Tasks · Channels · HITL · Cron"]
    end

    subgraph Runtime["Execution Engines"]
        CORE["intent-core (APG Graph & Supervisor FSM)"]
        LANG["intent-lang (Intent Logic DSL)"]
    end

    subgraph Tools["Tooling Runtime"]
        MTP["MTP · Meta Tooling Protocol (Persistent Python Runtime)"]
    end

    CLI --> GW
    PROF -. "patterns · skills · tasks · tools" .-> GW
    GW --> CORE
    GW --> LANG
    CORE --> MTP
    LANG --> CORE
```

### 1. `intent-core` — APG（Agent Pattern Graph）与 Supervisor FSM

源码：[`src/intent_core/`](./src/intent_core/) · 文档：[`apg-design.md`](./docs/intent-core/apg-design.md) · [`apg-supervisor-fsm.md`](./docs/intent-core/apg-supervisor-fsm.md) · [`event-system.md`](./docs/intent-core/event-system.md)

APG 用 YAML 声明**状态节点**与**自然语言边条件**，运行时不把流程写死在代码里，而是由固定的 4 节点 **Supervisor FSM** 逐步解释执行，并统一适配多种底层 Executor（PydanticAI / Claude Code SDK / Codex / OpenCode / AIScan）：

```mermaid
flowchart LR
    IN(["User Intent / Input"]) --> INIT["Intention Node\nParse & Frame Goal"]
    INIT --> ACT["Action Node\nExecutor + MTP Tools"]
    ACT --> EVAL{"Evaluation Node\nNL Edge Routing"}
    EVAL -- "retry / next step" --> ACT
    EVAL -. "checkpoint pause" .-> HITL(["HITL Review / Resume"])
    HITL -. "human feedback" .-> EVAL
    EVAL -- "goal satisfied" --> RES(["Result Node\nStructured Output"])
```

- **4 类语义节点**：`intention`（意图解析）、`action`（工具与动作执行）、`evaluation`（条件评估与分支决策）、`result`（结果汇总）。
- **天然支持暂停与恢复**：任何节点均可提交 Checkpoint 挂起执行，由人工或外环审批后原地恢复。

### 2. `intent-claw` — 类 Claw 编排与统一执行链

源码：[`src/intent_claw/`](./src/intent_claw/) · 文档：[`docs/intent-claw/README.md`](./docs/intent-claw/README.md) · [`gateway-api.md`](./docs/intent-claw/gateway-api.md) · [`docs/aop.md`](./docs/aop.md)

面向长周期运行的多工作区编排底座，将外部事件统一收口到单条执行链路中：

```mermaid
flowchart LR
    SRC["CLI · GitHub · DingTalk · Webhook · Cron"] --> EG["ExecutionGateway"]
    EG --> WS["Workspace Isolation\nSkills · Memory · Hooks"]
    WS --> LOOP["AgentLoop & Session Store"]
    LOOP --> EXEC["Local / Remote Worker"]
    EXEC -. "AOP / SSE / WS Events" .-> SRC
```

- **Workspace & Session**：隔离配置、记忆与持久化会话索引（[`concepts.md`](./docs/intent-claw/concepts.md)、[`workspace-lifecycle.md`](./docs/intent-claw/workspace-lifecycle.md)）。
- **Gateway & Worker**：支持 HTTP / SSE / AOP WebSocket 协议与分布式 Worker 注册调度（[`scheduling.md`](./docs/intent-claw/scheduling.md)、[`hitl-bridge.md`](./docs/intent-claw/hitl-bridge.md)）。

### 3. `MTP` — Meta Tooling Protocol

独立仓库：[oritera/meta-tooling-protocol](https://github.com/oritera/meta-tooling-protocol) · Submodule：[`src/mtp/`](./src/mtp)

MTP 用**持久化 Python 运行时**替代传统的单次 JSON-RPC 工具调用，将 OpenAPI / gRPC / 本地工具统一暴露为可组合、可循环、可保留中间状态的 Python API：

```mermaid
flowchart LR
    AGENT["Agent (Single Turn)"] -- "Python orchestration code" --> PY["MTP Persistent Python Runtime\nShared State · Loops · Concurrency"]
    PY --> T1["OpenAPI / gRPC SDKs"]
    PY --> T2["Local & Domain Tools"]
    PY -- "Compact structured result" --> AGENT
```

### 4. `intent-lang` & Intent Logic — 意图逻辑形式化 DSL

源码：[`src/intent_lang/`](./src/intent_lang/) · 形式化推导：[`intent-logic.md`](./docs/intent-lang/intent-logic.md) · 使用指南：[`guide.md`](./docs/intent-lang/guide.md)

`intent-lang` 是 `aide` 最具探索性的部分——APG 的**无图形式（Graph-free）**。它仅用两个原语描述并驱动 Agent 执行：**`State (ϕ)`**（世界状态的事实集合）与 **`Intent (∇)`**（推动事实产生的力）：

```mermaid
flowchart LR
    GOAL["Target State (phi_target)"] --> DIFF["Deficiency: Delta = phi_target - phi"]
    CUR["Current State (phi)"] --> DIFF
    DIFF -- "Delta != empty" --> FORCE["Apply Intent: nabla(phi)"]
    FORCE -- "new facts -> phi'" --> CUR
    DIFF -- "Delta == empty" --> DONE(["Goal Satisfied"])
```

**Intent 六大代数定律（Python 运算符直映）**：

| 运算符 | 符号 | 定律 | 语义 |
|--------|------|------|------|
| `()` | `∇(ϕ)` | 满足律（Satisfaction） | 施加力返回新状态；目标事实已满足则幂等跳过 |
| `*` | `∇_B * ∇_A` | 传递律（Transitivity） | 串行组合，前一个输出状态作为下一个输入 |
| `\|` | `∇_A \| ∇_B` | 合成律（Composition） | 并行组合，合并两分支产生的事实增量 |
| `-` | `ϕ_target - ϕ` / `∇ - ϕ` | 匮乏律（Deficiency） | 计算缺失事实 / 残余力，驱动目标循环 |
| `%` | `∇_cond % (∇_T, ∇_F)` | 分支律（Branching） | 基于评估结果动态选择执行分支 |
| `~` | `~∇` | 逆行律（Inversion） | 生成回滚 Intent，撤销原操作效果 |

```python
from intent_lang import Intent, State

goal  = State(intent="写一篇关于 AI 的报告，需要收集资料、分析数据、撰写正文")
state = State()

while (goal - state).facts:          # 匮乏 Δ = ϕ_target - ϕ ≠ ∅
    target = sorted((goal - state).facts)[0]
    state  = Intent(intent=f"完成子任务: {target}")(state)
```

---

## Quick Start

```bash
# 1. 克隆并安装（需要 Python 3.11+ 与 uv）
git clone --recursive https://github.com/oritera/aide.git
cd aide
make install && source .venv/bin/activate   # Windows 请使用 .\install.ps1

# 2. 配置模型（或使用 aide.yaml）
export AIDE_PROVIDER=openai AIDE_MODEL=gpt-4o AIDE_API_KEY=<your-api-key>

# 3. 开始使用
aide chat -m "Explain Python's GIL mechanism"                    # 单次 / 交互对话
aide pattern run resources/patterns/ralphloop.yaml "hello"       # 运行 APG Pattern
aide gateway --port 8000                                         # 启动 Gateway 服务
```

详细安装（Windows / Docker / IOA CLI / `intent-lang`）与完整命令文档请见：
- **[Quick Start 完整指南](./docs/getting-started/quickstart.md)**
- **[CLI 参考手册](./docs/aide/cli-reference.md)**
- **[文档总索引](./docs/README.md)**
- **[Pentest 场景部署指南](./profiles/pentest/README.md)**

---

## Project Structure

```
aide/                     # CLI (typer-based)
src/
  intent_config/          # Layered configuration manager
  intent_core/            # APG runtime, Supervisor FSM, executors, EventBus
  intent_claw/            # Claw-like orchestration: workspaces, sessions, channels, HITL
  intent_lang/            # [Experimental] Intent Logic Python DSL (State / Intent / 6 laws)
  mtp/                    # Meta Tooling Protocol (submodule -> oritera/meta-tooling-protocol)
profiles/
  pentest/                # Pentest/CTF domain profile (formerly aide-for-pentest)
resources/                # Built-in patterns, prompts, skills, tasks, tools
docs/                     # Architecture, APG, intent-claw & intent-lang docs
tests/                    # Unit, integration & worker test suite
```

## Contributing

```bash
uv pip install --python .venv/bin/python -e ".[dev]"
pytest
```

## License

TBD
