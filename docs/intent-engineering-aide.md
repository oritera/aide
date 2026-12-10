# Intent Engineering：AI 自动化渗透的设计理念与架构

> For Future 战队 — 第二届腾讯云黑客松·智能渗透挑战赛

---

## 背景

第二届腾讯云黑客松智能渗透挑战赛，610 支战队构建以大语言模型为核心的智能体，在隔离的云端靶场中依次突破四大赛区挑战。赛事考验智能体在信息收集、漏洞研判、攻击规划与权限维持等维度的自主决策能力。

我们（For Future）没有选择为比赛定制一个解题脚本，而是构建了一个**通用的 Agent 运行时** — aide。它的设计目标是：用同一套架构驱动从 CTF 到 SRC 到真实渗透的任意安全场景。比赛是验证场，不是终点。

本文从设计理念出发，介绍 aide 的三大工程理念、架构设计，以及如何用 aide 组装一个 CTF Workspace。

---

## 不按套路出牌

### 因为意外的消融实验

比赛第一天，我们因为 LLM 配置的各种问题（API 没通、executor 报错、环境变量顺序错了……一堆狗血），被迫退回到最原始的方案 — 纯 Claude Code。没有 workspace，没有 pattern，没有 memory，就是开个会话把题目丢进去让模型硬刚。

**第一天结束，我们排名 42。**

第二天 aide 真正跑起来了。每道题一个 workspace，配上合适的 pattern（ant_colony / ralphloop / explorer）和领域引导，仅此而已。然后 — 两个多小时，顶着一血早就被别人拿走的系数劣势，我们打到了**第 4 名**。

这不是段子，是一次干净得不讲道理的消融实验：**同一批题、同一批人、同一个底层模型，差别只在有没有 aide 这层 harness。** 第一天我们只给了模型 Intent（"把题打下来"），第二天我们把 Environment 和 Harness 都补齐了 — 42 → 4 的斜率，就是这两个维度的贡献率。

"Model is commodity, Harness is the moat" 这句话，我们用惨痛的第一天自己验证了一遍。

### 技术选型：几乎什么都没用

顺便交代一下我们的技术选型，因为它比这个对照实验还要离谱一点。

**我们用了 Claude Code 和 Codex，但几乎没用它们给的任何东西。**

没有 skill。一个都没用。不是我们清高，是发现这些 skill 就像买手机预装的软件 — 看着功能丰富，卸载后手机反而更快了。

没有原生 tool。Claude Code 给你 `bash`/`read`/`write`，Codex 给你 shell 和文件操作。我们全部没用。取而代之的是我们自己造了一套工具协议 — MTP（Meta Tooling Protocol）。核心思路：给 Agent 一个持久的 Python 运行时，变量留在内存里，工具动态注册、按需加载。不是"调一个命令拿一个结果"，而是"开一个环境，住进去"。

**这相当于什么？** 相当于别人用 Claude Code 是开房车旅行 — 车里什么都有，按说明书用就行。我们是把发动机拆了，装到自己造的底盘上。第一天发动机没装回去的时候，这车开起来确实还不如原厂货（参见：42 名）；装好之后，它不仅能跑，还能 solo HackTheBox Hard，还能两小时从 42 冲进前 4。*

> *是的，我们没有为这个比赛写一行特定逻辑。aide 在比赛之前就已经能独立完成 HTB Hard 级别的靶机，第二天的逆袭对它只是日常热身。

为什么要这么折腾？因为我们的目标从来不是赢一场比赛，而是构建一个**通用的 Agent 运行时**。架构正确，CTF 只是最简单的验证场景 — 第二天证明了这点；架构不正确，为 CTF 定制再多逻辑也只是空中楼阁 — 第一天也以反面教材的形式证明了这点。

接下来，讲这个架构背后的设计理念。

---

## 一、三大工程理念

2026 年，AI Agent 工程从"怎么调模型"转向三个更本质的问题。业界已分别提出 [Harness Engineering](https://openai.com/index/harness-engineering/)（OpenAI）和 [Environment Engineering](https://www.epsilla.com/blogs/the-end-of-harness-engineering-enterprise-environment-agents) — 但各自只解决一个维度。**Intent Engineering 是这三者的统一框架。**

| 工程理念 | aide 中的实体 | 核心问题 | 控制论角色 |
|----------|-------------|---------|-----------|
| **Intent Engineering** | Intent | 人类想要什么 | 参考信号 |
| **Environment Engineering** | Workspace | Agent 在哪里存在和工作 | 状态空间 |
| **Harness Engineering** | Pattern | Agent 如何思考、反馈、改进 | 控制律 + 反馈回路 |

![Intent Engineering — Three Pillars](asset/diagram-1-three-engineering.png)

### 1.1 Harness Engineering：Agent = Model + Harness

Mitchell Hashimoto 的公式：**模型是商品，Harness 是护城河。**

[Martin Fowler 团队](https://martinfowler.com/articles/harness-engineering.html)将 Harness 分解为：
- **Guides**（前馈控制）— 行动前引导 Agent
- **Sensors**（反馈控制）— 行动后帮 Agent 自我纠正

OpenAI 用 Codex 五个月生成百万行代码验证了这个理念。最重要的发现：早期进展慢不是模型不行，而是**环境欠设计**。

### 1.2 Environment Engineering：Agent 的存在空间

Harness 解决了"如何自我纠正"，没解决"在哪里工作"。

Environment Engineering 主张为 Agent 构造 agent-friendly 的工作环境 — 不只是给个沙箱，而是设计 Agent 能感知、能操作、能记忆的完整存在空间。"push context into the repo" 本质就是 Environment Engineering。

### 1.3 Intent Engineering：统一框架

仅有 Harness + Environment 仍不够。AI 把人从 coding 中解放，人却被 Plan/Review 淹没 — **生产力变了，但人机交互模式没跟上。**

Intent Engineering 回答最根本的问题：**人类如何表达意图，以及这个意图如何驱动 Agent 的一切行为。**

核心观察：**Agent Pattern 决定人机交互模式。** 我们只定义 Agent 怎么想（Pattern），不约束怎么做，行为模式自然派生出最简洁的交互形态。

| Pattern | Agent 怎么想 | 人类做什么 |
|---------|-------------|-----------|
| ralphloop | 行动 → 评估 → 重试 | 给目标，等结果 |
| EPE | 探索 → 规划 → 执行 | 审批 Plan |
| 蚁群 | 信息素跟随 / 随机探索 | 启动蚂蚁，收割结果 |
| craftloop | 执行 → 反思 → 积累 | 查看进化 |

**Pattern ≠ Workflow。** Workflow 边条件是布尔表达式，Pattern 边条件是自然语言。AI 既是执行者也是路由器。

![Evolution — From Constraint to Trust](asset/diagram-4-evolution.png)

### 1.4 控制论统一

这里得先放个免责声明。我桌上堆了几十台设备，但只有两本书 — 一本《控制论》，一本《视差之见》。它们的共同点是：我都没太看懂，或者说，只看懂了皮毛。

三大工程在控制论中自然统一：

![Control Theory Architecture — Supervisor FSM](asset/diagram-2-fsm-control.png)

- **Intent Eng. = 参考信号** — "渗透这个网站，找到 flag"
- **Environment Eng. = 状态空间** — 可观测性（Memory）+ 可控性（Tool/Skill）
- **Harness Eng. = 控制律 + 反馈** — Action 推进状态，Evaluation 校正偏差

**Information 驱动 Action，Feedback 驱动 Evaluation。** 不同 Pattern 对应不同控制策略：
- ralphloop = 负反馈（温控器，偏差则重试）
- 蚁群 = 正反馈（信息素放大 + 蒸发防失控）
- craftloop = 自适应（修改控制律本身）

**三维正交，缺一不收敛。**

---

## 二、aide 架构

![aide Three-Layer Architecture](asset/diagram-3-architecture.png)

### 2.1 三层领域隔离

| 层 | 包 | 对应工程 | 领域知识 |
|----|-----|---------|---------|
| **Core** | `intent_core` | Harness Eng. | 零 — Pattern 执行引擎 |
| **Claw** | `intent_claw` | Environment Eng. | 零 — Workspace 管理 |
| **Tools** | `resources/tools/` | 领域实例化 | 全部 — CTF flag 提取、渗透策略 |

**零领域知识原则**：Core 和 Claw 不知道渗透测试是什么。安全知识全部通过 Tools 注入。换掉 Tools 层，同一运行时驱动代码审计或 SRC 挖掘。

### 2.2 Pattern：领域无关的行为状态机

**Pattern 是我们提出的核心概念。它是基于 FSM 的、领域无关的 Agent 行为模式，通过 Task 与具体领域绑定。**

Pattern 由四种节点类型构成一个状态机：

- **Intention** — 意图解析。解析用户输入，提取结构化目标。只有一个，是 FSM 入口
- **Action** — 执行推进。调用工具、执行核心逻辑，推进系统状态
- **Evaluation** — 审批与路由。处理 checkpoint、HITL 审批、AI 自审，以及流程控制（决定走哪条边）
- **Result** — 交付标准。定义什么算"完成"，返回最终输出

**这不是四个节点的线性流水线。** 它是一个真正的状态机，核心设计是：

> **RunNode 完成后自动进入 EvalNode — 不需要显式声明。**

![Pattern FSM Architecture](asset/diagram-6-pattern-fsm.png)

**两层正交设计**：

| 层面 | 定义者 | 内容 |
|------|--------|------|
| **APG 节点**（上层） | 用户在 YAML 中声明 | 思维步骤 — "探索环境"、"制定计划"、"执行攻击" |
| **Supervisor FSM**（下层） | 框架固定 | 执行机器 — IntentNode / RunNode / EvalNode / EndNode |

用户定义的每个 action 节点在执行时被 Supervisor 的 RunNode 承载，执行完毕后**自动**进入 EvalNode。EvalNode 读取该节点的出边条件（自然语言），通过 AI 决策路由到下一个节点。这意味着：

- **用户只需定义思维步骤和边条件**，不需要操心执行机制
- **Eval 是隐式的** — 每个 Action 之后自动发生，Pattern YAML 中无需显式写 evaluation 节点（写了也行，会被当作 action 执行后同样经过 EvalNode 路由）
- **HITL 是 EvalNode 的一个模式**，不是单独的节点。EvalNode 检查是否有 checkpoint，决定走 `autoapprove`（AI 自审）还是 `hitl`（暂停等人）

**EvalNode 的路由决策流程**：

```
Action 执行完毕
    ↓ 自动
EvalNode
    ├─ 读取 pending checkpoints（如果 Action 提交了 plan/review）
    ├─ 检查审批模式：autoapprove? hitl?
    │   ├─ hitl + 有 checkpoint + 无人类回复 → 暂停，等待 HITL
    │   └─ autoapprove / 有人类回复 → AI 评估
    ├─ AI 调用 eval_decision 工具选择路由
    │   ├─ route → action node → RunNode（继续执行）
    │   └─ route → result node → EndNode（交付）
    └─ 将 reasoning 注入下一节点的 dialectics 上下文
```

以 ralphloop 为例 — Pattern YAML 只需定义四个思维步骤：

```yaml
name: ralphloop
nodes:
- id: start
  type: intention
  prompt: Understand the objective and start.
  edge: [{to: run_action, condition: start loop}]
- id: run_action
  type: action
  prompt: Execute one attempt.
  edge:
  - {to: finish, condition: evaluation passed}
  - {to: run_action, condition: evaluation failed}
- id: finish
  type: result
  prompt: Return the final output.
```

注意：这里没有显式的 evaluation 节点。`run_action` 执行后自动进入 EvalNode，EvalNode 根据两条出边的自然语言条件（"evaluation passed" / "evaluation failed"）决定路由。**边条件是自然语言 — AI 既是执行者也是路由器。**

**Pattern 是领域无关的。** ant_colony.yaml 写的是"你是一只蚂蚁"、"80% 跟随最强路径"，没有一个安全术语。领域知识通过 Task 的 Overlay 注入（task_md + node_context）。同一个 Pattern 驱动渗透测试、代码审计或漏洞挖掘 — 零修改。

### 2.3 Pattern 的表达力：行为模式的快速构建

我们用蚁群和黏菌做隐喻。但这里的关键不是"仿生学有效" — 而是 **Pattern 可以用极低的成本构建出截然不同的行为模式**。

**Pattern 是空杯子。蚁群、黏菌、ralphloop 只是往杯子里倒了不同的酒。**

具体来说：同一个 FSM 引擎，不同的 YAML 文件 + 不同的记忆结构 = 完全不同的行为。Pattern 之间的差异主要不在图的拓扑，而在**记忆的结构化设计**：

| Pattern | 图拓扑 | 记忆结构 | 行为特征 |
|---------|--------|---------|---------|
| ralphloop | 单节点自环 | 无持久记忆 | 负反馈重试，暴力收敛 |
| craftloop | 单节点自环 | Craft playbook | 自适应，越做越好 |
| 蚁群 | 多节点 | 信息素地图（Trails + Facts） | 正反馈放大 + 蒸发防失控 |
| 黏菌 | 多节点 | 身体结构（Frontiers + Network） | 全前沿并行生长 |

看两个具体例子。蚁群的信息素地图（11 代迭代后）：

```markdown
## Trails (strength)
- /calc.php eval sink [1.04]
- :29961 live verification path [1.53]

## Facts
- strongest exploit: /calc.php with eval('echo '.$str.';') [0.97]
- raw letters in num trigger 403 [0.82]
```

黏菌的身体结构（13 代生长后）：

```markdown
## Frontiers (active growth tips)
- /calc.php?num= — eval injection confirmed [1.0]

## Network (tube thickness = weight)
- /calc.php?num=1;?><?=1?> — short echo works [1.0]

## Strongest Path
/ → /calc.php → eval → ;?><?=...?> pivot → punctuation-only → flag
```

同样是"探索 → 评估 → 继续或终止"的 FSM 骨架，蚁群的记忆设计是**路径级**（多蚂蚁跨运行，80/20 信息素跟随），黏菌的记忆设计是**管道级**（单有机体单运行，全前沿并行生长）。同一个引擎，两种截然不同的智能形态 — 只改了记忆结构和 prompt，没改一行框架代码。

**这就是 Pattern 的表达力：不写代码，只写 YAML，就能定义全新的 Agent 行为。** 如果明天我们发现一个更适合的隐喻（狼群狩猎？蜜蜂采蜜？），只需要写一个新的 YAML 文件。

### 2.4 多 Agent 协作：从组织关系到调度模式

多 Agent 的本质不是"多开几个实例"，而是**设计 Agent 之间的组织关系**。

我们从人类组织的第一性原理出发：不同的任务需要不同的协作形态。军队打仗用层级指挥，开源社区用对等协作，竞标用市场竞争。Agent 也一样 — 调度模式应该匹配任务特征，而不是一刀切。

![CTF Harness — Two Collaboration Modes](asset/diagram-7-ctf-harness-modes.png)

**模式一：Task Coordinator（中心协调）— 类比项目经理 / Scrum Master**

Coordinator 是协调者，不是指挥官。它不决定"怎么做"，只负责"谁做什么" — 派发任务、监控进展、接力衔接。每个 Worker 保持自主性，只是通过 Coordinator 避免重复劳动和盲区。

| Task | Pattern | Executor | 策略 |
|------|---------|----------|------|
| **ctf-coordinator** | ralphloop | claude-code/haiku | 派发3个并行 Worker，监控进展，接力攻击 |
| **ctf-ant** | ant_colony | codex | 信息素跟随 80% + 随机探索 20% |
| **ctf-ralph** | ralphloop | codex | 快速尝试：默认密码、IDOR、参数篡改 |
| **ctf-explorer** | EPE | claude-code | 系统化：侦察 → 规划 → 多步利用 |

工作流程：Coordinator 启动 → 派发 ant/ralph/explorer 并行竞速 → 监控 Memory 中的 vuln/access/flag → 发现进展时接力（relay）→ 提交 flag。

**实现成本极低**：Coordinator 模式只需注册三个 tool — `task_pool_submit`（提交任务到工作池）、`task_pool_status`（查看池状态）、`task_pool_list`（列出工作项）。框架提供 task pool 基础设施，Coordinator 的"协调"行为由 Pattern + 这三个 tool 自然涌现。

**模式二：Team P2P（对等通信）— 类比开源社区/研究小组**

扁平制。没有中心协调者。每个 Agent 独立工作，需要协作时主动发消息。

**实现同样轻量**：核心 tool 是 `team_send`（向指定 task 发消息）、`team_discover`（发现其他 workspace）、`team_profile_set`（注册自身角色）。没有中心服务，没有消息队列 — Agent 自己决定什么时候通信、和谁通信。

```
ctf-ant:  "发现 /calc.php eval 注入，但字符被过滤，需要绕过"
ctf-ralph: "我试过 ~(inverted string) 构造函数名，可以绕过"
ctf-ant:  "收到，用你的方法构造 exploit"
```

**两种模式的选择**：

| | Task Coordinator | Team P2P |
|---|---|---|
| **类比** | 项目经理 / Scrum Master | 开源社区 |
| **调度方式** | 中心协调，避免重复 | 对等通信，弱耦合 |
| **决策者** | Coordinator 协调分工，Worker 自主执行 | 每个 Agent 完全自主决策 |
| **通信方式** | 共享 Memory（写入/读取） | `team_send()` 异步消息 |
| **适合场景** | 多策略并发竞速（CTF 速刷） | 复杂任务分工协作（深度攻击链） |

**模式三：Craft（知识蒸馏）— 类比研究笔记 / 经验传承**

不同于前两种模式处理 Agent 间的实时协作，Craft 解决的是**跨运行的知识积累与蒸馏**。Agent 在执行中反思，将经验压缩成可复用的结构化知识 — playbook（规则/模式/陷阱）、cases（案例）、knowledge（外部知识）。下一次执行时通过 `craft_recall()` 召回相关经验，避免重复犯错。

**实现同样是一组 tool**：`craft_save`（写入，支持 merge 自动去重）、`craft_recall`（语义检索，L0/L1/L2 分层返回）、`craft_read`（按层级读取）、`craft_ls`（列出条目）。框架提供存储和检索基础设施，"蒸馏"行为由 Pattern（craftloop）+ craft tool 自然涌现。

```
单次运行内：craft_recall("eval bypass") → 召回相关经验 → 执行 → 反思 → craft_save("playbook/pitfalls.md", ..., merge=True)
跨运行累积：每次运行结束时，有效的经验通过 merge=True 自动蒸馏到 playbook，重复的跳过，新的追加
```

**三种模式的层次关系**：

| | Task Coordinator | Team P2P | Craft |
|---|---|---|---|
| **类比** | 项目经理 | 开源社区 | 研究笔记 |
| **时间维度** | 并发（同一时刻） | 并发（同一时刻） | 串行（跨运行累积） |
| **核心 tool** | `task_pool_submit` | `team_send` | `craft_save` / `craft_recall` |
| **解决的问题** | 谁做什么 | 谁和谁通信 | 什么值得记住 |

**这只是开始。** 从组织关系的第一性原理出发，可以设计更多模式：竞标模式（谁先 claim 谁做）、学徒模式（高级 Agent 带低级 Agent）、议会模式（投票决策）。关键洞察：**调度模式 = 组织关系的设计，而不是技术配置。**

**从单 Agent 到多 Agent，aide 的扩展路径是一致的**：
- 单 Agent 行为模式 → 定义一个 Pattern YAML（2.2）
- 单 Agent 知识蒸馏 → craftloop Pattern + craft tool（本节模式三）
- 多 Agent 调度模式 → 在 Pattern 基础上注册几个协作 tool（本节模式一/二）
- 零框架改动，零新概念。组织关系的复杂性由 tool 语义承载，不由框架承载。

### 2.5 Task：Intent 到 Pattern 的绑定

**Task = Pattern + 知识 + 会话策略 + 审批 + 触发条件。**

| 类别 | 字段 | 语义 |
|------|------|------|
| 思维 | `pattern` | 选择行为模式（ralphloop, ant_colony, EPE...） |
| 知识 | `task_md`, `node_context` | 领域知识注入 + 节点 prompt 覆盖 |
| 执行 | `executor` | 指定 LLM（`claude-code` / `codex`） |
| 会话 | `session_mode` | new / persistent / rolling |
| 审批 | `evaluate_mode` | autoapprove / hitl，可 per-node |

两层路由：L1 Channel → Workspace，L2 RouteRule → Task。所有通讯走同一管道。

### 2.6 Workspace：Environment 的实现

每个 Workspace 落在真实文件树上：
- **身份** `AGENTS.md` — Agent 角色
- **记忆** `memory.md` + `history.md` — 自动注入 prompt
- **能力** Skill + Tool — 领域知识 + 工具
- **知识** Craft — playbook/案例，按需召回

**MTP**（Meta Tooling Protocol）— 持久化 Python 运行时，变量留 RAM，有状态编排。

**Memory vs Craft**：Memory = 工作记忆（自动注入），Craft = 长期学习（按需召回）。

---

## 三、CTF Workspace — 实战组装

### 3.1 Workspace 组装

![CTF Workspace — Assembly View](asset/diagram-5-ctf-workspace.png)

每道题一个 workspace，同题复用（重试不重建）：

```bash
# 1. 创建 workspace（首次）
aide workspace new workspace --template ctf --path ~/workspaces/${CODE}

# 2. 写入目标信息
echo "target:10.0.0.5:8080 — PHP eval challenge [1.0]" > workspace/.aide/memories/index.md

# 3. 启动 worker
docker run -d --name aide-worker-${CODE:0:8} \
  -v workspace:/workspace \
  aide-ctf-worker:latest \
  worker --workspace /workspace --thread 3 \
  --message "CTF: ${CHALLENGE_NAME} | Target: ${TARGET}"
```

### 3.2 三大工程在 CTF 中的体现

- **Intent Eng.** — `--message "CTF: PHP eval | Target: 10.0.0.5:8080"` → 参考信号
- **Environment Eng.** — Kali 容器 + 安全工具链 + Memory 持久化 → 状态空间
- **Harness Eng.** — ant_colony Pattern + Evaluation 路由 → 控制律 + 反馈

ant_colony.yaml 没有一个安全术语 — "you are one ant in a colony"。安全知识全部通过 Task 和 Workspace 注入。**同一个 Pattern 可用于渗透测试、代码审计或漏洞挖掘，零修改。**

---

## 结语

Model 是商品。**Intent × Environment × Harness 的组合是每个场景独有的护城河。**

aide 用一个统一运行时承载三大工程 — 换 Pattern 改行为模式，换 Workspace 改存在环境，换 Intent 改目标。CTF 只是验证场之一。

**Intent Engineering 的核心追问：人类是否只需要表达"要什么"和"怎么协作"，而将其余一切交给 AI。**

---

> aide：[github.com/chainreactors](https://github.com/chainreactors) — `resources/patterns/` 目录
> 前文：[Intent Is All You Need](https://wiki.chainreactors.red/blog/2025/12/01/intent_is_all_you_need/) · [Agent Pattern Graph & Meta Tooling](https://wiki.chainreactors.red/blog/2025/12/02/intent_engineering_01/)
> 上篇：[Claw和Harness的未来](https://wiki.chainreactors.red/blog/2026/04/01/claw_harness/) · [深入理解Agent行为模式](https://wiki.chainreactors.red/blog/2026/04/01/agent_pattern/)
