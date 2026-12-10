---
name: aide-code-review
description: >
  aide 项目专用代码审查。审查代码变更是否符合项目纪律：静态类型、no fallback、语义完整性、抽象节制。
  当审查 aide 仓库的 PR、重构、新模块时触发。审查前先读 aide/docs/concepts.md 获取架构语义。
always: false
---
# aide Code Review

审查 aide 项目的代码变更。聚焦纪律和语义，不重复架构知识。

**审查前**：先读 `aide/docs/concepts.md`，理解当前的概念定义和设计理念，再对照变更逐项检查。

---

## 核心纪律

### No Fallback

这是最高优先级的审查项。

- 禁止静默降级路径。找不到就报错，不静默切换到"安全默认值"
- 每个 `except` / `or` / `if x is None` 都要问：这是在处理错误，还是在掩盖错误？
- `__default__` 是基座任务，不是 fallback。代码和注释中不得出现 fallback 语义描述
- 如果确实需要降级（极少数场景），必须显式标注理由，并记录日志

### 静态类型优先

- 尽可能用静态类型表达意图，减少运行时判断
- Pydantic v2：`ConfigDict(extra="forbid")`、`model_validator`、`model_dump()`
- 固定值用 `StrEnum`，不用裸字符串或 `Literal`
- `Any` 必须附注释说明为什么无法避免
- `dict` 仅在系统边界（API 入口/出口），内部一律 typed model，入口立即 `model_validate()`
- 不用 `hasattr` / `isinstance` 做类型窄化，用 model 的类型系统

### 语义完整性

- 变更是否破坏了 `concepts.md` 中定义的概念语义或不变量？
- 字段重命名、类型变更、行为变更是否与已有语义冲突？
- 新增的 metadata key 是否在 constants 中集中定义？
- 事件是否携带完整上下文，还是依赖外部查询补全？

### 三层领域隔离

- `intent_core` 是纯 Pattern 执行引擎，**不知道 Task/Workspace/Skill 的存在**
- `intent_claw` 是通用 Workspace 管理，**不知道任何具体领域（渗透测试/代码审查/数据分析等）**
- 领域特定逻辑（flag 提取正则、特定产品漏洞检测、行业术语解析）**只能出现在 Workspace Tools 层**（`resources/tools/`、`.aide/tools/`）
- 判断标准：删除这段代码后，如果只有特定领域受影响，它就不该在 core/claw 中
- core/claw 提供 **hook/callback 注入点**，领域逻辑通过注入实现，不硬编码

### 新抽象必须 Review

每个新增的 class、Protocol、ABC、helper function、utility module 都需要回答：

- **为什么现有抽象不够用？** 如果不能清楚回答，就不该新增
- **职责边界是什么？** 一个抽象只做一件事
- **谁是消费者？** 如果只有一个调用方，大概率不需要抽象
- **生命周期是什么？** 创建、使用、销毁的路径是否清晰

三行重复代码优于一个过早抽象。

---

## 代码风格

- **keyword-only 参数**：多参数函数用 `*` 强制关键字传参，防止位置参数误用
- **`is not None` 而非 truthiness**：`if value is not None:` 而非 `if value:`，区分 None / 空字符串 / 0 / False
- **不可变默认值**：`Field(default_factory=list)`，永远不写 `field: list = []`
- **内部字段不泄露**：不参与序列化的字段用 `Field(exclude=True)`
- **Protocol 优先于 ABC**：结构化类型用 `@runtime_checkable Protocol`，不用 ABC 继承
- **logging**：模块顶部 `log = logging.getLogger(__name__)`，不用 `print()`
- **import 卫生**：`TYPE_CHECKING` 隔离循环依赖；`__init__.py` 用 `__getattr__` 延迟加载；无 `from __future__ import annotations`（3.11+ 原生语法）；及时清理 dead import
- **错误处理**：用项目已有的三级异常（Error/Raise/Panic），不自创异常类；不吞异常；用工厂方法 `.create()` 构造
- **并发**：ContextVar 替代全局变量；MTP heap 操作在 session 锁内
- **不过度工程**：不加不需要的 feature flag、backward-compat shim、defensive check。删掉就删干净，不留 `# removed` 注释

---

## 输出格式

```
## Violation（必须修复）
- [文件:行号] 描述 + 为什么违反纪律

## Risk（需关注）
- [文件:行号] 描述 + 潜在问题

## Suggestion（可选改进）
- [文件:行号] 描述
```

