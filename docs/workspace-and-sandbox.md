# Workspace 与 Sandbox 使用指南

## 概述

aide 的工作空间（Workspace）是 Agent 的运行环境——包含工具、技能、记忆、会话。每个 Workspace 独立隔离，拥有自己的 MTP Instance 和 Registry。

Sandbox 的归属仍然是 per-workspace；worker 级指的是执行形态：宿主机只负责为该 workspace 启动 Docker，完整 `aide worker`、AgentLoop、MTP runtime 和工具调用都在容器内运行。单个 task / pattern 不再通过宿主进程代理到容器 MTP。

---

## 1. Workspace 创建

### 基本创建

```bash
# 在当前目录创建 .aide/ 工作区
aide workspace new

# 在指定目录创建独立工作区
aide workspace new my-workspace --path /projects

# 附加到已有项目（在项目目录下创建 .aide/）
aide workspace attach /path/to/project
```

### 使用模板创建

模板预定义了工具、技能、Pattern 组合：

```bash
aide workspace new craft-demo -t craft --path /projects
```

模板文件位于 `~/.aide/resources/templates/` 或 `resources/templates/`：

```yaml
# resources/templates/craft.yaml
name: craft
description: Self-improving workspace with craft knowledge tools
resources:
  toolsets:
    - aide/craft
  patterns: [craftloop]
```

---

## 2. 工具管理

### 工具目录结构

内置工具资源按目录组织在 `resources/tools/` 下；真正暴露给运行时的是代码里声明的 `namespace/toolset`：

```
resources/tools/
├── _builtin.yaml          # 声明 builtin 工具列表
├── fs/
│   ├── infra.yaml         # 工具声明
│   └── fs.py              # 工具实现
├── craft/
│   ├── infra.yaml
│   └── craft.py
└── browser/
    ├── infra.yaml
    └── __init__.py ...
```

### 三层工具加载

| 层级 | 来源 | 加载方式 |
|------|------|---------|
| **builtin** | `_builtin.yaml` 声明 | 总是加载默认 `namespace/toolset` |
| **workspace-selected** | `.aide/tools.yaml` | Workspace 按需声明额外 `namespace/toolset` |
| **workspace-local** | `.aide/tools/{name}/` | 用户自定义 toolset，自动发现 |

### 声明 Workspace Toolset

在 workspace 的 `.aide/tools.yaml` 中列出需要额外启用的 toolset：

```yaml
# .aide/tools.yaml
toolsets:
  - aide/craft
  - aide/agent
  - mtp/browser
  - aide/task_pool
```

### 添加自定义工具

在 workspace 的 `.aide/tools/` 下创建工具目录：

```
.aide/tools/
└── my_tool/
    ├── infra.yaml
    └── my_tool.py
```

```yaml
# .aide/tools/my_tool/infra.yaml
infras:
- type: python
  name: my_tool
  path: my_tool.py
  description: "My custom tool"
```

### 可用工具清单

| 工具 | 类型 | 说明 |
|------|------|------|
| **mtp/fs** | builtin | 文件读写、shell 执行、glob/ripgrep 搜索 |
| **aide/memory** | builtin | 工作记忆（write/search/forget/commit） |
| **aide/checkpoint** | builtin | HITL 审批（submit_checkpoint, ask_human） |
| **aide/channel** | builtin | 消息回复（reply, send_message） |
| **aide/trace** | builtin | 会话溯源查询 |
| **aide/craft** | workspace-selected | 知识积累（save/recall/read/ls/status） |
| **aide/agent** | workspace-selected | 子代理生命周期管理 |
| **mtp/browser** | workspace-selected | Playwright 浏览器自动化 |
| **aide/team** | builtin | IoA 团队协作（discover/list/members） |
| **aide/task_pool** | workspace-selected | 并发任务池 |
| **aide/cron** | workspace-selected | 定时任务管理 |
| **aide/db** | workspace-selected | workspace 数据库查询 |

---

## 3. 执行模式

### Local 模式（默认）

工具在宿主机 Python 进程中执行：

```bash
# 单次执行
aide trigger "分析当前目录的代码结构"

# 指定 workspace
aide trigger -w my-workspace "使用 craft_recall 查找相关经验"

# 启动 worker（持续运行，处理队列任务）
aide worker my-workspace
```

### Sandbox 模式

Sandbox 现在只支持 worker 级别：完整 `aide worker` 进程在 Docker 容器中运行，AgentLoop、MTP runtime、工具内存都在同一个容器进程内。单个 pattern / task 不再支持宿主进程代理到容器 MTP。

```yaml
# aide.yaml
claw:
  sandbox:
    enabled: true
    image: m.daocloud.io/docker.io/library/python:3.12-slim
    workspace_mount: rw    # rw 或 ro
    mtp_port: 8100
    packages: []           # 额外 apt 包
    network_disabled: false
```

启用后，启动 worker 会进入容器模式：

```bash
aide worker my-workspace --sandbox
aide worker my-workspace --sandbox-image kali
```

**容器内包含 / 挂载**：
- 完整的 Aide 运行环境和 `resources/tools/` 目录（builtin + optional 工具都可用）
- 项目 workspace 挂载到 `/workspace`
- 宿主 Aide 源码挂载到 `/app`（只读），全局数据挂载到 `/data/intent`

**工具加载逻辑与宿主机完全一致**：
1. 读取 `_builtin.yaml` 加载默认工具资源
2. 读取 workspace `tools.yaml` 中的 `toolsets` 启用额外 namespace/toolset
3. 扫描 workspace-local `tools/*/infra.yaml` 加载自定义工具

---

## 4. Executor 集成

每个 Workspace 启动一个持久的 MCP HTTP Server，所有 executor 通过同一 MCP URL 访问工具。

### PydanticExecutor（默认，OpenAI 兼容 API）

```yaml
provider:
  provider: openai
  model: gpt-5.4
  api_key: "sk-..."
  base_url: "https://api.example.com/v1"
```

工具通过进程内 `PydanticAdapter` 调用，同时 MCP server 也可用于外部工具。

### CodexExecutor

```yaml
provider:
  provider: codex
  model: gpt-5.4
```

Codex CLI 通过 `-c mcp_servers.mtp.url=<workspace_mcp_url>` 连接 MCP server。需要 `codex` CLI 已安装并认证（`codex auth`）。

### ClaudeCodeExecutor

```yaml
provider:
  provider: claude-code
  model: claude-sonnet-4-20250514
```

Claude Code SDK 通过 `mcp_servers: {mtp: {type: http, url: <workspace_mcp_url>}}` 连接。需要 `claude` CLI 已安装并登录。

---

## 5. Craft 工具详解

Craft 是 workspace 级的知识积累系统，文件存储在**项目根目录**（`.aide` 外）：

```
my-project/
├── .aide/           # workspace 配置（不含 craft 数据）
│   └── tools.yaml     # toolsets: [aide/craft]
├── knowledge/         # 外部知识
│   └── sources/
├── cases/             # 执行案例
│   └── case-001/
│       └── reflection.md
├── playbook/          # 操作手册（核心积累区）
│   ├── rules.md
│   ├── patterns.md
│   └── pitfalls.md
└── src/               # 项目源码
```

### 使用示例

```python
# 在 python_exec 中使用
from mtp.tools import craft

# 查找相关经验
craft.craft_recall(query="nginx 配置")

# 保存新知识
craft.craft_save(
    path="playbook/rules.md",
    content="## 新规则\nnginx proxy_pass 使用变量时不要加 URI 后缀",
    merge=True  # 自动蒸馏，不重复
)

# 查看工作区状态
craft.craft_status()
```

---

## 6. 常用命令

```bash
# Workspace 管理
aide workspace list                    # 列出所有 workspace
aide workspace status my-ws            # 查看 workspace 详情
aide workspace update my-ws --tools aide/craft,mtp/browser  # 更新工具配置
aide workspace sync my-ws              # 同步资源到 workspace
aide workspace delete my-ws            # 删除 workspace

# 执行
aide trigger "你的提示"                 # 单次执行（默认 workspace）
aide trigger -w my-ws "提示"            # 指定 workspace
aide worker my-ws                      # 启动 worker（持续运行）
aide worker my-ws -m "初始任务"         # 启动 worker 并发送初始任务

# 调试
aide --debug trigger "提示"             # 启用调试日志
aide status                            # 查看系统状态
```

---

## 7. 架构图

### 工具加载链路

```
WorkspaceToolManager.__init__
  → _create_isolated_registry()          # 空 Registry，不用全局单例
  → _load_tool_resources(all_builtin)    # 加载 resources/tools/*/infra.yaml
  → _read_workspace_toolsets()           # .aide/tools.yaml 声明 namespace/toolset
  → _load_workspace_local_tools()        # .aide/tools/*/infra.yaml
  → _build_filtered_registry()           # 按 config.tool_namespaces 过滤
  → _build_instance()                    # 本地 MTP Instance
```

### MCP Server 架构

```
WorkspaceManager.start_workspace()
  → _create_instance()
    → AgentLoop → WorkspaceToolManager (isolated registry)
    → _start_workspace_mcp_server()
      → WorkspaceMCPServer(registry=filtered_registry)
        → HTTP MCP at http://127.0.0.1:{port}/mcp
    → executor.bind_runtime(mcp_url=url)

PydanticExecutor   → PydanticAdapter(registry) → 进程内调用
CodexExecutor      → codex exec -c mcp_servers.mtp.url=... → MCP HTTP
ClaudeCodeExecutor → Claude SDK mcp_servers={mtp: {url: ...}} → MCP HTTP
Sandbox Worker     → Docker 容器内完整运行 aide worker
```

### Sandbox 容器架构

```
Host Process
  └── docker run aide worker --workspace /workspace

Docker Container
  ├── Aide Worker
  │   ├── AgentLoop
  │   ├── WorkspaceMCPServer
  │   └── MTP Instance / tools heap
  ├── /app/                    (aide 源码，只读挂载)
  ├── /workspace/              (workspace 挂载)
  └── /data/intent             (全局数据挂载)
```

---

## 8. 已知问题

### ClaudeCodeExecutor 在 MSYS2/Git Bash 下的 .CMD 问题

`shutil.which("claude")` 在 Windows 上返回 `claude.CMD`，MSYS2 环境下 `subprocess.Popen` 无法执行 `.CMD` 文件。

**症状**：`Claude Code not found at: ...\\claude.CMD`

**Workaround**：在 PowerShell 或 cmd.exe 终端中运行 aide。

### CodexExecutor 需要 /responses API 端点

Codex CLI 使用 OpenAI 的 `/responses` API（非 `/chat/completions`）。

**症状**：`415 Unsupported Media Type`

**Workaround**：使用 ChatGPT OAuth 认证（`codex auth`）直接连接 OpenAI API。


