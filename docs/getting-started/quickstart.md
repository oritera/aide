# Quick Start

## 安装

### 通过 pip 直接从 GitHub 安装

```bash
# 需要 Python 3.11+ 与 git（MTP 依赖会自动从 GitHub 安装）
pip install "git+https://github.com/oritera/aide.git"

# 可选：包含实验性 intent-lang DSL
pip install "aide[experimental] @ git+https://github.com/oritera/aide.git"
```

### Linux / macOS / WSL（源码开发安装）

```bash
git clone https://github.com/oritera/aide.git
cd aide
make install
source .venv/bin/activate

# 可选：安装 IOA CLI（需 Go 1.22+）
make install-ioa

# 可选：安装实验性 intent-lang DSL
make install-experimental
```

### Windows PowerShell（源码开发安装）

```powershell
git clone https://github.com/oritera/aide.git
cd aide

Set-ExecutionPolicy -Scope Process Bypass
.\install.ps1

# 可选：包含实验性 intent-lang DSL / IOA CLI
.\install.ps1 -WithExperimental
.\install.ps1 -WithIoa

# 开发模式（含测试工具）
uv pip install --python .\.venv\Scripts\python.exe -e ".[dev]"
```

### Docker 部署

```bash
cp .env.example .env

# Gateway 模式（HTTP/WebSocket API 服务）
docker compose up aide-gateway

# Worker 模式（任务执行器）
docker compose up aide-worker

# 或直接拉取 GHCR 镜像
docker run --rm -p 8000:8000 \
  -v "$PWD:/workspace" -v aide-data:/data \
  --env-file .env ghcr.io/oritera/aide:latest
```

要求 Python >= 3.11。

## 配置 LLM

```bash
aide config --init
```

或手动创建 `aide.yaml`：

```yaml
provider:
  provider: openai        # openai / anthropic
  model: gpt-4o           # 模型名称
  api_key: sk-xxx         # API Key
  base_url: https://...   # 可选，自定义 endpoint
```

配置文件搜索路径（按优先级）：
1. `./aide.yaml`
2. `./.aide/aide.yaml`
3. `~/.aide/aide.yaml`

也可以通过环境变量覆盖，参见 `.env.example`。

---

## 方式一：intent-lang DSL（20 行通用 Agent）`[Experimental]`

> **注意**：intent-lang DSL 处于实验阶段，API 可能发生变化。

```python
"""my_agent.py — 用自然语言驱动的通用 AI Agent."""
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

运行过程：
1. `State(intent=...)` 将自然语言目标分解为一组事实（fact）
2. `goal - state` 计算尚未满足的事实（匮乏）
3. 循环中对每个缺失事实施加 `Intent`，由 LLM 执行
4. 每次执行后事实集合更新，直到所有目标事实满足

更多 DSL 用法见 [intent-lang 使用指南](../intent-lang/guide.md)。

---

## 方式二：APG Pattern（YAML 图执行）

### 最简用法

```python
import asyncio
from intent_core import GraphRunner

result = asyncio.run(GraphRunner(graph_path="path/to/apg.yaml").execute())
```

### 带参数执行

```python
from intent_core import GraphRunner, IntentInput

executor = GraphRunner(graph_path="resources/patterns/ralphloop.yaml")
result = await executor.execute(
    IntentInput(user_intent="分析这段文本：AI正在改变世界")
)

print(result.data)            # 结构化输出
print(result.execution_path)  # 执行路径
print(result.error)           # None 表示成功
```

### 通过 CLI 运行

```bash
aide pattern run resources/patterns/ralphloop.yaml "AI正在改变世界"
```

### YAML Pattern 结构

```yaml
name: my_workflow
version: 1.0.0

nodes:
  - id: start
    type: intention          # intention / action / evaluation / result
    name: 接收输入
    prompt: |
      从用户输入中提取查询参数。
    edge:
      - to: process
        condition: 输入已接收    # 自然语言条件

  - id: process
    type: action
    name: 处理请求
    prompt: |
      处理查询并返回结果。
```

节点类型：
- **intention** — 意图理解，解析用户输入
- **action** — 执行动作，调用工具或生成内容
- **evaluation** — 评估决策，决定流程走向
- **result** — 返回最终结果

更多细节见 [APG 设计文档](../intent-core/apg-design.md)。

---

## 方式三：aide CLI 交互

```bash
# 交互式对话
aide chat --workspace ./my-workspace

# 恢复已有会话
aide chat --session "project:task-42" --message "继续上次的分析"

# 管理会话
aide session list
aide session show <session-id>
aide session watch --workspace ./my-workspace

# 启动 HTTP Gateway
aide gateway --workspace ./my-workspace --port 8000
```

完整命令参考见 [aide CLI](../aide/cli-reference.md)。

---

## 公共 API 参考

### intent-lang

```python
from intent_lang import (
    configure,       # 初始化运行时
    intent,          # @intent() 装饰器
    Intent,          # Intent 类（动态 / LLM 执行）
    State,           # State 类（事实集合）
    If, While, For,  # 流程控制
    decompose,       # 自然语言 → fact 列表
    explain,         # State 历史追溯
)
```

### intent-core

```python
from intent_core import (
    APGParser,        # YAML 解析器
    GraphRunner,   # 核心执行器
    EventBus,         # 异步事件总线
    config_manager,   # 全局配置管理器
)
```

---

## 下一步

- [intent-lang 使用指南](../intent-lang/guide.md) — 完整 DSL 文档
- [APG 设计文档](../intent-core/apg-design.md) — 深入理解图执行
- [intent-claw 文档](../intent-claw/README.md) — Workspace、Session、Channel 编排

