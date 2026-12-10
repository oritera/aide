# Intent-lang 使用指南

> **Experimental** — intent-lang 处于实验阶段，API 可能发生变化。

## 最小通用 Agent — 20 行实现

```python
"""My Agent — 用自然语言驱动的通用 AI Agent."""
import sys
from intent_lang import Intent, State, configure

configure(name="my-agent")

# 用户输入 → 目标状态（自动分解为子任务事实）
goal  = State(intent=" ".join(sys.argv[1:]))
state = State()

# 目标驱动循环：匮乏不为空就继续施加力
while (goal - state).facts:
    target = sorted((goal - state).facts)[0]
    state  = Intent(
        intent=f"Sub-task: {target}",
        rule=f"Return dict: '{target}' = True, plus artifacts.",
    )(state)
    if not state.ok:
        break

print("Done!" if state.ok else f"Error: {state.error}")
```

```bash
python my_agent.py "分析 Python GIL 机制并给出结论"
```

这就是一个完整的通用 Agent：接收任意自然语言指令，自动分解为子任务，逐个完成直到目标满足。

---

## 1. 概述

Intent-lang 是一个 Python DSL，用于构建 AI-native 的意图驱动程序。核心思想：

- **State（ϕ）**：用事实集合描述世界状态
- **Intent（∇）**：用力（算子）推动状态向目标演进
- **@intent 装饰器**：将普通 Python 函数变为可组合的 Intent 节点

```python
from intent_lang import intent, State, configure

configure()

@intent()
def greet(name: str) -> dict:
    """Say hello to the user."""
    return {"greeted": True, "message": f"Hello, {name}!"}

state = greet(State(data={"name": "Alice"}))
# state.facts = {"greeted", "message"}
```

## 2. 安装与配置

```python
from intent_lang import configure

# 最小配置（自动检测 LLM）
configure()

# 指定名称和录制
configure(name="my-agent", record=True)

# 禁用录制（纯本地测试）
configure(record=False)
```

`configure()` 初始化运行时，包括：
- LLM agent（通过 intent-core 的 ConfigManager 自动配置）
- EventBus（事件总线，用于可观测性）
- Recorder（执行记录，可选）

## 3. `@intent` 装饰器

`@intent()` 将普通 Python 函数包装为 Intent 节点。函数本身保持纯净——只接收普通参数，返回 dict。

### 3.1 基本用法

```python
from intent_lang import intent, State, configure
from intent_core import NodeType

configure(record=False)

@intent()
def load_data(url: str) -> dict:
    """Load data from the given URL."""
    data = fetch(url)
    return {"data_loaded": True, "rows": len(data)}

# 调用：传入 State，返回新 State
state = load_data(State(data={"url": "https://example.com/data.csv"}))
assert "data_loaded" in state.facts
```

### 3.2 参数注入

运行时自动从 `state.data` 中注入函数参数：

```python
@intent()
def analyze(text: str, language: str = "en") -> dict:
    """Analyze text content."""
    return {"analyzed": True, "length": len(text)}

state = State(data={"text": "Hello world", "language": "zh"})
state = analyze(state)  # text="Hello world", language="zh" 自动注入
```

特殊参数名会被自动识别：
- `state` / 类型标注为 `State` → 注入当前 State
- `intent` / 类型标注为 `Intent` → 注入当前 Intent

### 3.3 装饰器参数

```python
@intent(
    prompt="Custom prompt override",   # 覆盖 docstring 作为 prompt
    id="my_node",                      # 节点 ID（默认为函数名）
    node_type=NodeType.EVALUATION,     # 节点类型（默认 ACTION）
    history=True,                      # 是否记录历史上下文
    produces={"fact_a", "fact_b"},     # 显式声明产出的事实
)
def my_func() -> dict:
    ...
```

### 3.4 Docstring 约定

函数的 docstring 自动解析为 prompt，并支持特殊指令：

```python
@intent()
def validate_config(config: dict) -> dict:
    """Validate the configuration file.

    Rule: Return {"valid": True} if all required fields exist.
    Produces: config_validated
    Example: {"valid": True, "missing": []}
    """
    # 快路径：直接执行 Python 逻辑
    required = ["name", "version"]
    missing = [k for k in required if k not in config]
    return {"valid": not missing, "missing": missing}
```

支持的指令：
- `Rule:` — 输出格式约束（传递给 LLM）
- `Produces:` — 声明产出的事实（逗号分隔）
- `Example:` — 输出示例（可多个）
- `Guardrail:` — 安全约束
- `Fallback:` — 失败时的回退策略

## 4. State API

State 是不可变的世界快照。所有操作返回新 State。

### 4.1 创建 State

```python
from intent_lang import State

# 空状态
s = State()

# 带初始事实
s = State(facts={"config_loaded", "db_connected"})

# 带上下文数据
s = State(data={"user": "Alice", "role": "admin"})

# 自动分解（需要 LLM）
goal = State(intent="分析 Python GIL 机制并给出结论")
# goal.facts 由 LLM 自动分解为可验证的子任务
```

### 4.2 State 算子

```python
# 融合（+）：合并事实和数据
combined = state_a + state_b

# 匮乏（-）：计算缺失事实
goal    = State(facts={"A", "B", "C"})
current = State(facts={"A"})
missing = goal - current  # missing.facts = {"B", "C"}

# 成员检查（in）
"A" in current  # True

# 并行合并（|）：语义同 +
merged = result_a | result_b
```

### 4.3 Fluent API

```python
# 添加事实
s = state.with_facts("step_done", "validated")

# 添加执行结果（dict key 自动成为 fact）
s = state.with_result({"analyzed": True, "score": 0.95}, node_name="analyzer")

# 记录错误
s = state.with_error("Connection timeout", node_name="fetcher")

# 检查状态
state.ok          # True if no error
state.last_node   # 最近执行的节点名
state.satisfies(goal)  # goal.facts ⊆ state.facts
```

## 5. Intent 算子与组合

### 5.1 动态 Intent（慢路径）

不绑定函数的 Intent 由 LLM 执行：

```python
from intent_lang import Intent

# 纯 prompt Intent — LLM 执行
analyze = Intent(intent="Analyze the given text for sentiment")
state = analyze(State(data={"text": "I love this product!"}))
```

### 5.2 序列组合（`*`）

串行执行，前一个输出作为后一个输入：

```python
@intent()
def fetch_data(url: str) -> dict:
    """Fetch data from URL."""
    return {"data_fetched": True, "raw": "..."}

@intent()
def clean_data(raw: str) -> dict:
    """Clean raw data."""
    return {"data_cleaned": True, "clean": raw.strip()}

pipeline = fetch_data * clean_data
state = pipeline(State(data={"url": "https://example.com"}))
# state.facts ⊇ {"data_fetched", "data_cleaned"}
```

### 5.3 并行组合（`|`）

从同一基态出发独立执行，结果合并：

```python
@intent()
def sentiment() -> dict:
    """Analyze sentiment."""
    return {"sentiment_done": True, "sentiment": "positive"}

@intent()
def keywords() -> dict:
    """Extract keywords."""
    return {"keywords_done": True, "keywords": ["AI", "ML"]}

parallel = sentiment | keywords
state = parallel(State(data={"text": "..."}))
# state.facts ⊇ {"sentiment_done", "keywords_done"}
```

### 5.4 条件分支（`%`）

根据条件 Intent 的 result 真值选择分支：

```python
from intent_core import NodeType

@intent(node_type=NodeType.EVALUATION)
def is_valid(score: float) -> bool:
    """Check if score meets threshold."""
    return score >= 0.8

@intent()
def approve() -> dict:
    """Approve the result."""
    return {"approved": True}

@intent()
def reject() -> dict:
    """Reject the result."""
    return {"rejected": True}

logic = is_valid % (approve, reject)
state = logic(State(data={"score": 0.9}))
# state.facts 包含 "approved"
```

### 5.5 回滚（`~`）

生成逆向 Intent，尝试撤销原操作：

```python
rollback = ~deploy
state = rollback(state)
```

## 6. 流程控制

`flow.py` 提供三个语法糖函数，底层完全基于 Intent 算子：

```python
from intent_lang import If, While, For
```

### 6.1 If — 条件分支

```python
# 等价于 condition % (then_do, else_do)
result = If(is_valid, approve, reject)(state)

# 无 else 分支（false 时 noop）
result = If(is_valid, approve)(state)
```

### 6.2 While — 目标循环

```python
# 等价于 goal.pursue(plan)
goal = Intent(intent="All done", produces={"A", "B"})
plan = Intent.resolve({"A": do_a, "B": do_b})

loop = While(goal, plan, max_steps=10)
state = loop(state)
```

### 6.3 For — 迭代

```python
# 等价于 body.each(key)
@intent()
def process(_item: str) -> dict:
    """Process one item."""
    return {f"done_{_item}": True}

state = State(data={"tasks": ["X", "Y", "Z"]})
state = For("tasks", process)(state)
# state.facts ⊇ {"done_X", "done_Y", "done_Z"}
```

所有流程控制函数返回 Intent，可继续组合：

```python
pipeline = If(check, do_a) * For("items", process) * finalize
state = pipeline(state)
```

## 7. 完整示例

### 7.1 数据处理流水线（纯快路径）

不依赖 LLM，所有节点都是 Python 函数：

```python
from intent_lang import intent, State, configure

configure(record=False)

@intent()
def load_csv(path: str) -> dict:
    """Load CSV file."""
    import csv
    with open(path) as f:
        rows = list(csv.DictReader(f))
    return {"data_loaded": True, "rows": rows, "count": len(rows)}

@intent()
def filter_rows(rows: list) -> dict:
    """Filter rows with score > 80."""
    filtered = [r for r in rows if float(r.get("score", 0)) > 80]
    return {"filtered": True, "rows": filtered, "count": len(filtered)}

@intent()
def summarize(rows: list, count: int) -> dict:
    """Generate summary statistics."""
    scores = [float(r["score"]) for r in rows]
    return {
        "summarized": True,
        "avg": sum(scores) / len(scores) if scores else 0,
        "total": count,
    }

pipeline = load_csv * filter_rows * summarize
state = pipeline(State(data={"path": "data.csv"}))

print(f"Average: {state.data['avg']}, Total: {state.data['total']}")
```

### 7.2 混合 Agent（快路径 + LLM 慢路径）

Python 函数处理确定性逻辑，LLM 处理开放性任务：

```python
from intent_lang import intent, Intent, State, configure

configure(name="review-agent")

@intent()
def load_code(path: str) -> dict:
    """Load source code file."""
    with open(path) as f:
        code = f.read()
    return {"code_loaded": True, "code": code, "lines": code.count("\n")}

# LLM 慢路径 — 自然语言 prompt 驱动
review = Intent(
    intent="Review the code for bugs, security issues, and style problems.",
    id="code_review",
    rule="Return dict: reviewed=True, issues (list of strings), severity (str).",
)

pipeline = load_code * review
state = pipeline(State(data={"path": "app.py"}))

if state.ok:
    for issue in state.data.get("issues", []):
        print(f"  - {issue}")
```

### 7.3 目标驱动 Agent（pursue 模式）

用 `resolve` + `pursue` 构建自动分派的目标循环：

```python
from intent_lang import intent, Intent, State, configure

configure(name="deploy-agent")

@intent()
def build() -> dict:
    """Build the project."""
    return {"built": True}

@intent()
def test() -> dict:
    """Run test suite."""
    return {"tested": True, "passed": 42}

@intent()
def deploy() -> dict:
    """Deploy to production."""
    return {"deployed": True}

goal = Intent(
    intent="Ship to production",
    produces={"built", "tested", "deployed"},
)
plan = Intent.resolve({
    "built": build,
    "tested": test,
    "deployed": deploy,
})

state = goal.pursue(plan, max_steps=10)(State())
# 自动按顺序执行 build → test → deploy
```

### 7.4 执行追溯（explain）

`explain()` 从 State 历史中追溯每个 fact 的解决过程：

```python
from intent_lang import explain

for trace in explain(state, goal.facts):
    if trace["step"] >= 0:
        print(f"  [{trace['step']}] {trace['node']} → {trace['fact']}")
    else:
        print(f"  [?] unresolved: {trace['fact']}")
```

## 8. API 速查

### 核心导出

```python
from intent_lang import (
    configure,       # 初始化运行时
    intent,          # @intent() 装饰器 / intent(prompt=...) 工厂
    action,          # intent 的别名
    get_intent,      # 从装饰函数获取 Intent 对象
    Intent,          # Intent 类
    State,           # State 类
    decompose,       # 自然语言 → fact 列表
    explain,         # State 历史追溯
    If, While, For,  # 流程控制糖衣
    Context,         # IntentContext 别名
    get_runtime,     # 获取运行时实例
)
```
