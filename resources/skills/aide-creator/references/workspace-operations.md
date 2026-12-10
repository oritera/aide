# Workspace 运营参考

## 运行模式

- 默认运营模式：`aide worker <workspace>`
- 平台模式：`aide gateway`
- 如果用户只是要把一个项目长期跑起来，不要默认把 gateway 当成前提

## 生命周期命令

```bash
# 发现
aide workspace list
aide workspace status <workspace>
aide workspace catalog

# 初始化 / 接管
aide workspace init
aide workspace attach /path/to/project
aide workspace new <workspace>

# 资源调整
aide workspace update <workspace> --skills "..." --patterns "..." --connectors "..."
aide workspace sync <workspace>

# 运行
aide worker <workspace>
```

## 核心检查单

至少确认这些点：
- workspace 已注册
- worker 已启动，且运行路径正确
- skills / patterns / connectors / tasks 已就位
- 关键 channel / bindings 已存在
- 关键环境变量已注入运行环境

建议命令：

```bash
aide workspace status <workspace>
aide skill list -w <workspace>
aide connector list -w <workspace>
aide task list -w <workspace>
aide session list -w <workspace>
```

## 业务验证

根据用户目标，至少跑一条贴近真实路径的验证：

```bash
aide chat -w <workspace> -M "<验证消息>"
aide trigger "<验证消息>" -w <workspace>
aide task run <task-name> -w <workspace>
aide connector run <connector-name> -w <workspace>
```

## 运营期高频动作

```bash
# task 运营
aide task create <task-name> -w <workspace>
aide task update <task-name> -w <workspace>
aide task show <task-name> -w <workspace>
aide task sessions <task-name> -w <workspace>

# skill 运营
aide skill list -w <workspace>
aide skill show <skill> -w <workspace>
aide skill create <skill-name> -w <workspace>

# channel / binding
aide workspace bind <workspace> -c <channel> -s <session-id>
aide workspace unbind -c <channel> -s <session-id>
```

## 缺失集成

如果用户需求命中当前没有的 channel / connector，默认流程不是“只给方案”，而是：

1. 先查 `aide workspace catalog` 和现有实现能否复用。
2. 确认是 connector 还是 channel。
3. 编写代码。
4. 用当前 workspace 做最小验证。
5. 补文档说明如何配置、运行和排障。

深入时读取：`aide/docs/integrations/channel-connector-development.md`

## 故障分类

### 资源问题

```bash
aide workspace catalog
aide workspace status <workspace>
aide workspace update <workspace> ...
aide workspace sync <workspace>
```

### connector 问题

```bash
aide connector list -w <workspace>
aide connector run <connector-name> -w <workspace>
aide connector jobs -w <workspace>
```

### task 问题

```bash
aide task list -w <workspace>
aide task show <task-name> -w <workspace>
aide task run <task-name> -w <workspace>
aide task sessions <task-name> -w <workspace>
```

### 会话问题

```bash
aide session list -w <workspace>
aide session show <session-id> -w <workspace>
```
