# Event System 使用指南

`intent_core` 的事件系统基于 `EventBus` 实现，支持两种消费模式：

- **回调模式（push）**：通过 `subscribe` / `listen` 注册 handler，事件到达时自动调用
- **流式模式（pull）**：通过 `stream()` 获取异步迭代器，使用 `async for` 逐个拉取

`EventBus` 支持 `async with` 管理生命周期。

## 快速开始

```python
from intent_core import GraphRunner, EventBus
from intent_core.models import NodeStartEvent, ExecutionCompleteEvent

executor = GraphRunner(graph_path="apg.yaml")

async with executor.event_bus as bus:
    bus.subscribe(NodeStartEvent, lambda e: print(f"Node: {e.node_name}"))
    bus.subscribe(ExecutionCompleteEvent, lambda e: print(f"Done: {e.success}"))
    await executor.execute()
# 退出 async with 后自动 shutdown + clear
```

也可以手动创建 EventBus 并注入：

```python
async with EventBus() as bus:
    executor = GraphRunner(graph_path="apg.yaml", event_bus=bus)
    bus.subscribe(ExecutionCompleteEvent, lambda e: print(e.success))
    await executor.execute()
```

> `GraphRunner.execute()` 内部也会调用 `shutdown()`，`async with` 退出时的二次调用是安全的（幂等）。

## 回调模式（push）

### 订阅特定类型

```python
from intent_core.models import NodeStartEvent, ExecutionCompleteEvent

event_bus.subscribe(NodeStartEvent, lambda e: print(f"Node: {e.node_name}"))
event_bus.subscribe(ExecutionCompleteEvent, lambda e: print(f"Done: {e.success}"))
```

### 订阅所有事件

```python
def on_any_event(event):
    print(f"[{type(event).__name__}] {event.model_dump()}")

event_bus.subscribe_all(on_any_event)
```

### 装饰器订阅

```python
@event_bus.listen(NodeStartEvent, NodeOutputEvent)
async def on_node(event):
    if isinstance(event, NodeStartEvent):
        print(f"Start: {event.node_name}")
    elif isinstance(event, NodeOutputEvent):
        print(f"Output: {event.node_id}")

# 不传参数 = 订阅所有事件
@event_bus.listen()
def on_all(event):
    print(type(event).__name__)
```

### 按基类过滤

所有事件继承自四个基类，可以利用 `isinstance` 按分组过滤：

```python
from intent_core.models.event import RuntimeEvent, AgentEvent

def on_runtime_only(event):
    if isinstance(event, RuntimeEvent):
        print(f"Runtime: {type(event).__name__}")

event_bus.subscribe_all(on_runtime_only)
```

## 流式模式（pull）

通过 `event_bus.stream()` 获取异步迭代器，使用 `async for` 逐个拉取事件：

```python
# 消费所有事件
async for event in event_bus.stream():
    print(type(event).__name__)

# 只消费特定类型
async for error in event_bus.stream(event_type=ErrorEvent):
    print(error.message)

# 自定义过滤器
async for event in event_bus.stream(filter=lambda e: isinstance(e, RuntimeEvent)):
    print(event)
```

`stream()` 返回 `EventStream` 对象，支持 `async with` 自动清理：

```python
async with event_bus.stream() as stream:
    async for event in stream:
        print(event)
```

> `EventStream` 从 `intent_core` 导出，可用于类型注解。

## 取消订阅与关闭

```python
# 取消特定订阅
event_bus.unsubscribe(NodeStartEvent, handler)

# 取消全局订阅
event_bus.unsubscribe_all(handler)

# 清空所有订阅
event_bus.clear()

# 优雅关闭（等待队列处理完毕）
await event_bus.shutdown()
```

> `GraphRunner.execute()` 结束时会自动调用 `shutdown()`，通常不需要手动关闭。

## 事件层次（Event Hierarchy）

事件按粒度分为三层，便于过滤与理解执行流：

| 层级 | 粒度 | 职责 | 典型事件 |
|------|------|------|----------|
| **Execution（一次执行）** | 一次 executor 跑图 | 本次运行的边界、所用 pattern（graph_name/graph_definition）、最终结果 | ExecutionStartEvent, ExecutionCompleteEvent, ExecutionResultEvent |
| **起始节点 + Node** | 起始节点与各 APG 节点 | 起始节点（入口意图解析）的起止；各节点的起止、输入、输出 | IntentNodeStartEvent, IntentNodeResultEvent；NodeStartEvent, NodeInputEvent, NodeOutputEvent |
| **Conversation / Turn** | 单次节点执行内的一轮轮 LLM 对话 | 轮次起止、消息与 part 流式（由 executor 在跑该节点时发布） | ConversationTurnStartEvent, MessageStartEvent, *PartEvent, ConversationTurnCompleteEvent |

层级关系：**Execution → Node → Conversation/Turn**。Conversation 事件在 **Node 之下**：一次 Node 执行（NodeStart → … → NodeOutput）中，executor 调用 LLM 时会产生一轮或多轮对话（例如多轮 tool call），每轮对应 ConversationTurnStart → Message/Part 流 → ConversationTurnComplete。

- **Execution 含义**：表示**一次 executor 的执行**（跑一次某个 APG），不是「pattern 本身」。Pattern/APG 是图定义；Execution 是「用该图跑完这一趟」的生命周期。ExecutionStartEvent 会带上 graph_name / graph_definition，说明「这次执行」跑的是哪个图。

- **起始节点（IntentNode）**：Supervisor FSM 的入口节点，负责接收自然语言输入并执行入口 Intention（意图解析）。仅当执行到该 FSM 节点时发出 IntentNodeStartEvent / IntentNodeResultEvent（代码与文档中曾用 World* 命名，已统一为 IntentNode 语义）。
- **IntentNode 与 Node***：起始节点内部会执行一个 APG 节点（entry），事件顺序为 IntentNodeStartEvent → NodeStartEvent → NodeInputEvent → … → NodeOutputEvent → IntentNodeResultEvent。
- **NodeStartEvent**：同时承载「节点开始」与「步骤进度」；step/total、prev_node/next_node 仅 intent_core 步进时有值，intent_lang 快速路径等可能为 0/None。

**Execution 与 Node 为何分开？** 二者虽同属运行时，但粒度与用途不同，保持分离更合适：
- **Execution**：表示**一次 executor 跑图**的边界；一次执行 1 个 Start + 1 个 Complete + 1 个 Result，承载「本次运行」的 session、context_file、node_responses 等汇总；消费方多为 replay、CLI 收尾、持久化。
- **Node**：表示本次执行中**每个 APG 节点**的起止与 IO；一次执行对应 N 个节点 × (Start/Input/Output)；消费方多为 TUI 进度、tracer、intent-claw 聚合。  
合并会混淆 1:N 的基数，且 payload 差异大（ExecutionResult 重、NodeStart 轻），故不合并。

## 事件一览

所有事件从 `intent_core.models` 导入。

### 事件基类

| 基类 | event_type | 说明 |
|------|-----------|------|
| `RuntimeEvent` | `runtime` | 运行时事件，会记录到 context |
| `AgentEvent` | `agent` | Agent 对话事件，会记录到 context |
| `ParserEvent` | `parser` | 解析器事件，不记录 |
| `CompilerEvent` | `compiler` | 编译器事件，不记录 |

### 执行生命周期事件（RuntimeEvent）

| 事件 | 说明 |
|------|------|
| `ExecutionStartEvent` | 执行开始，包含图名称和总步骤数 |
| `ExecutionCompleteEvent` | 执行完成，包含成功/失败状态 |
| `ExecutionResultEvent` | 执行结果，包含完整输出、执行路径、节点响应 |

### 节点事件（RuntimeEvent）

| 事件 | 说明 |
|------|------|
| `NodeStartEvent` | 节点开始执行（含 step/total、可选 prev_node/next_node，替代原 StepUpdateEvent） |
| `NodeInputEvent` | 节点输入（编译后的 prompt） |
| `NodeOutputEvent` | 节点输出（AgentResponse） |

### 起始节点事件（IntentNode，RuntimeEvent）

| 事件 | 说明 |
|------|------|
| `IntentNodeStartEvent` | 起始节点开始处理用户意图 |
| `IntentNodeResultEvent` | 起始节点处理结果 |

### 错误事件（RuntimeEvent）

| 事件 | 说明 |
|------|------|
| `ErrorEvent` | 系统错误，包含错误类别和堆栈 |
| `RaiseEvent` | 可控异常（路径耗尽、提前退出等） |
| `PanicEvent` | 不可恢复异常（定义错误、安全违规等） |

### 控制事件（RuntimeEvent）

| 事件 | 说明 |
|------|------|
| `UserAbortEvent` | 用户中止执行 |
| `SkipNodeEvent` | 跳过节点 |
| `PauseProgressEvent` | 暂停进度 |
| `ResumeProgressEvent` | 恢复进度 |

### Agent 对话事件（AgentEvent）

| 事件 | 说明 |
|------|------|
| `ConversationTurnStartEvent` | 对话轮次开始 |
| `ConversationTurnCompleteEvent` | 对话轮次完成，包含 token 统计 |
| `MessageStartEvent` | 单条消息开始 |
| `ModelRequestEvent` | 模型请求消息（包含所有 parts） |
| `ModelResponseEvent` | 模型响应消息（包含所有 parts） |
| `ModelResponseCompleteEvent` | 模型响应完成 |

### Agent Part 事件（AgentEvent）

| 事件 | 说明 |
|------|------|
| `SystemPromptPartEvent` | 系统提示词 |
| `UserPromptPartEvent` | 用户提示词 |
| `TextPartEvent` | 文本响应 |
| `ToolCallPartEvent` | 工具调用 |
| `ToolReturnPartEvent` | 工具返回结果 |
