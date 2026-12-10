---
name: craft
description: >
  Craft 经验积累系统——在任意 pattern 中自动生效的知识闭环。
  当工作区启用了 craft 工具集时，本 skill 指导 agent 在每次执行中
  自然地召回已有经验、沉淀新洞察，使工作区越用越好。
  不需要专门的 craftloop pattern——craft 是一种行为习惯，不是一个流程。
always: true
requires:
  tools: [aide/craft]
---

# Craft — 经验积累系统

craft 不是一个需要你刻意执行的流程，而是一种工作习惯：
**做事之前查经验，做完之后存洞察。**

这个习惯在任何 pattern、任何任务中都适用。你不需要走 craftloop 的
recall→execute→reflect→accumulate 四步——只需要在合适的时机自然地
使用 craft 工具。

## 核心节奏

```
任务开始 → craft_recall  查一下有没有相关经验
  ↓
正常执行任务（用任何 pattern 都行）
  ↓
任务结束 → 有值得记录的？craft_save 存下来
```

就这么简单。不要把它搞复杂。

## 什么时候 recall

**开始任务时**，用一句话描述你要做的事，查一下：

```python
craft_recall("部署 nginx 反向代理配置")
```

返回的是 L1 摘要（~500 tokens）。如果某条高度相关，用 `craft_read` 拿 L2 全文。

**不需要每次都 recall。** 判断标准很简单：
- 这个任务以前做过类似的吗？→ recall
- 这是全新的、没有先例的？→ 跳过，直接做
- 不确定？→ recall 一下，成本很低

## 什么时候 save

任务做完后，问自己：**如果明天有人做同样的事，他最想知道什么？**

- 发现了一个坑 → `craft_save("playbook/pitfalls.md", ..., merge=True)`
- 总结了一个好用的模式 → `craft_save("playbook/patterns.md", ..., merge=True)`
- 执行了一个有代表性的案例 → `craft_save("cases/<id>/reflection.md", ...)`
- 收集了有用的外部知识 → `craft_save("knowledge/sources/<id>.md", ...)`

**不需要每次都 save。** 判断标准：
- 这个洞察是可复用的吗？→ save
- 只是这次特有的、不会再遇到？→ 跳过
- 不确定？→ 宁可存，merge=True 会自动去重

## 工具速查

| 工具 | 用途 | 典型场景 |
|------|------|---------|
| `craft_recall(query, scope, limit)` | 搜索经验 | 任务开始时查相关经验 |
| `craft_save(path, content, merge=True)` | 写入+蒸馏 | 任务结束后存洞察 |
| `craft_read(path, layer)` | 按层读取 | recall 后深入某条经验 |
| `craft_ls(scope)` | 列出条目 | 了解工作区有什么 |
| `craft_status()` | 统计 | 快速看工作区规模 |

## 三层文档格式

所有 craft 文件都是 markdown + YAML frontmatter，内嵌三层信息密度：

```markdown
---
description: 一句话摘要（L0，~100 tokens）
tags: [nginx, proxy]
---
## 概要（L1，第一个 ## 节，~500 tokens）
核心洞察，recall 返回的就是这一层。
## 详情（L2，后续内容，不限长度）
完整记录，需要时用 craft_read(path, layer="l2") 读取。
```

`craft_save` 写入时自动注入 frontmatter（如果你没写的话），
并自动更新父目录的 index.md。你不需要手动维护索引。

## 目录结构

```
knowledge/              # 外部知识
├── sources/{id}.md     # 原始材料
└── curated/{topic}.md  # 精华整理

cases/                  # 执行案例
└── {case-id}/
    ├── input.md
    ├── output.md
    └── reflection.md

playbook/               # 操作手册（核心积累区）
├── rules.md            # 硬规则
├── patterns.md         # 好用的模式
├── pitfalls.md         # 踩过的坑
└── templates/{name}.md # 可复用模板
```

**playbook 是最重要的目录。** 它是蒸馏后的精华，不是流水账。

## merge=True 蒸馏机制

往 playbook 写入时，始终用 `merge=True`：

```python
craft_save("playbook/rules.md", "## 新规则\n内容...", merge=True)
```

系统会用 reasoning() 自动判断：
- **SKIP** — 已有文档已覆盖，不写入（防止重复）
- **PATCH** — 融入现有文档，保持紧凑（蒸馏）
- **CREATE** — 全新内容，正常写入

这保证 playbook 始终精炼。每次写入都是蒸馏，不是追加。

cases 和 knowledge 通常不需要 merge——它们是独立记录。

## 场景指南

### 分析类任务（代码审查、漏洞分析、数据分析）

```
开始 → craft_recall("代码审查 <语言/框架>")
执行 → 正常分析
结束 → 发现通用模式？存 playbook/patterns.md
       发现常见错误？存 playbook/pitfalls.md
       有代表性的案例？存 cases/
```

### 创作类任务（写文档、生成代码、设计方案）

```
开始 → craft_recall("<任务类型> 模板")
执行 → 参考 playbook/templates/ 中的模板
结束 → 模板有改进？更新 playbook/templates/
       发现好的写法？存 playbook/patterns.md
```

### 运维类任务（部署、排障、配置）

```
开始 → craft_recall("<系统> <问题关键词>")
执行 → 参考 playbook/rules.md 中的硬规则
结束 → 踩了坑？存 playbook/pitfalls.md
       找到了解法？存 playbook/rules.md
       用到了新的外部知识？存 knowledge/
```

### 研究类任务（调研、学习、对比）

```
开始 → craft_recall("<主题>") + craft_ls(scope="knowledge")
执行 → 正常研究
结束 → 原始材料 → knowledge/sources/
       整理后的精华 → knowledge/curated/
```

## 与 memory 工具的关系

- **memory** 是短期的、键值对的、面向偏好和事实的（"用户喜欢 bun"）
- **craft** 是长期的、结构化的、面向经验和方法论的（"部署 nginx 时要注意..."）

两者互补，不冲突。简单的偏好用 memory，可复用的经验用 craft。
