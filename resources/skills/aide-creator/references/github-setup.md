# GitHub 集成配置

## 适用场景

当 workspace 需要处理 GitHub issue、issue comment、PR review comment，或通过轮询持续检查带标签的问题时，使用这份参考。

先记住两点：
- `aide` 是帮助用户构建数字助理的工具；GitHub 只是这个助理的事件源和协作面
- 默认仍然是单 workspace 运营，`aide gateway` 不是前提
- `workspace update --connectors ...` 使用的资源名应先从 `aide workspace catalog` 确认

## 推荐资源组合

常见组合：

```bash
aide workspace update <workspace> \
  --skills "git_ops,github_ci,code_review" \
  --patterns plan_and_execute \
  --connectors "<github-resource-from-catalog>"
```

说明：
- `github_ci` 负责 GitHub 侧协作和 git 语义
- `code_review` 适合代码审查类场景
- connector 资源名不要写死；先看 `aide workspace catalog`

## 运行时前置环境

GitHub 运行依赖 shell / 进程环境变量。不要假设存在专门的 workspace 环境变量子命令。

最少需要：

```bash
export GITHUB_TOKEN=ghp_xxxxxxxxxx
export GITHUB_REPOSITORY=owner/repo
```

常见可选项：

```bash
export GITHUB_ISSUE_LABELS=aide
export AIDE_GITHUB_POLL_CRON="*/10 * * * *"
```

如果使用 `gh` CLI 回写 issue / PR，先确认：

```bash
gh auth status
```

## 启动方式

### 常驻轮询模式

在设置好环境变量后启动当前 workspace 的 worker：

```bash
aide worker <workspace>
```

如果设置了 `AIDE_GITHUB_POLL_CRON`，connector 会在 worker 运行期间注册轮询任务。

### 手动验证模式

先触发一次 connector：

```bash
aide connector list -w <workspace>
aide connector run github-issues -w <workspace>
```

`github-issues` 是当前 GitHub issue connector 的常见运行名。实际可触发名称以 `aide connector list -w <workspace>` 的输出为准。

## 验证顺序

```bash
aide workspace status <workspace>
aide connector list -w <workspace>
aide connector run github-issues -w <workspace>
aide connector jobs -w <workspace>
aide session list -w <workspace>
```

如果还要验证 agent 交互路径，可再补：

```bash
aide chat -w <workspace> -M "检查当前 GitHub 集成是否就绪"
```

## 常见问题

### connector 没抓到 issue

检查：
- `GITHUB_TOKEN` 是否有效
- `GITHUB_REPOSITORY` 是否是 `owner/repo`
- 标签过滤是否匹配 `GITHUB_ISSUE_LABELS`

### connector 能跑，但没有持续监听

检查：
- 是否真的运行了 `aide worker <workspace>`
- 是否设置了 `AIDE_GITHUB_POLL_CRON`
- `aide workspace status <workspace>` 中 runtime 是否活跃

### 能抓到消息，但没有历史或结果

检查：

```bash
aide connector jobs -w <workspace>
aide session list -w <workspace>
aide session show <session-id> -w <workspace>
```

## 进一步参考

- 仓库级完整说明：`aide/docs/integrations/github.md`
- 通用运营检查单：`workspace-operations.md`
- 缺失 channel / connector 的交付流程：`aide/docs/integrations/channel-connector-development.md`
