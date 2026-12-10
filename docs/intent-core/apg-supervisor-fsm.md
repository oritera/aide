# APG Supervisor FSM

一句话：APG 的运行时不是让每个 pattern 自己实现一套执行器，而是用一个固定的 Supervisor FSM 去解释执行声明式 YAML 图。

## 1. 定位

`intent_core` 里的 APG 执行可以拆成两层：

- **Pattern / APG 层**：由 YAML 定义业务图，声明节点、边、输入输出和元数据。
- **Supervisor FSM 层**：由运行时固定实现，负责逐节点执行、路由、回退、审批和收尾。

对应代码：

- Pattern 解析与图模型：`src/intent_core/parser/apg_parser.py`、`src/intent_core/models/graph.py`
- Supervisor 执行器：`src/intent_core/runtime/executor.py`
- Supervisor 节点：`src/intent_core/runtime/nodes.py`
- Supervisor 状态与依赖：`src/intent_core/runtime/state.py`

因此，Pattern 是“业务状态图”，Supervisor FSM 是“图解释器”。

## 2. 固定的 4 个 Supervisor 节点

运行时固定只有 4 个元节点：

| 节点 | 作用 |
| --- | --- |
| `IntentNode` | 处理入口意图，并执行 APG 的入口 `intention` 节点 |
| `RunNode` | 执行当前 APG 节点（通常是 `action` 或 `result`） |
| `RouteNode` | 根据出边、evaluation 结果和上下文选择下一个 APG 节点 |
| `EndNode` | 汇总最终结果并结束执行 |

它们由 `GraphRunner` 初始化为一个固定图：

```python
self.supervisor_graph = Graph(nodes=[
    IntentNode,
    RunNode,
    RouteNode,
    EndNode,
], auto_instrument=False)
```

也就是说，所有 `aide/resources/patterns/*.yaml` 都共享同一套运行骨架。

## 3. APG 图在运行时如何成为 FSM

Pattern YAML 会先被解析为 `SubGraph`：

- 必须且只能有一个 `intention` 节点作为入口
- `result` 节点不能有出边
- 非 `evaluation` 节点最多一条出边
- `evaluation` 节点允许多条出边，用于语义分支

节点类型定义在 `NodeType` 中：

- `intention`
- `action`
- `evaluation`
- `result`

边 `Edge` 里最重要的字段有两个：

- `to`: 目标节点
- `condition`: 自然语言转移条件

这里的关键点是：`condition` 不是硬编码布尔表达式，而是交给模型在运行时理解。

## 4. 状态存在哪里

Supervisor 的核心状态在 `SupervisorState`：

- `current_apg_node`: 当前要执行的 APG 节点
- `result_stack`: 每一步的 `AgentResponse`
- `current_step` / `total_steps`: 步数统计
- `has_error`: 是否已出错
- `negation_attempts`: 反思回退次数
- `node_responses`: 每个节点最近一次响应

业务上下文在 `IntentContext`：

- `heap`: 跨节点共享的上下文变量
- `outputs`: 按节点保存的结构化输出
- `node_stack`: 执行路径
- `user_intent`: 用户原始意图
- `dialectics_reasoning`: 回退重试时给 evaluation 节点的补充语义

其中 `heap` 是这套 FSM 真正“带记忆”的地方。节点输入通常从 `heap` 注入，节点输出再写回 `heap` 和 `outputs`。

## 5. 一次完整执行的控制流

典型执行过程如下：

1. `GraphRunner` 把 `current_apg_node` 初始化为入口节点。
2. `IntentNode` 执行入口 `intention` 节点。
3. `RouteNode` 读取入口节点的出边，切到下一个 APG 节点。
4. `RunNode` 执行该节点。
5. `RouteNode` 再次接管路由。
6. 如果下一个节点是 `evaluation`，`RouteNode` 会直接执行它，并基于其结果选择分支。
7. 没有出边时进入 `EndNode`，输出最终结果。

可以把它理解成：

```text
Supervisor 控制流:
IntentNode -> RouteNode -> RunNode -> RouteNode -> ... -> EndNode

APG 业务流:
intention -> action -> evaluation -> action/result -> ...
```

## 6. evaluation 节点如何决定分支

evaluation 是这套实现最像“FSM 分支点”的地方，但它不是传统 `if/else`，而是分两段完成：

### 6.1 Prompt 内语义判断

编译 prompt 时，运行时会把当前节点的候选出边写进 prompt，形成类似下面的信息：

- `目标节点 A when: 条件 A`
- `目标节点 B when: 条件 B`

这部分来自 `RoutesSection`，会把边条件作为自然语言分支提示注入模型。

### 6.2 RouteNode 二次选路

evaluation 节点执行完成后，`RouteNode` 会读取：

- `last_result.message`
- `last_result.data`
- `last_result.branch`
- 当前 evaluation 节点的所有出边

当出边多于一条时，运行时还会再调用一次 `oracle.reasoning()`，要求模型在候选目标节点中选出唯一一个节点 id，或者返回 `end`。

因此这里的路由是：

`evaluation 输出` + `边条件语义` + `一次显式选路 reasoning`

而不是单纯信任 `branch` 字段。

## 7. 回退、审批和结果收敛

除了基本执行和路由，这套 Supervisor FSM 还负责三类增强控制：

### 7.1 Negation Retry

如果 evaluation 结果无法匹配任何有效分支，且 `graph.negation > 0`，运行时会：

- 回退到上一个节点
- 把失败原因写进 `dialectics_reasoning`
- 增加 `negation_attempts`
- 重新执行上一步

这让 APG 支持“评估失败 -> 带反馈重试”的闭环。

### 7.2 Approval Gate

如果节点 `metadata.approval = true`，执行完节点后还会进入审批流程：

- human approval：通过 hook 决定继续、修改或阻断
- dialectics approval：由模型评审当前输出并给出 `approve/revise/reject`

### 7.3 Result Fallback

如果 `result` 节点本身没有给出有效内容，运行时会回退到最近一个“有意义”的历史结果作为最终输出，避免空结果结束。

## 8. 与内置 pattern 实例联动

下面把 `aide/resources/patterns/` 中的内置实例映射到这套 Supervisor FSM。

| Pattern | 一句话描述 | 业务形态 | 典型执行路径 | Supervisor 视角下的重点 |
| --- | --- | --- | --- |
| [`plan_and_execute.yaml`](../../resources/patterns/plan_and_execute.yaml) | 先把任务拆成计划，再按计划逐步推进，最后做一次整体验证。 | 先规划，再执行，再验证 | `plan -> execute_step -> check_progress -> execute_step -> ... -> verify -> done` | `check_progress` 和 `verify` 都是 evaluation，负责语义路由 |
| [`explore_plan_execute.yaml`](../../resources/patterns/explore_plan_execute.yaml) | 先摸清环境和约束，再形成计划并进入执行闭环。 | 先探索上下文，再规划执行 | `start -> explore -> assess -> plan -> execute_step -> check_progress -> done` | `assess` 决定是否继续探索，`plan` 还启用了 approval |
| [`research.yaml`](../../resources/patterns/research.yaml) | 先定义研究范围，再循环收集信息，直到覆盖足够后统一综合成报告。 | 定义范围、循环采集、最终综合 | `scope -> gather -> evaluate_coverage -> gather -> ... -> synthesise -> done` | `evaluate_coverage` 控制信息采集循环 |
| [`reflection.yaml`](../../resources/patterns/reflection.yaml) | 先产出草稿，再通过自评和修订循环把结果收敛到可交付状态。 | 生成草稿、自评、改进、收敛 | `start -> draft -> critique -> improve -> critique -> done` | `critique` 是典型的“自反式 evaluation” |
| [`ralphloop.yaml`](../../resources/patterns/ralphloop.yaml) | 围绕同一个动作反复尝试，直到评估节点判定结果通过。 | 单动作重试直到通过 | `start -> run_action -> evaluate -> run_action -> ... -> finish` | 最小闭环 pattern，最能体现 evaluation 驱动的 retry 路由 |

### 8.1 `plan_and_execute`

文件：[`aide/resources/patterns/plan_and_execute.yaml`](../../resources/patterns/plan_and_execute.yaml)

这是最标准的“规划 -> 执行 -> 检查 -> 验证”图：

- `plan` 是入口 `intention`
- `execute_step` 是主工作节点
- `check_progress` 判断是否继续执行
- `verify` 判断是否结束还是回到 `plan`

这个 pattern 对应的不是线性 FSM，而是一个带 evaluation 分叉的受控循环。

### 8.2 `explore_plan_execute`

文件：[`aide/resources/patterns/explore_plan_execute.yaml`](../../resources/patterns/explore_plan_execute.yaml)

它在 `plan_and_execute` 前面多了一段“探索阶段”：

- `explore` 负责收集上下文
- `assess` 判断上下文是否足够
- `plan` 之后进入执行阶段

这说明 Supervisor FSM 并不关心业务阶段名字，只关心当前节点类型和出边；“探索-规划-执行”只是 APG 图上的业务语义。

### 8.3 `research`

文件：[`aide/resources/patterns/research.yaml`](../../resources/patterns/research.yaml)

这是“采集循环 + 汇总收敛”的例子：

- `gather` 重复收集不同子问题
- `evaluate_coverage` 决定继续采集还是进入 `synthesise`

这个 pattern 很适合说明：evaluation 节点不是“做事”，而是“判断做得够不够”。

### 8.4 `reflection`

文件：[`aide/resources/patterns/reflection.yaml`](../../resources/patterns/reflection.yaml)

这是“自我批评”型图：

- `draft` 生成候选输出
- `critique` 检查问题是否足以阻塞交付
- `improve` 回到修订

它直接体现了当前实现里的一个核心思想：evaluation 节点可以是质量门，而不是传统控制流中的纯条件判断。

### 8.5 `ralphloop`

文件：[`aide/resources/patterns/ralphloop.yaml`](../../resources/patterns/ralphloop.yaml)

这是最小闭环：

- 做一次
- 评一次
- 不通过就再做一次

如果想快速理解这套 FSM 的运行方式，优先读这个 pattern 最直接，因为它把“动作节点”和“评估节点”的职责边界压缩到最清楚。

## 9. 读代码时建议的阅读顺序

如果要从实现角度继续深入，建议按这个顺序读：

1. `src/intent_core/models/node.py`
2. `src/intent_core/models/edge.py`
3. `src/intent_core/models/graph.py`
4. `src/intent_core/parser/apg_parser.py`
5. `src/intent_core/runtime/executor.py`
6. `src/intent_core/runtime/nodes.py`
7. `src/intent_core/runtime/state.py`
8. `src/intent_core/runtime/compiler.py`

前四个文件回答“图长什么样”，后四个文件回答“图怎么跑”。

## 10. 当前实现的边界

这套实现是“LLM 驱动的图执行器”，不是严格的经典确定性 FSM，主要体现在：

- 边条件是自然语言，不是程序布尔表达式
- 多分支选择依赖模型语义判断
- `Edge.validation_fn` 预留了程序化强校验，但目前还没有真正接通

因此，更准确的说法是：

> APG 运行时是一个固定 Supervisor FSM 驱动的、带共享上下文和语义路由能力的图执行引擎。
