# Intent Logic — 意图逻辑形式化

## 快速示例：从自然语言到形式化推理

**自然语言**：「帮我写一篇关于 AI 的报告，需要收集资料、分析数据、撰写正文」

**形式化表示**：

```
目标状态 ϕ_target = { 资料已收集, 数据已分析, 正文已撰写 }
初始状态 ϕ₀      = ∅

匮乏 Δ = ϕ_target - ϕ₀ = { 资料已收集, 数据已分析, 正文已撰写 }

第 1 轮：∇("收集资料")(ϕ₀) → ϕ₁ = { 资料已收集 }
         Δ₁ = ϕ_target - ϕ₁ = { 数据已分析, 正文已撰写 }

第 2 轮：∇("分析数据")(ϕ₁) → ϕ₂ = { 资料已收集, 数据已分析 }
         Δ₂ = ϕ_target - ϕ₂ = { 正文已撰写 }

第 3 轮：∇("撰写正文")(ϕ₂) → ϕ₃ = { 资料已收集, 数据已分析, 正文已撰写 }
         Δ₃ = ϕ_target - ϕ₃ = ∅  ← 目标满足，终止
```

**对应 Python 代码**：

```python
goal  = State(intent="写一篇关于 AI 的报告，需要收集资料、分析数据、撰写正文")
state = State()

while (goal - state).facts:          # Δ ≠ ∅
    missing = sorted((goal - state).facts)
    target  = missing[0]
    state   = Intent(
        intent=f"完成子任务: {target}",
        rule=f"Return dict: '{target}' = True, plus artifacts.",
    )(state)

# state.facts ⊇ goal.facts — 目标满足
```

核心逻辑：**State 是事实集合，Intent 是推动事实产生的力，匮乏算子驱动循环直到目标满足**。

---

## 1. 从 APG 到 Intent-lang

APG（Agent Pattern Graph）是结构化中间表示——用 YAML 定义节点和边，驱动 AI Agent 按图执行。APG 解决了执行不确定性和知识复用问题，但要求开发者预先定义完整的工作流图。

Intent-lang 是 APG 的无图形式：**不需要预定义工作流，直接用自然语言表达意图，由运行时自动分解和执行**。本质上，intent-lang 就是没有 define APG 的 intent-core。

两者的关系：

| 维度 | APG (intent-core) | intent-lang |
|------|-------------------|-------------|
| 工作流定义 | YAML 图结构 | 无，运行时自动分解 |
| 执行模型 | 图遍历（Supervisor） | 目标驱动循环 |
| 适用场景 | 可复用的标准化流程 | 探索性任务、一次性指令 |
| 共享基础 | EventBus, OracleFunction, Executor | 同左 |

Intent-lang 的核心抽象只有两个：**State（ϕ）** 和 **Intent（∇）**。

## 2. State（ϕ）— 事实集合

State 是对"世界当前状态"的不可变快照，核心是一个 **事实集合（facts）**。

```
ϕ = { fact₁, fact₂, ..., factₙ }
```

事实是自然语言陈述句，描述已经成立的条件。例如：

```python
state = State(facts={"数据已加载", "配置已验证"})
```

State 既可以表示当前现实（ϕ_current），也可以表示期望目标（ϕ_target）。两者的差异就是"匮乏"——还需要做什么。

### 2.1 State 结构

```python
class State:
    facts: Set[str]              # 事实集合（交付标准）
    data: dict[str, Any]         # 上下文变量
    result: Any                  # 最近一次执行结果
    error: Optional[str]         # 错误信息（None = 成功）
    last_node_name: str          # 最近执行的节点名
    step_count: int              # 执行步数
```

### 2.2 State 算子

| 算子 | 符号 | 名称 | 语义 |
|------|------|------|------|
| `+` | ϕ₁ + ϕ₂ | 状态融合 | 合并事实集合和数据 |
| `-` | ϕ_target - ϕ_current | 匮乏 | 返回目标中缺失的事实 |
| `\|` | ϕ₁ \| ϕ₂ | 并行合并 | 语义同 `+`，表示并行执行结果的合并 |
| `in` | fact ∈ ϕ | 成员检查 | 判断事实是否存在 |

**匮乏算子（-）** 是目标驱动循环的核心：

```python
goal   = State(facts={"A已完成", "B已完成", "C已完成"})
current = State(facts={"A已完成"})

deficit = goal - current
# deficit.facts = {"B已完成", "C已完成"}  ← 还缺什么
```

### 2.3 自动分解

当用自然语言构造 State 时，运行时会调用 LLM 将意图分解为可验证的子任务事实：

```python
goal = State(intent="分析 Python GIL 机制并给出结论")
# goal.facts = {"已分析GIL定义", "已说明对线程的影响", "已给出结论"}
```

这个分解过程本身就是一个 Intent 执行（decompose 节点）。

## 3. Intent（∇）— 力

Intent 不是目标本身——目标是 State（ϕ_target）。Intent 是**力**，是施加在现实上、将 ϕ_current 推向 ϕ_target 的算子。

```
∇ : ϕ → ϕ'
```

一个 Intent 接收当前状态，返回新状态。这是唯一的执行语义。

### 3.1 Intent 结构

```python
class Intent:
    node: Node                    # 执行节点（prompt, type, metadata）
    func: Optional[Callable]     # 绑定的 Python 函数（快路径）
    produces: Set[str]           # 承诺产出的事实集合
    needs: Set[str]              # 前置条件（必须已存在的事实）
```

Intent 有两条执行路径：

| 路径 | 条件 | 执行方式 |
|------|------|---------|
| **快路径（Fast Path）** | `func` 不为 None | 直接调用 Python 函数 |
| **慢路径（Slow Path）** | `func` 为 None | 通过 LLM（OracleFunction）执行 |

快路径是确定性的——函数返回 dict，dict 的 key 成为新 fact。慢路径是非确定性的——LLM 根据 prompt 生成结构化对象，同样提取 key 作为 fact。

### 3.2 Intent 的六条定律

Intent 的算子体系由六条定律定义，每条定律对应一个 Python 运算符：

#### 定律一：满足律（Law of Satisfaction）— `()`

```
∇(ϕ) = ϕ    当 ∇.produces ⊆ ϕ.facts
∇(ϕ) = ϕ'   否则
```

如果 Intent 承诺产出的事实已经全部存在于当前状态中，则 Intent 不执行，直接返回原状态。这是幂等性保证——重复施加已满足的力不会改变世界。

```python
# produces={"data_loaded"} 已在 state.facts 中 → 跳过执行
state = load_data(state)  # 直接返回 state，不调用 LLM
```

#### 定律二：传递律（Law of Transitivity）— `*`

```
(∇_B * ∇_A)(ϕ) = ∇_B(∇_A(ϕ))
```

序列组合：先执行 A，再执行 B。前一个的输出状态是后一个的输入状态。

```python
pipeline = step_a * step_b * step_c
state = pipeline(state)  # A → B → C
```

#### 定律三：合成律（Law of Composition）— `|`

```
(∇_A | ∇_B)(ϕ) = ϕ + Δϕ_A + Δϕ_B
```

并行组合：A 和 B 各自从同一基态出发执行，结果的增量（Δϕ）合并回基态。

```python
parallel = analyze_text | extract_keywords
state = parallel(state)  # 两个分支独立执行，facts 合并
```

#### 定律四：匮乏律（Law of Deficiency）— `-`

```
∇ - ϕ = ∇'   其中 ∇'.produces = ∇.produces \ ϕ.facts
```

Intent 减去 State，得到**残余力**——还需要施加多少力才能达到目标。如果 `∇.produces` 已全部满足，残余力为空（`∇' = ∅`）。

```python
deploy = Intent(produces={"built", "tested", "deployed"})
state  = State(facts={"built", "tested"})

residual = deploy - state
# residual.produces = {"deployed"}  ← 只剩部署
```

匮乏律是 State 匮乏算子的对偶：State 的 `-` 计算缺失事实，Intent 的 `-` 计算残余力。

#### 定律五：分支律（Law of Branching）— `%`

```
(∇_cond % (∇_T, ∇_F))(ϕ) =
    ∇_T(ϕ')  当 ϕ'.result 为真
    ∇_F(ϕ')  当 ϕ'.result 为假
    其中 ϕ' = ∇_cond(ϕ)
```

条件分支：先执行条件 Intent，根据其 result 的真值选择分支。条件 Intent 通常是 `NodeType.EVALUATION` 类型。

```python
check = Intent(prompt="Is data valid?", node_type=NodeType.EVALUATION)
logic = check % (process_data, report_error)
state = logic(state)
```

#### 定律六：逆行律（Law of Inversion）— `~`

```
~∇ : ϕ → ϕ''   其中 ϕ'' 撤销 ∇ 的效果
```

逆行算子生成回滚 Intent。`~deploy` 产生一个新 Intent，其 prompt 为 `"Rollback: undo {deploy.prompt}"`，执行时尝试撤销原操作的效果。

```python
rollback = ~deploy_intent
state = rollback(state)  # 尝试回滚部署
```

### 3.3 算子总览

| 算子 | 符号 | 定律 | Python | 语义 |
|------|------|------|--------|------|
| `()` | ∇(ϕ) | 满足律 | `intent(state)` | 施加力，返回新状态 |
| `*` | ∇_B * ∇_A | 传递律 | `a * b` | 串行组合 |
| `\|` | ∇_A \| ∇_B | 合成律 | `a \| b` | 并行组合 |
| `-` | ∇ - ϕ | 匮乏律 | `intent - state` | 残余力 |
| `%` | ∇ % (T, F) | 分支律 | `cond % (t, f)` | 条件分支 |
| `~` | ~∇ | 逆行律 | `~intent` | 回滚 |

## 4. 目标驱动循环

六条定律中，满足律和匮乏律共同构成了 intent-lang 的核心执行模型——**目标驱动循环**。

### 4.1 形式化定义

```
给定：
  ϕ_target  — 目标状态（事实集合）
  ϕ₀        — 初始状态
  ∇         — 可施加的力

循环：
  ϕᵢ₊₁ = ∇(ϕᵢ)

终止条件：
  ϕ_target.facts ⊆ ϕₙ.facts   （目标满足）
  ϕᵢ₊₁.facts = ϕᵢ.facts       （无进展）
  ϕᵢ.error ≠ None              （执行错误）
  i ≥ max_steps                 （步数上限）
```

用 Python 表达：

```python
goal  = State(facts={"A done", "B done", "C done"})
state = State()

while (goal - state).facts:       # 匮乏不为空
    state = intent(state)          # 施加力
    if not state.ok:               # 错误终止
        break
```

### 4.2 匮乏驱动的任务选择

每轮循环中，`(goal - state).facts` 返回尚未满足的事实集合。运行时从中选择一个目标事实，构造针对性的 Intent 去解决它：

```python
while (goal - state).facts:
    missing = sorted((goal - state).facts)
    target = missing[0]                    # 选择第一个未满足事实
    state = Intent(
        intent=f"Sub-task: {target}",
        rule=f"Return dict: '{target}' = True",
    )(state)
```

这个模式的关键在于：**每轮只需要解决一个事实**。LLM 返回的 dict 中，key 与目标事实匹配时，该事实被标记为已完成。下一轮循环自动跳过已完成的事实。

### 4.3 事实提取机制

State 的 `with_result(data)` 方法是事实产生的唯一入口：

```python
def with_result(self, result, *, node_name=""):
    new_facts = self.facts.copy()
    if isinstance(result, dict):
        for key, value in result.items():
            if value:                  # 真值 key → 新事实
                new_facts.add(key)
    return self.model_copy(update={"facts": new_facts, ...})
```

规则：**dict 的 key 是事实名，value 的真值决定是否添加**。这意味着：

| 返回值 | 提取的事实 |
|--------|-----------|
| `{"A done": True, "detail": "..."}` | `{"A done", "detail"}` |
| `{"A done": True, "B done": False}` | `{"A done"}` |
| `"plain text string"` | ∅（无事实） |
| `{"error": None, "ok": True}` | `{"ok"}` |

这就是为什么 LLM 的输出格式至关重要——必须返回结构化 dict，而非自由文本。运行时通过结构化输出约束确保 LLM 输出始终可被解释为对象。

## 5. 自举机制（Self-bootstrapping）

Intent 的六条定律足以表达任意控制流。但直接用算子组合写复杂逻辑仍然繁琐。Intent 提供三个自举方法，将常见模式封装为高阶 Intent。

### 5.1 `resolve` — 分派树

`Intent.resolve(mapping)` 接收 `{fact: action}` 映射，构建一棵纯 `%` 算子的分派树：

```
resolve({F₁: ∇₁, F₂: ∇₂, F₃: ∇₃})
=
lacks(F₁) % (∇₁, lacks(F₂) % (∇₂, lacks(F₃) % (∇₃, noop)))
```

每个分支检查一个事实是否缺失（`lacks`）。如果缺失，执行对应 action；否则跳到下一个检查。这是一个右折叠的 if-else 链。

```python
plan = Intent.resolve({
    "data loaded":  load_data,
    "data cleaned": clean_data,
    "report done":  generate_report,
})
state = plan(state)  # 自动选择第一个未满足的事实去执行
```

### 5.2 `pursue` — 满足循环

`goal.pursue(plan)` 将目标驱动循环封装为一个 Intent：

```
pursue(∇_goal, ∇_plan, N) =
    λϕ. let ϕ₀ = ϕ in
         for i = 0..N:
           if ∇_goal.produces ⊆ ϕᵢ.facts → return ϕᵢ
           ϕᵢ₊₁ = ∇_plan(ϕᵢ)
           if ϕᵢ₊₁.facts = ϕᵢ.facts → return ϕᵢ₊₁  (无进展)
         return ϕₙ
```

`pursue` 返回的是一个新 Intent——可以继续与其他算子组合：

```python
goal = Intent(intent="All tasks done", produces={"A", "B", "C"})
plan = Intent.resolve({"A": do_a, "B": do_b, "C": do_c})

# pursue 返回 Intent，可组合
pipeline = goal.pursue(plan) * generate_report
state = pipeline(state)
```

三个终止条件保证循环不会无限运行：
1. **目标满足**：所有 produces 事实已存在
2. **无进展**：一轮执行后 facts 集合未变化
3. **步数上限**：达到 `max_steps`（默认 20）

### 5.3 `each` — 迭代算子

`action.each(key)` 对 `state.data[key]` 中的每个元素执行 action，累积状态：

```
each(∇, key) =
    λϕ. let items = ϕ.data[key] in
         fold (λ(ϕᵢ, itemᵢ). ∇(ϕᵢ[_item=itemᵢ, _index=i]))
              ϕ items
```

每轮迭代将当前元素注入 `state.data["_item"]`，索引注入 `state.data["_index"]`，然后执行 action。状态在迭代间累积。

```python
@intent()
def process_item(_item) -> dict:
    """Process a single item."""
    return {f"processed_{_item}": True}

state = State(data={"tasks": ["A", "B", "C"]})
state = process_item.each("tasks")(state)
# state.facts = {"processed_A", "processed_B", "processed_C"}
```

### 5.4 流程控制糖衣

`flow.py` 提供三个薄包装函数，将算子映射为可读的流程控制：

| 函数 | 等价算子 | 语义 |
|------|---------|------|
| `If(cond, then, else_)` | `cond % (then, else_)` | 条件分支 |
| `While(goal, plan)` | `goal.pursue(plan)` | 目标循环 |
| `For(key, body)` | `body.each(key)` | 迭代 |

这些函数返回 Intent，可继续组合：

```python
from intent_lang import If, While, For

pipeline = If(check, do_a, do_b) * For("items", process) * do_c
state = pipeline(state)
```

## 6. 工程实现映射

### 6.1 形式化概念到代码的映射

| 形式化概念 | Python 实现 | 文件 |
|-----------|------------|------|
| ϕ（State） | `State` (Pydantic BaseModel) | `state.py` |
| ϕ.facts | `Set[str]` | `state.py` |
| ∇（Intent） | `Intent` (Pydantic BaseModel) | `intent.py` |
| ∇(ϕ) | `intent.__call__(state)` → `_execute()` | `intent.py` |
| 快路径执行 | `func` 直接调用 | `runtime.py` |
| 慢路径执行 | `OracleFunction` → LLM | `runtime.py` |
| 事实提取 | `State.with_result(dict)` | `state.py` |
| 自动分解 | `decompose()` → LLM | `intent.py` |
| 事件总线 | `EventBus` (intent-core) | `runtime.py` |
| 执行记录 | `Recorder` (intent-core) | `runtime.py` |

### 6.2 执行架构

```
用户代码                    intent-lang                     intent-core
─────────                  ───────────                     ───────────
@intent()                  Intent.__call__()
def my_func() → dict       │
                            ├─ 满足律检查 (produces ⊆ facts?)
                            │   └─ 是 → 直接返回 state
                            │
                            ├─ 快路径 (func ≠ None)
                            │   └─ _build_call_wrapper()
                            │       └─ 参数注入 → func() → dict
                            │
                            ├─ 慢路径 (func = None)
                            │   └─ runtime.run_intent()
                            │       └─ SupervisorState          ──→ OracleFunction
                            │           .run_action_node()           └─ LLM API
                            │                                            └─ structured output
                            │
                            └─ state.with_result(dict)
                                └─ 事实提取 → 新 State
```

### 6.3 关键设计不变量

1. **State 不可变**：所有操作返回新 State，不修改原 State。`model_copy(update=...)` 保证浅拷贝语义。

2. **Intent 是值**：Intent 是 Pydantic BaseModel，可序列化、可组合、可传递。算子返回新 Intent，不修改原 Intent。

3. **事实是字符串**：`facts: Set[str]`。不使用结构化对象——字符串足够表达"某件事已完成"，且天然支持 LLM 生成和匹配。

4. **dict key = fact**：`with_result(dict)` 中，dict 的每个真值 key 自动成为 fact。这是 State 和 LLM 输出之间的桥梁——无需额外的 fact 注册或映射。

5. **快慢路径统一**：无论是 Python 函数（快路径）还是 LLM（慢路径），最终都通过 `with_result(dict)` 更新 State。调用者无需区分。

6. **算子封闭性**：所有算子（`*`, `|`, `%`, `~`, `-`）返回 Intent。Intent 的组合仍然是 Intent。这保证了任意深度的组合。
