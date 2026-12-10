# Aide CLI 使用指南

`aide` 是 APG 的命令行工具，提供图的执行、验证、可视化和历史回顾等功能。

## 安装

```powershell
git clone <repo-url>
cd aide
Set-ExecutionPolicy -Scope Process Bypass
.\install.ps1
```

安装后可通过 `aide` 命令使用：

```bash
aide --help
```

## 全局选项

| 选项 | 说明 |
|------|------|
| `--debug` | 启用 EventBus debug 日志 |

## 命令一览

| 命令 | 说明 |
|------|------|
| `aide pattern run` | 执行 APG 图 |
| `aide pattern test` | 基于执行历史的单步重放 |
| `aide pattern lint` | 验证 APG 定义合法性 + 可视化 |
| `aide pattern review` | 查看执行历史 / 回放 |
| `aide config` | 配置管理 |
| `aide mtp` | MTP 基础设施管理 |

## aide run

执行 APG 图，支持 YAML 和 Python（intent-lang）两种格式。

```bash
aide pattern run <graph_file> [task_description] [options]
```

| 选项 | 说明 |
|------|------|
| `-m, --model` | AI 模型名称（默认使用 config） |
| `-a, --agent-type` | Agent 类型 |
| `-v, --verbose` | 详细输出（`-v` 详细，`-vv` 含对话） |
| `-q, --quiet` | 安静模式 |
| `-o, --output PATH` | 输出文件路径 |
| `--context-file PATH` | Context 持久化文件（.jsonl） |
| `--log-file PATH` | 日志文件路径 |
| `--resume` | 从 checkpoint 恢复执行 |
| `-i, --interactive` | 交互式模式 |

示例：

```bash
# 基本执行
aide pattern run resources/patterns/ralphloop.yaml

# 带任务描述
aide pattern run resources/patterns/ralphloop.yaml "分析这段文本"
```

## aide test

基于执行历史的单步重放。从 history JSONL 中加载上下文，重建目标节点之前的状态，重新执行指定节点。

```bash
aide test <history_file> <step> [options]
```

- `history_file`：`aide run` 产生的 `.jsonl` 执行历史文件
- `step`：要重新执行的节点 ID 或名称
- 自动从历史中提取前置节点的 outputs 作为 heap 注入
- 若历史包含 `graph_definition`，可自动恢复 APG；否则需 `--apg` 指定

| 选项 | 说明 |
|------|------|
| `--apg PATH` | APG YAML 覆盖（默认从 history 中提取） |
| `-m, --model` | AI 模型名称 |
| `-a, --agent-type` | Agent 类型 |
| `-v, --verbose` | 详细输出（`-v` 详细，`-vv` 含对话） |
| `-q, --quiet` | 安静模式 |
| `-o, --output PATH` | 输出文件路径 |
| `--context-file PATH` | Context 持久化文件 |

示例：

```bash
# 从历史重放指定节点
aide pattern test history.jsonl analyze_sentiment --pattern resources/patterns/ralphloop.yaml

# 历史包含 graph_definition 时可省略 --apg
aide test history.jsonl generate_summary

# 详细输出
aide test history.jsonl analyze_sentiment -vv
```

## aide lint

验证 APG 定义的合法性（图结构、节点引用、模型定义等），可选生成 Mermaid 可视化。

```bash
aide lint <graph_file> [options]
```

| 选项 | 说明 |
|------|------|
| `-v, --verbose` | 显示详细信息 |
| `-g, --graph` | 生成 Mermaid 可视化图 |
| `-o, --output PATH` | 输出文件路径（配合 `--graph`） |

示例：

```bash
aide lint example.yaml
aide lint example.yaml --verbose
aide lint example.yaml --graph
aide lint example.yaml --graph -o graph.mmd
```

## aide review

查看 APG 执行历史，支持三种模式：

- 默认：静态报告（事件统计、类型分布、数据摘要）
- `--replay`：流式回放（重建执行过程，终端渲染效果同 `run`）
- `--web`：启动 Web SPA 仪表盘

```bash
aide review <context_file> [options]
```

| 选项 | 说明 |
|------|------|
| `-f, --format` | 输出格式：text / json（默认 text） |
| `-o, --output PATH` | 输出文件路径 |
| `--replay` | 流式回放模式 |
| `--web` | 启动 Web SPA 仪表盘 |
| `-v, --verbose` | 详细输出（配合 `--replay`） |
| `-q, --quiet` | 安静模式（配合 `--replay`） |

示例：

```bash
aide review context.jsonl
aide review context.jsonl -f json -o report.json
aide review context.jsonl --replay
aide review context.jsonl --web
```

## aide config

配置管理，查看或初始化配置文件。

```bash
aide config [options]
```

| 选项 | 说明 |
|------|------|
| `-s, --show` | 显示当前配置 |
| `--init` | 初始化配置文件 |
| `-p, --path PATH` | 指定配置文件路径 |

示例：

```bash
aide config --show
aide config --init
aide config --init --path ~/.aide/aide.yaml
```

## aide mtp

MTP 基础设施管理，代理到 mtp CLI 的 infra 子命令。

```bash
aide mtp <subcommand> [options]
```

| 子命令 | 说明 |
|--------|------|
| `add` | 添加 SDK |
| `list` | 列出已安装的 SDK |
| `remove` | 移除 SDK |
| `index` | 更新索引 |
| `doc` | 查看 SDK 文档 |

示例：

```bash
aide mtp list
aide mtp add <sdk_name>
aide mtp doc <sdk_name>
```


