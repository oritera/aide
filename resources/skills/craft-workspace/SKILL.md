---
name: craft-workspace
description: >
  创建和初始化修炼工作区——面向特定任务的自进化工作环境。
  当用户想要创建新的修炼工作区、初始化 craft 目录结构、
  或为已有工作区添加 craft 能力时触发。
  日常的经验积累行为由 always-on 的 craft skill 引导，
  本 skill 只负责工作区的搭建和配置。
always: false
template: craft
---

# 修炼工作区搭建指南

> 日常使用 craft 工具的指导见 `craft` skill（always-on，自动生效）。
> 本 skill 专注于工作区的创建和配置。

## 文档格式

所有 craft 文件使用统一的 markdown + YAML frontmatter，三层内嵌：

```markdown
---
description: 一句话摘要（L0 — 自动生成或手写）
tags: [tag1, tag2]
---
## 概要（L1 — 第一个 ## 节，自动解析）
核心洞察...
## 详情（L2 — 后续内容，按需读取）
完整内容...
```

`craft_save` 写入时自动注入 frontmatter 并更新 index.md。

## 目录结构

项目根目录下（与 `.aide/` 平级）：

```
knowledge/              # 外部知识
├── index.md            # L0 索引（自动维护）
├── sources/{id}.md     # 原始材料
└── curated/{topic}.md  # 精华整理

cases/                  # 执行案例
├── index.md            # L0 索引（自动维护）
└── {case-id}/
    ├── input.md
    ├── output.md
    └── reflection.md

playbook/               # 操作手册
├── rules.md
├── patterns.md
├── pitfalls.md
└── templates/{name}.md
```

## 工具

| 工具 | 类比 OpenViking | 用途 |
|------|-----------------|------|
| `craft_recall(query, scope, limit)` | find/search | Agentic RAG：收集 L0 → reasoning 排序 → 返回 L1 |
| `craft_save(path, content, merge=False)` | write + edit | 写入 + 自动 frontmatter + 自动索引。`merge=True` 时自动蒸馏 |
| `craft_read(path, layer="l1")` | abstract/overview/read | 按层读取：l0=摘要, l1=概要, l2=全文 |
| `craft_ls(scope)` | ls | 列出条目 + L0 摘要 |
| `craft_status()` | — | 工作区统计：各目录条目数 |

## 蒸馏机制

playbook 使用 `merge=True` 实现写入时蒸馏（参考 OpenViking merge_op）：

```
accumulate → craft_save("playbook/rules.md", insight, merge=True)
                ↓ reasoning() 判断
         ┌──────┼──────┐
       SKIP   PATCH  CREATE
      (重复)  (融合)  (新建)
```

- **SKIP**：新内容已被现有文档覆盖，不写入
- **PATCH**：将新洞察融入现有文档，保持紧凑
- **CREATE**：全新内容，正常写入

这保证 playbook 始终精炼——每次写入都是蒸馏，不是追加。

## 创建流程

### 1. 理解任务
反复执行什么？每次什么在变？怎样算好？

### 2. 选择风格

| 风格 | 适合 | 核心积累 |
|------|------|---------|
| 经验手册 | 流程性任务 | playbook/ |
| 案例库 | 分析性任务 | cases/ |
| 渐进精炼 | 创作性任务 | playbook/templates/ |

### 3. 选择反思机制

| 机制 | evaluate_mode |
|------|--------------|
| 自动反思 | autoapprove |
| 人工审核 | hitl |
| 混合（推荐） | hitl |

### 4. 搭建

```bash
aide workspace new <name> --patterns ralphloop --tools craft --skills craft-workspace
mkdir -p knowledge/sources knowledge/curated cases playbook/templates
```

写入 TASK.md：
```yaml
---
name: <task-name>
description: <任务描述>
session_mode: rolling
pattern: ralphloop
default_evaluate_mode: hitl
max_steps: 25
---
<任务指令>
```

### 5. 验证

```bash
aide task run <task-name> -w <name> --source "<测试输入>"
```

## 与 aide-creator 联动

已有工作区可升级：添加 craft 工具、启用本 skill、初始化目录，并让普通 task
走统一的 post-run accumulation。`craftloop` 可以保留为实验 pattern，
但不必作为默认主执行流。

