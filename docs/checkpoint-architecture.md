# Checkpoint 机制：当前架构与语义

## 语义定义

| 概念 | 含义 | 产出者 |
|------|------|--------|
| **Checkpoint** | action AI 产出的可审阅产物，`human_feedback` 字段接收反馈 | `submit_checkpoint` tool |
| **Feedback** | 对单个 checkpoint 的反馈，是 `Checkpoint.human_feedback` 字符串 | `evaluation` tool (AI) / 人类 UI |
| **Resolution** | EvalNode 的路由决策，包含 `route_target`，不属于 checkpoint 域 | EvalNode via `EvalReasoned` |

- Checkpoint 生命周期：`submitted → feedback received`（由 `human_feedback` 是否为空判定）
- Feedback 不是独立模型——是 Checkpoint 上的字符串字段
- `reviewer` 字段在 `CheckpointFeedbackEvent` 上区分 `"ai"` / `"human"`

## 层次划分

| 层次 | 包 | 职责 |
|------|-----|------|
| **FSM 引擎** | `intent_core` | 通用 pause 原语、路由、EvalNode（checkpoint 无感知） |
| **Tool 层** | `intent_claw` | Checkpoint/Feedback 工具、domain events、bridge、session 重建 |

**约束**：`intent_core` 对 `intent_claw` 零运行时 import。

## 模型位置

```
intent_claw/models/checkpoint.py        → Checkpoint, CheckpointReply, CHECKPOINTS_KEY, EvaluateMode
intent_claw/models/checkpoint_events.py → CheckpointSubmittedEvent, CheckpointFeedbackEvent
intent_claw/models/checkpoint_hooks.py  → get_checkpoint_hooks (re-export from intent_core)
intent_core/models/eval_state.py        → EvalReasoned, HitlRequestedEventData, CheckpointReply
intent_core/models/checkpoint_hooks.py  → CheckpointHooks, PersistRecordFn, FeedbackRecordFn
```

## 数据流

### Autoapprove 流程
```
Action Node
  └─ submit_checkpoint() tool
       ├─ append dict → mailbox["checkpoints"]
       ├─ publish CheckpointSubmittedEvent → Recorder → JSONL
       └─ bridge → ExecutionGraphEvent(hitl.requested) → SSE
EvalNode
  ├─ consume_pause() → None (autoapprove 不 pause)
  ├─ take_list("checkpoints") → 传递给 eval 模板
  └─ AI evaluator 调 evaluation() tool
       ├─ fuzzy match title → 写入 cp["human_feedback"]
       ├─ publish CheckpointFeedbackEvent → Recorder → JSONL
       └─ bridge → ExecutionGraphEvent(hitl.resolved) → SSE
  └─ EvalReasoned(route_target=...) → 路由
```

### HITL 流程
```
Action Node
  └─ submit_checkpoint() tool
       ├─ append dict → mailbox["checkpoints"]
       ├─ publish CheckpointSubmittedEvent → JSONL
       ├─ bridge → ExecutionGraphEvent(hitl.requested) → SSE
       └─ request_pause("Awaiting HITL feedback for ...")
EvalNode.run()
  └─ consume_pause() → 有值 → raise SUSPENDED → 执行暂停

--- 人类审批 ---

POST /workspaces/{name}/trigger (metadata.resolve_id = entity_id)
  └─ _publish_resume_resolved()
       ├─ publish CheckpointFeedbackEvent(reviewer="human") → JSONL
       └─ publish ExecutionGraphEvent(hitl.resolved) → SSE + JSONL
  └─ executor _load_state()
       ├─ _all_checkpoint_submitted() → 读 CheckpointSubmittedEvent JSONL
       ├─ _all_checkpoint_feedback() → 读 CheckpointFeedbackEvent JSONL
       └─ 按 entity_id 配对 → 重建 checkpoint dicts with human_feedback
  └─ EvalNode 正常运行 → 路由
```

## 本轮重构变更摘要

### 第一轮：FSM 解耦（9 Phases）
1. `IntentContext` 新增通用 `request_pause()`/`consume_pause()` 机制
2. 新建 `CheckpointSubmittedEvent` + `CheckpointFeedbackEvent`（替代 3 个 internal events）
3. Tools 重构：`submit_checkpoint` 发布 domain event + 调 `request_pause()`；`evaluation` 内联 feedback 匹配
4. EvalNode 精简：809→476 行，删除所有 checkpoint 方法，仅保留路由逻辑
5. Executor resume 改用 raw dict，新增 `MailboxWriteEvent` 替代 `CheckpointReviewSubmittedEvent`
6. Bridge 简化：2 个 subscriber（submitted→hitl.requested, feedback→hitl.resolved）
7. 模型迁移：`Checkpoint`/`CheckpointReply`/`CHECKPOINTS_KEY`/`EvaluateMode` 移至 `intent_claw`
8. `CheckpointReview` 模型删除（"Review" 概念消除，统一为 "Feedback"）
9. `internal.py` 删除，`events/__init__.py` 移除 internal 引用

### 第二轮：技术债务清理
1. JSONL 解析改读 domain events（`CheckpointSubmittedEvent`/`CheckpointFeedbackEvent`），消除 `data.data` 双层嵌套
2. 消除 `inner` 变量（session_service.py, manager.py, trace.py, eval_state.py）
3. 消除 `isinstance(raw, dict)` 防御性守卫
4. 消除 `str(x or "")` 防御性转换
5. 提取 `_find_checkpoint_by_title()` helper 消除重复匹配逻辑
6. `HitlRequestedEventData.from_event_record_data()` 简化为单格式解析
7. HITL resume 路径增发 `CheckpointFeedbackEvent(reviewer="human")`
8. Session 重建支持 domain events（保留 legacy ExecutionGraphEvent 兼容）
