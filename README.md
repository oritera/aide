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

## 工作原理

`aide` 只做四件彼此解耦的事：**接进来跑（`intent-claw`）**、**按图执行（`intent-core`）**、**按目标差值驱动（`intent-lang`）**、**在 Python 里高效调工具（`MTP`）**；具体业务知识（如渗透测试）则通过 `profiles/` 挂载上去。

```mermaid
flowchart TB
    PROF["场景配置 · profiles/pentest\n领域任务 · 技能 · 工具 · 容器镜像"] -. "按需装配" .-> CLAW
    CLAW["编排层 · intent-claw\n多工作区 · 会话 · 通道 · 人工审批 · 远程 Worker"]
    CLAW --> CORE["图执行 · intent-core (APG)\nYAML 定义节点 + 自然语言条件边"]
    CLAW --> LANG["意图逻辑 · intent-lang\n用 目标 - 现状 驱动循环"]
    CORE --> MTP["工具运行时 · MTP\n持久化 Python 环境统一编排工具"]
    LANG --> CORE
```

### APG（[`src/intent_core/`](./src/intent_core/)）— 有约束、又有判断力的执行图

纯自由对话的 Agent 容易跑偏，写死代码又过于僵硬。APG 用 YAML 画出「理解意图 → 执行动作 → 评估进展 → 输出结果」的流程，**跳转条件用自然语言写**，让模型在框架内自主判断下一步，关键节点还可以暂停等待人工确认：

```mermaid
flowchart LR
    A(["收到任务"]) --> B["理解意图\nIntention"]
    B --> C["执行动作\nAction + 工具"]
    C --> D{"评估进展\n自然语言条件判断"}
    D -- "未达标 / 继续尝试" --> C
    D -. "需要确认" .-> H(["人工介入"])
    H -. "反馈恢复" .-> D
    D -- "目标达成" --> E(["输出结果\nResult"])
```

底层可自由切换 PydanticAI / Claude Code / Codex / OpenCode 等执行器，详见 [`apg-design.md`](./docs/intent-core/apg-design.md) 与 [`apg-supervisor-fsm.md`](./docs/intent-core/apg-supervisor-fsm.md)。

### Intent Logic（[`src/intent_lang/`](./src/intent_lang/)）— 连图都不写，用「差值」驱动

`aide` 中最具探索性的实验：不预先画流程图，只表达两件事——**世界现在是什么（`State` 事实集合）**、**想要达成什么（`goal`）**。只要 `goal - state` 不为空，就不断施加 `Intent` 补齐缺失的事实，直到全部满足：

```mermaid
flowchart LR
    G["目标事实 goal"] --> D{"计算缺失\ngoal - state"}
    S["当前事实 state"] --> D
    D -- "还有缺失" --> I["施加 Intent\n产出新事实"]
    I --> S
    D -- "全部满足" --> OK(["完成"])
```

```python
from intent_lang import Intent, State

goal  = State(intent="写一篇关于 AI 的报告，需要收集资料、分析数据、撰写正文")
state = State()

while (goal - state).facts:          # 只要还缺事实，就继续推进
    target = sorted((goal - state).facts)[0]
    state  = Intent(intent=f"完成子任务: {target}")(state)
```

串行（`*`）、并行（`|`）、差值（`-`）、分支（`%`）、回滚（`~`）均直接映射为 Python 运算符，完整形式化推导见 [`intent-logic.md`](./docs/intent-lang/intent-logic.md) 与 [`guide.md`](./docs/intent-lang/guide.md)。

### MTP（[oritera/meta-tooling-protocol](https://github.com/oritera/meta-tooling-protocol) · [`src/mtp/`](./src/mtp)）— 用 Python 替代「乒乓式」工具调用

传统工具调用每执行一步都要和模型往返一次，既慢又费上下文。MTP 给模型一个**持久化 Python 运行时**，把各类 API 和本地工具变成可直接编写的 Python 函数——模型一次写完循环、过滤和并发逻辑，只把精简结果带回对话：

```mermaid
flowchart LR
    M["模型单轮输出\n一段 Python 编排代码"] --> P["MTP 持久化 Python 环境\n保留变量 · 循环 · 并发调工具"]
    P -- "返回精简结果" --> M
```

### 编排层（[`src/intent_claw/`](./src/intent_claw/)）— 让 Agent 常驻、可协同、可扩展

负责把上面的执行能力跑成真正的工程系统：
- **多入口接入**：命令行、HTTP/SSE/AOP 接口、GitHub、钉钉、Webhook、定时任务统一进入同一条执行链。
- **工作区隔离**：每个项目独立管理记忆、技能与持久化会话，互不污染。
- **分布式 Worker**：支持本地直跑，也支持把任务派发到隔离容器或远程机器（如 `profiles/pentest` 的 Kali Worker）。

完整设计文档见 [`docs/intent-claw/README.md`](./docs/intent-claw/README.md) 与 [`docs/README.md`](./docs/README.md)。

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
