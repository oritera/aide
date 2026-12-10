# Checkpoint 与 EvalNode 语义规范

> 本文档定义 checkpoint 机制的核心语义，是代码实现的唯一权威依据。
> 当前代码中与本文档冲突之处均为待修复的偏差。

---

## 1. 核心概念

### 1.1 Checkpoint（检查点）

Checkpoint 是 **action 节点在执行过程中产出的、需要被 review 的制品**。它是一份结构化记录：

- `kind`: 检查点类型（如 plan、review、critique）
- `title`: 短标题
- `content`: Markdown 内容
- `options`: 给 reviewer 的可选按钮标签（纯文本，无结构化语义）
- `source_node_id`: 产出该 checkpoint 的 action 节点 ID
- `human_feedback`: **human review 的反馈内容，唯一可信的 review 来源**

**关键约束**：
- 一个 action 节点可以产出 **多个** checkpoint。
- Checkpoint 由 action 节点内的 LLM 通过 `submit_checkpoint()` 工具提交。
- Checkpoint 本身**不中断** action 的执行。LLM 调用 `submit_checkpoint()` 后可以继续工作。

### 1.2 Review（审查）

Review 是对 checkpoint 的批复意见，**来源只有 human**。

- 在 HITL 模式下，当 action 完成并进入 EvalNode 后，如果存在未 review 的 checkpoint，执行挂起，等待 human 通过 UI/TUI 提交反馈。
- Human 反馈写入对应 checkpoint 的 `human_feedback` 字段。
- **AI 不代审**。不存在 `evaluation()` 工具，EvalNode 的 AI 不会、也不能调用任何工具来"批准"或"驳回" checkpoint。

### 1.3 HITL（Human-In-The-Loop）

HITL 是一个**对 LLM 透明的硬机制**：

- LLM 在 action 阶段调用 `submit_checkpoint()` 时，不知道这会触发 HITL pause。
- LLM 在 EvalNode 阶段评估时，如果 checkpoint 未 review，EvalNode 直接挂起，不会把"等待 review"这件事暴露给 LLM。
- Resume 后，EvalNode 再次运行，此时 checkpoint 已带有 `human_feedback`，AI 基于这些 feedback 做路由决策。

### 1.4 EvalNode（评估节点）

EvalNode 的职责是**基于 action 结果和 checkpoint 状态做路由决策**。它只做两件事：

1. **挂起判定**（HITL gate）：如果 mode == hitl 且存在 `human_feedback` 为空的 checkpoint，挂起执行。
2. **路由决策**：在以下两种情况下做路由：
   - autoapprove 模式：直接基于 checkpoint 内容 + action 结果做路由。
   - hitl 模式且所有 checkpoint 已 review：基于 checkpoint 内容 + human feedback + action 结果做路由。

EvalNode **不产 checkpoint**，**不 review checkpoint**，**不修改 checkpoint 状态**。

---

## 2. 生命周期（Lifecycle）

### 2.1 标准流程（HITL 模式）

```
ActionNode 执行
  ├─ LLM 调用 submit_checkpoint(kind, title, content) → checkpoint 进入待审队列
  ├─ LLM 继续工作（可能再 submit 多个）
  └─ action 完成

RunNode
  └─ 不做任何 checkpoint 检查，直接进入 EvalNode

EvalNode
  ├─ 发现存在未 review 的 checkpoints
  ├─ mode == hitl
  └─ 挂起（RaiseReason.SUSPENDED）

[外部 human 通过 UI/TUI review]
  └─ human feedback 回填到对应 checkpoint

Resume
EvalNode（再次运行）
  ├─ 发现所有 checkpoints 已 review
  ├─ 基于 checkpoint + human_feedback + action_result 做路由决策
  ├─ 将 review 意见（human_feedback）注入下一个 action 的上下文
  └─ 返回 RunNode / EndNode
```

### 2.2 Autoapprove 模式

```
ActionNode 执行
  ├─ LLM 调用 submit_checkpoint(...)
  └─ action 完成

RunNode → EvalNode

EvalNode
  ├─ mode == autoapprove
  ├─ 不挂起
  ├─ 基于 checkpoint 内容 + action_result 做路由决策
  ├─ 将 checkpoint 内容作为上下文注入（可选，见 §3.4）
  └─ 返回 RunNode / EndNode
```

### 2.3 无 Checkpoint 的情况

EvalNode 收到空 checkpoints 列表时，直接基于 action_result 做路由决策，不挂起。

---

## 3. 语义细节

### 3.1 多 Checkpoint 的处理

- 一个 action 可以产出 N 个 checkpoint。
- HITL 挂起时，必须等待**所有**未 review 的 checkpoint 都收到 human feedback 才能 resume。
- Resume 后，EvalNode 的 prompt 中应包含所有 checkpoint 的 `title`、`content` 和 `human_feedback`。

### 3.2 Checkpoint 的"已 review"判定

唯一判定条件：`checkpoint.human_feedback` 为非空字符串。

- 空字符串 `""` → 未 review
- 任何非空字符串（包括 `"通过"`、`"需要修改：..."`）→ 已 review

### 3.3 Review 意见带入下一个 Action 的上下文

EvalNode 完成评估后，必须将 checkpoint 的 review 意见传递给下一个 action 节点。传递方式：

- 写入 `apg_context.heap["checkpoint_reviews"]`，格式为 `list[dict]`：
  ```python
  [
    {
      "node_id": checkpoint.source_node_id,
      "title": checkpoint.title,
      "feedback": checkpoint.human_feedback,
    }
  ]
  ```
- 或者由 PromptCompiler 的某个 Section 自动从 `apg_context.mailbox[CHECKPOINTS_KEY]` 读取并渲染到 action prompt。

**优先方案**：PromptCompiler 的 `TurnContextSection` 或新增轻量 Section 自动读取 resolved checkpoints 并注入 action prompt。这样 EvalNode 不需要显式写 heap，减少耦合。

### 3.4 HITL 对 LLM 的透明性

**Action 阶段**：
- prompt 中不提及 HITL 机制。
- `submit_checkpoint()` 的 docstring 只描述为"提交一个可审查的制品"，不说明会触发暂停。

**EvalNode 阶段**：
- prompt 中不提及"挂起"、"等待 human review"等概念。
- 未 review 时不渲染 prompt（因为已经挂起了）。
- Resume 后渲染的 prompt 中，checkpoint 的 `human_feedback` 作为正常上下文呈现，不特殊标注为"human review"。

---

## 4. 与当前代码的偏差

| 偏差 | 当前代码 | 规范要求 | 修复方向 |
|---|---|---|---|
| **AI 代审** | 存在 `evaluation()` 工具；EvalNode drain `CHECKPOINT_REVIEWS_KEY` 并将 AI review 回填到 `human_feedback`；dialectics.md 提示 AI 调用 `evaluation()` | 不存在 AI 代审；`human_feedback` 只由 human 写入 | **删除 `evaluation()` 工具**；删除 EvalNode 中的 review drain 逻辑；删除 `CHECKPOINT_REVIEWS_KEY` |
| **RunNode 提前挂起** | RunNode 的 `_check_hitl_suspend()` 在 action 完成后直接 raise SUSPENDED，不进入 EvalNode | RunNode 总是完成 action 并进入 EvalNode | **将挂起逻辑从 RunNode 移到 EvalNode** |
| **HITL 对 LLM 不透明** | dialectics.md 明确告诉 AI "Use `python_exec` to run `evaluation(...)`" | HITL 对 LLM 透明；EvalNode prompt 不提及 review 工具 | **重写 dialectics.md**；删除 eval toolset 的 tool 注册 |
| **Review 意见未带入 action 上下文** | EvalNode 只负责路由，未将 human feedback 注入后续 action prompt | EvalNode 完成后，review 意见应出现在下一个 action 的 prompt 中 | **PromptCompiler 增加 checkpoint review section**，或 EvalNode 写 heap |
| **Autoapprove 的语义混淆** | 当前 autoapprove 模式下 EvalNode 仍调用 `evaluation()` 做 AI review | autoapprove 模式下不做 review，直接路由 | **删除 autoapprove 路径中的 evaluation 调用** |

---

## 5. 收敛后的架构

### 5.1 组件职责

| 组件 | 职责 | 不做什么 |
|---|---|---|
| **ActionNode / RunNode** | 执行 action，允许 LLM 调用 `submit_checkpoint()` | 不检查 checkpoint 状态，不挂起 |
| **EvalNode** | 接收 checkpoints，判定是否挂起（hitl），做路由决策 | 不修改 checkpoint 状态，不调用 review 工具 |
| **CheckpointMailbox**（新增） | 管理 checkpoint 的收集、恢复、查询、向 prompt 注入 | 不做路由决策，不直接挂起（只提供 `is_pending()` 查询） |
| **HITL Service**（外部） | 接收 `hitl.requested` 事件，展示 UI，接收 human 反馈，调用 `resolve_record` | 不修改 FSM 状态 |
| **Resume Loader** | 从 JSONL 恢复 checkpoint 状态，回填 `human_feedback` | 不做路由决策 |

### 5.2 关键删除清单

1. **`evaluation()` 工具**（`intent_claw/tools/checkpoint.py` 和 `resources/tools/checkpoint/checkpoint.py`）
2. **`CHECKPOINT_REVIEWS_KEY`**（`intent_core/models/constants.py`）
3. **`CheckpointReviewSubmittedEvent`**（`intent_core/models/events/control.py`）
4. **`CheckpointReview` 模型**（`intent_core/models/eval_state.py`）——如果仅被 AI review 使用，可删除；如果 human review 也需要结构化回复，则保留但改名
5. **EvalNode 中的 review drain 逻辑**（`_ai_evaluate()` 底部 20+ 行）
6. **`_publish_ai_review_resolved()`**（EvalNode 静态方法）
7. **RunNode 的 `_check_hitl_suspend()`**（或将其简化为无条件返回 EvalNode）
8. **dialectics.md 中提及 `evaluation()` 的段落**

### 5.3 关键保留清单

1. **`submit_checkpoint()` 工具** —— action 阶段产 checkpoint 的唯一入口
2. **`Checkpoint` 模型** —— 核心数据结构
3. **`CHECKPOINTS_KEY`** —— mailbox key（但封装在 CheckpointMailbox 内，不对外暴露）
4. **`hitl.requested` / `hitl.resolved` 事件** —— 与外部系统的契约
5. **`CheckpointHooks`** —— `persist_record` / `resolve_record` 的注册机制

---

## 6. EvalNode 收敛后的伪代码

```python
class EvalNode(BaseNode):
    async def run(self, ctx):
        state = ctx.state
        action_node = state.current_apg_node
        action_result = state.last_result()
        edges = state.apg_graph.get_outgoing_edges(action_node.id)

        mailbox = ctx.deps.checkpoint_mailbox
        checkpoints = mailbox.get_checkpoints_for_node(action_node)
        mode = mailbox.effective_mode(action_node)

        # 1. HITL gate: 如果存在未 review 的 checkpoint 且 mode == hitl，挂起
        if mode == "hitl" and mailbox.has_unresolved(checkpoints):
            mailbox.mark_suspended(action_node, checkpoints)
            raise RaiseException.create(
                reason=RaiseReason.SUSPENDED,
                execution_summary="Awaiting human review...",
                node_id=action_node.id,
                node_name=action_node.name,
            )

        # 2. 路由决策（prompt 中包含 checkpoints + human_feedback）
        eval_response = await self._ai_evaluate(
            ctx, state, action_node, action_result, edges,
            checkpoints=checkpoints,
        )

        route_target = self._extract_route(eval_response, edges)

        # 3. 将 review 意见注入下一个 action 的上下文
        mailbox.inject_reviews_into_context(checkpoints)

        # 4. 路由
        return self._route_to(state, edges, route_target)
```

**RunNode 收敛后的伪代码**：

```python
class RunNode(BaseNode):
    async def run(self, ctx):
        state = ctx.state
        apg_node = state.current_apg_node
        agent_response = await state.run_action_node(ctx, apg_node, ...)
        state.push_result(agent_response)

        if apg_node.type.value == "result":
            return EndNode()

        # 无条件进入 EvalNode，checkpoint 检查在 EvalNode 内完成
        return EvalNode()
```

---

## 7. Prompt 调整

### eval_review 模板（Resume 后）

```markdown
You decide which route this action should take next.

## Previous Action Result
{{ action_message }}

## Checkpoints
{% for cp in checkpoints %}
### {{ cp.title }} ({{ cp.kind }})
{{ cp.content }}

{% if cp.human_feedback %}
**Feedback**: {{ cp.human_feedback }}
{% endif %}
{% endfor %}

## Available Routes
{{ routes }}

State your chosen route_target clearly in your response.
```

**关键变化**：
- 删除所有提及 `evaluation()` 的内容。
- `human_feedback` 作为正常上下文呈现，不标注为"review"。

---

## 8. 一句话总结

**Checkpoint 是 action 的产物，review 是 human 的特权，EvalNode 是 checkpoint 的消费者而非管理者，HITL 是 EvalNode 的挂起逻辑而非 action 的中断逻辑。**
