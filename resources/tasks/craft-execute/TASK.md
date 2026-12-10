---
name: craft-execute
description: 修炼工作区主执行任务——执行、反思、积累
session_mode: rolling
pattern: craftloop
default_evaluate_mode: hitl
max_steps: 25
context_mode: continuous
template: craft
enabled: true
---

# 修炼工作区执行指南

你正在一个**修炼工作区**中工作。这个工作区会随着每次执行积累经验。

## 工作区结构

```
knowledge/   — 收集的外部知识
cases/       — 过去的执行记录和反思
playbook/    — 从经验中蒸馏的规则和模式
```

## 执行原则

1. **先回顾再动手**。用 `craft_recall` 搜索相关经验。
2. **诚实反思**。结果真的好吗？发现了什么新东西？
3. **用 merge 写 playbook**。`craft_save("playbook/...", ..., merge=True)` 自动去重和蒸馏。
4. **三层文档**。frontmatter `description` = L0，第一个 `##` 节 = L1，后续 = L2。

## 领域知识注入

craftloop pattern 只定义行为模式（recall → execute → reflect → accumulate）。

领域知识通过 `node_context` 从 `.aide/prompts/` 注入到各节点。
例如，一个代码审查修炼工作区可以这样配置：

```yaml
node_context:
  execute:
    - code_review_guidelines
  reflect:
    - quality_criteria
```

对应的 prompt 文件放在 `.aide/prompts/code_review_guidelines.md` 和
`.aide/prompts/quality_criteria.md`，由人工维护。

## 工具

- `craft_recall(query)` — 搜索工作区经验，返回 L1 摘要
- `craft_save(path, content, merge=True)` — 写入 + 自动蒸馏（playbook 用 merge=True）
- `craft_read(path, layer="l1")` — 按层读取：l0/l1/l2
- `craft_ls(scope)` — 列出条目清单
- `craft_status()` — 工作区统计

