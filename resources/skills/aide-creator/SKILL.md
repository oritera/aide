---
name: aide-creator
description: >
  引导用户通过 aide 命令行创建数字助理（AI Agent）。
  当用户想要创建一个数字助理、AI 助手、自动化工作流、或者提到"创建助手"、"新建 agent"、
  "帮我搭一个 AI"时使用此 skill。
  帮助用户选择合适的模板、配置技能、连接器和模式，并执行 aide CLI 命令完成创建。
always: false
---

# Aide 数字助理创建指南

引导用户通过 `aide` 命令行快速创建和配置数字助理（AI Agent）。

## 核心理念

**你是执行者，不是说明书**。当用户表达创建数字助理的意图时，通过对话收集必要信息，然后**直接运行 aide CLI 命令**完成创建。不要只是给用户提供命令示例让他们自己复制执行。

### 收集 → 决策 → 执行

1. **从上下文提取** — 尽可能从用户已说的话中推断（项目路径、用途、平台提及如"GitHub"/"GitLab"）
2. **只问缺失的信息** — 如果有歧义或未指定的地方，询问用户。理想情况下只问一轮；避免连续追问
3. **立即执行** — 一旦信息足够，直接运行 CLI 命令。不要问"我可以继续吗？" — 直接执行并报告结果

## 数字助理类型

根据用户需求，推荐合适的助理类型：

| 类型 | 适用场景 | 推荐配置 |
|------|---------|---------|
| **代码助手** | GitHub/GitLab 项目自动化 | git_ops, code_review, github_ci/gitlab_ci |
| **研究助手** | 信息收集、分析、报告 | web_search, research 模式 |
| **监控助手** | 定时检查、告警、状态报告 | cron, ralphloop 模式 |
| **通用助手** | 日常问答、任务处理 | 基础配置，按需添加技能 |

## 创建流程

### 1. 确定创建方式

**新建工作空间**（全新项目）：
```bash
aide workspace new <name> [options]
```

**附加现有项目**（已有代码库）：
```bash
aide workspace attach <path> [options]
```

### 2. 选择模板和资源配置

根据用户意图，自动推导完整的资源配置。**一条命令完成所有配置** — 资源会自动同步。

#### GitHub 项目助手
```bash
aide workspace new my-project \
  --connectors github_connector \
  --skills "git_ops,github_ci,code_review" \
  --patterns plan_and_execute
```

需要环境变量：`GITHUB_TOKEN`, `GITHUB_REPOSITORY`

#### GitLab 项目助手
```bash
aide workspace new my-project \
  --connectors gitlab_connector \
  --skills "git_ops,gitlab_ci,code_review" \
  --patterns plan_and_execute
```

需要环境变量：`GITLAB_TOKEN`, `GITLAB_PROJECT_ID`，可选 `GITLAB_URL`

#### 研究助手
```bash
aide workspace new research-assistant \
  --skills "web_search" \
  --patterns research
```

#### 监控助手
```bash
aide workspace new my-monitor \
  --skills "cron" \
  --patterns ralphloop
```

#### 通用对话助手
```bash
aide workspace new my-assistant \
  --skills "code_review" \
  --patterns plan_and_execute
```

### 3. 验证创建结果

创建后，验证工作空间状态：
```bash
aide workspace status <name>
```

## 交互式创建流程

当用户说"我想创建一个数字助理"或类似的话时，按以下流程引导：

### 第一步：明确用途

询问用户的具体需求：
- "你想让这个助理帮你做什么？"（代码审查、定时监控、研究分析、日常问答等）
- "是针对现有项目还是新建项目？"
- "需要连接 GitHub/GitLab 吗？"

### 第二步：确认配置

根据用户的回答，总结推荐配置：
- 助理名称
- 类型/模板
- 需要的技能（skills）
- 连接器（connectors）
- 执行模式（patterns）

**示例对话**：
> 用户：我想创建一个帮我做代码审查的助理
>
> 你：好的，我来帮你创建一个代码审查助手。它会有以下配置：
> - 名称：code-reviewer
> - 技能：git_ops, code_review
> - 模式：plan_and_execute
>
> 是针对现有项目还是新建项目？需要连接 GitHub 或 GitLab 吗？

### 第三步：执行创建

获得所有必要信息后，立即执行创建命令。

## 环境变量配置

创建完成后，检查所需环境变量并告知用户：

```
创建完成！在使用前，请设置以下环境变量：

GitHub 项目：
  GITHUB_TOKEN       — Personal Access Token (ghp_xxx)
  GITHUB_REPOSITORY  — 仓库名 (owner/repo)

GitLab 项目：
  GITLAB_TOKEN       — Personal/Project Access Token (glpat-xxx)
  GITLAB_PROJECT_ID  — 项目 ID 或 URL 编码路径
  GITLAB_URL         — GitLab 实例地址（使用 gitlab.com 时可省略）
```

如果用户提供了具体的值，直接通过 aide 命令设置：
```bash
aide workspace env set <workspace> <key> <value>
```

## 常用 aide 命令参考

### 工作空间管理
```bash
aide workspace new <name>              # 创建新工作空间
aide workspace attach <path>           # 附加现有项目
aide workspace list                    # 列出所有工作空间
aide workspace show <name>             # 显示工作空间详情
aide workspace status <name>           # 查看状态和资源
aide workspace update <name> [options] # 更新配置
aide workspace delete <name>           # 删除工作空间
```

### 资源管理
```bash
aide workspace catalog                 # 查看可用资源
aide skill list -w <workspace>         # 列出技能
aide skill install <slug> -w <ws>      # 安装技能
aide pattern list -w <workspace>       # 列出模式
aide connector list -w <workspace>     # 列出连接器
```

### 运行和交互
```bash
aide chat -w <workspace>               # 交互式对话
aide chat -w <workspace> -M "消息"     # 单次执行
aide trigger -w <workspace> "提示"     # 触发执行
```

## 内置技能说明

| 技能 | 用途 |
|------|------|
| `code_review` | 结构化代码审查清单 |
| `git_ops` | Git 工作流操作 |
| `github_ci` | GitHub CI/CD 指导 |
| `gitlab_ci` | GitLab CI/CD 指导 |
| `web_search` | 网络搜索能力 |
| `cron` | 定时任务调度 |
| `team` | 跨工作空间协作 |

## 内置模式说明

| 模式 | 用途 |
|------|------|
| `plan_and_execute` | 顺序步骤执行与验证 |
| `explore_plan_execute` | 探索 + 规划 + 执行 |
| `reflection` | 基于反思的执行 |
| `research` | 研究导向的工作流 |
| `ralphloop` | RALPH 循环变体 |

## 完整示例

### 示例 1：GitHub 代码审查助手

用户："帮我创建一个能自动审查 GitHub PR 的助理"

执行：
```bash
aide workspace new github-reviewer \
  --connectors github_connector \
  --skills "git_ops,github_ci,code_review" \
  --patterns plan_and_execute

aide workspace status github-reviewer
```

输出：
```
✓ 工作空间 github-reviewer 创建成功

所需环境变量：
  GITHUB_TOKEN       — 你的 GitHub Personal Access Token
  GITHUB_REPOSITORY  — 要监控的仓库 (如: myorg/myrepo)

设置完成后，助手会自动监听 PR 事件并进行代码审查。
```

### 示例 2：每日报告助手

用户："我想创建一个每天帮我查资料并生成报告的助理"

执行：
```bash
aide workspace new daily-researcher \
  --skills "web_search,cron" \
  --patterns research

aide workspace status daily-researcher
```

### 示例 3：现有项目助手

用户："给我的前端项目加个 AI 助手，项目在 ~/projects/my-app"

执行：
```bash
aide workspace attach ~/projects/my-app \
  --skills "code_review,git_ops" \
  --patterns plan_and_execute

aide workspace status my-app
```

## 故障排除

### 创建失败
- 检查 aide CLI 是否已安装：`aide --version`
- 检查是否有权限创建目录
- 查看详细错误：`aide workspace new <name> --verbose`

### 资源同步问题
- 手动同步：`aide workspace sync <name>`
- 检查资源是否存在：`aide workspace catalog`

### 环境变量未生效
- 检查是否正确设置：`aide workspace env list -w <name>`
- 重新设置：`aide workspace env set <name> <key> <value>`
