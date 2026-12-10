# Prompt Construction

本文档描述 prompt 构造系统的完整架构、编译流程和设计规则。

## 核心原则

1. **Pydantic model 是数据源**，XML/Markdown/JSON 是渲染视图。
2. **XML tag 即结构边界**，section 内容不使用 markdown heading（`##`/`###`）。
3. **`intent_core` 不依赖 `intent_claw`**，workspace 特有逻辑通过 `extra_sections` 注入。
4. prompt 文件必须先登记到 `resources.py`，不能靠目录扫描"自动生效"。

## 1. 两层架构

```text
intent_core.prompting (编译原语):
  PromptSection (BaseModel)     — build(ctx) → str，返回 section 纯文本
  PromptCompiler (BaseModel)    — 持有 sections 列表，compile(ctx) → XML
  BuiltSection (BaseModel)      — name + text + priority + merge_mode
  XmlPromptRenderer             — sort by priority → merge by name → <prompt>XML</prompt>
  PromptCompileContext           — 统一编译上下文（common + claw + APG 字段）

intent_core.runtime.compiler (section 工厂):
  create_chat_compiler()        — TurnContext + Media + UserMessage
  create_apg_compiler()         — ApgNode + UserIntent + TurnContext + Heap + Routes

intent_claw.agent.context (system prompt):
  ContextBuilder                — 组装 system_compiler + user_compiler

intent_claw.agent.sections (APG workspace sections):
  ApgTaskDocSection, DelegationBriefSection, ApgBoundPromptSection,
  SubagentGuidanceSection, ApgSkillSummarySection
```

## 2. 三条编译管线

### 2.1 System Prompt（ContextBuilder → system_compiler）

给 LLM 的 system message，每个 session 编译一次。

```xml
<prompt>
  <identity>       ... identity_claw.md 内容 ...          </identity>
  <workspace-files> ... AGENTS.md / SOUL.md 等文件内容 ... </workspace-files>
  <skills>         ... 可用 skills 列表 + active skills ... </skills>
  <memory>         ... memory context ...                   </memory>
  <environment>    ... 工具提示 + 路径 + session 元数据 ... </environment>
  <checkpoint-state> ... HITL checkpoint 恢复状态 ...      </checkpoint-state>
</prompt>
```

| Section | Priority | Class | 内容 |
|---------|----------|-------|------|
| `identity` | 10 | `IdentitySection` | file-backed identity prompt |
| `workspace-files` | 40 | `WorkspaceFilesSection` | AGENTS.md, SOUL.md 等 workspace 文件 |
| `skills` | 55 | `SkillsSection` | 可用 skills 列表 + always-on skill 内容 |
| `memory` | 65 | `MemorySection` | memory context |
| `environment` | 80 | `EnvironmentSection` | 工具可用性、cwd、session/channel 元数据 |
| `checkpoint-state` | 88 | `CheckpointStateSection` | pending checkpoint/HITL 恢复状态 |

### 2.2 Chat User Prompt（ContextBuilder → user_compiler）

给 LLM 的 user message 包装，每个 turn 编译一次。

```xml
<prompt>
  <turn-context>  ... 时间、binding、scope ...  </turn-context>
  <media>         ... 附件媒体摘要 ...           </media>
  <user-message>  ... 用户消息本体 ...           </user-message>
</prompt>
```

| Section | Priority | Class | 内容 |
|---------|----------|-------|------|
| `turn-context` | 10 | `TurnContextSection` | 时间、binding state、context scope |
| `media` | 20 | `ChatMediaSummarySection` | 附件媒体列表 |
| `user-message` | 30 | `ChatUserMessageSection` | 用户原始消息 |

### 2.3 APG Node Prompt（create_apg_compiler + claw extra_sections）

Pattern 执行中每个 node 的 prompt，每步编译一次。

```xml
<prompt>
  <node>             ... 节点名称 + 目标 prompt ...       </node>
  <task-md>          ... task 文档 ...                     </task-md>
  <delegation-brief> ... 父 agent 委托上下文 ...           </delegation-brief>
  <bound-prompts>    ... node 绑定的 prompt 资源 ...       </bound-prompts>
  <user-intent>      ... 用户意图 ...                      </user-intent>
  <turn-context>     ... 时间、trigger ...                 </turn-context>
  <heap>             ... heap 变量 key: value 列表 ...     </heap>
  <routes>           ... 出边条件列表 ...                  </routes>
  <subagent-guidance> ... subagent 使用指南 ...            </subagent-guidance>
  <available-skills>  ... node/graph 绑定的 skills ...    </available-skills>
</prompt>
```

| Section | Priority | Class | 来源 |
|---------|----------|-------|------|
| `node` | 10 | `ApgNodeSection` | core |
| `task-md` | 20 | `ApgTaskDocSection` | claw extra |
| `delegation-brief` | 25 | `DelegationBriefSection` | claw extra |
| `bound-prompts` | 30 | `ApgBoundPromptSection` | claw extra |
| `user-intent` | 35 | `ApgUserIntentSection` | core |
| `turn-context` | 50 | `TurnContextSection` | core (include_binding=False) |
| `heap` | 70 | `HeapSection` | core |
| `routes` | 130 | `RoutesSection` | core |
| `subagent-guidance` | 135 | `SubagentGuidanceSection` | claw extra |
| `available-skills` | 140 | `ApgSkillSummarySection` | claw extra |

Priority 布局遵循 transformer U-shaped attention：
- **HEAD (primacy)**: node identity, task doc, user intent — 最重要的上下文
- **MID (lost zone)**: turn context, heap — 参考数据
- **TAIL (recency)**: routes, skills — 行动引导

## 3. 数据表现规则

### 3.1 给 LLM：XML

Section 输出纯文本，由 `XmlPromptRenderer` 包装为 XML tag：

```xml
<section-name>
  纯文本内容，不含 markdown heading
  - bullet list 保留（内容格式，非结构标记）
</section-name>
```

**禁止**在 section `build()` 中使用 `##`/`###` heading — XML tag name 已经是结构边界。

### 3.2 给用户：Markdown

面向用户的展示（CLI、Web UI、日志）使用 markdown 格式。

### 3.3 内部：Pydantic Model

- `PromptCompileContext` — 编译上下文，typed fields
- `ClawContext` — claw 特有的 typed 上下文（替代 untyped `extra` dict）
- `BuiltSection` — 编译产物

## 4. ClawContext 类型化上下文

`PromptCompileContext.claw` 字段持有 `ClawContext` model，替代之前的 `extra: dict[str, Any]`。

```python
class ClawContext(BaseModel):
    current_channel: str
    current_session_id: str
    current_bound_workspace: str
    request_metadata: RuntimeMap
    binding_meta: BindingMeta | None
    prompt_resource_root: Path | None
    workspace_name: str

    # Derived accessors
    context_scope: str         # from binding_meta or request_metadata
    binding_required: bool     # from binding_meta or request_metadata
    bound_workspace: str       # resolved binding name
```

Section 通过 `ctx.claw.field` 访问，不再使用 `ctx.extra.get("key")` + `cast()`。
`intent_core` 只依赖 `PromptCompileContext` 上声明的 core-owned protocol，不 runtime import `intent_claw`。

## 5. Prompt 文件管理

### 5.1 文件分类

`resources/prompts/` 下的 prompt 分两类：

- **system_asset** — 由 `ContextBuilder` 直接读取为 system prompt section（当前只有 `identity_claw.md`）
- **template** — 通过 `render_prompt(...)` Jinja2 渲染（workspace_identity, project_context, task_default, memory_consolidation, hitl_ask_human, subagent_guidance）

登记在 `src/intent_claw/agent/resources.py`。

### 5.2 覆盖优先级

所有 prompt 查找顺序：

1. `{config_root}/prompts` — workspace-local override
2. `{resource_root}/prompts` — managed prompt override
3. `resources/prompts` — builtin fallback

### 5.3 Managed Prompt

只有 `resources.py` 中 `managed=True` 的 prompt 会被 seed 到 `{resource_root}/prompts`。

## 6. core / claw 分工

| 模块 | 职责 |
|------|------|
| `intent_core.prompting` | PromptSection, PromptCompiler, XmlPromptRenderer |
| `intent_core.runtime.compiler` | Chat + APG section 定义和工厂函数 |
| `intent_claw.agent.context` | System prompt section 定义 + ContextBuilder |
| `intent_claw.agent.sections` | APG workspace extra sections |
| `intent_claw.agent.types` | ClawContext typed model |
| `intent_claw.agent.resources` | Prompt inventory + 文件查找 + Jinja2 渲染 |

## 7. 维护规则

- 新增 prompt 文件时，必须同步登记 `resources.py`
- 若一个 prompt 没有源码消费者，就不应保留在 `resources/prompts/`
- Section `build()` 不使用 markdown heading，XML tag 即结构
- 新增 claw 上下文字段时，加到 `ClawContext` model，不要往 `extra` dict 里塞
- APG section 放 `sections.py`（通过 `extra_sections` 注入），不放 `compiler.py`
