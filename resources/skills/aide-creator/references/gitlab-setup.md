# GitLab 集成配置

## 适用场景

当 workspace 需要处理 GitLab issue、note、merge request note，或通过轮询持续检查带标签的问题时，使用这份参考。

先记住两点：
- `aide` 是帮助用户构建数字助理的工具；GitLab 只是这个助理的事件源和协作面
- 默认仍然是单 workspace 运营，`aide gateway` 不是前提
- `workspace update --connectors ...` 使用的资源名应先从 `aide workspace catalog` 确认

## 推荐资源组合

常见组合：

```bash
aide workspace update <workspace> \
  --skills "git_ops,gitlab_ci,code_review" \
  --patterns plan_and_execute \
  --connectors "<gitlab-resource-from-catalog>"
```

说明：
- `gitlab_ci` 负责 GitLab 侧协作和 git 语义
- `code_review` 适合 MR / issue 驱动的代码处理场景
- connector 资源名不要写死；先看 `aide workspace catalog`

## 运行时前置环境

GitLab 运行依赖 shell / 进程环境变量。不要假设存在专门的 workspace 环境变量子命令。

最少需要：

```bash
export GITLAB_TOKEN=glpat_xxxxxxxxxx
export GITLAB_PROJECT_ID=12345678
```

自建 GitLab 常见还需要：

```bash
export GITLAB_URL=https://gitlab.example.com
```

常见可选项：

```bash
export GITLAB_ISSUE_LABELS=aide
export AIDE_GITLAB_POLL_CRON="*/10 * * * *"
```

## 启动方式

### 常驻轮询模式

在设置好环境变量后启动当前 workspace 的 worker：

```bash
aide worker <workspace>
```

如果设置了 `AIDE_GITLAB_POLL_CRON`，connector 会在 worker 运行期间注册轮询任务。

### 手动验证模式

先触发一次 connector：

```bash
aide connector list -w <workspace>
aide connector run gitlab-issues -w <workspace>
```

`gitlab-issues` 是当前 GitLab issue connector 的常见运行名。实际可触发名称以 `aide connector list -w <workspace>` 的输出为准。

## 验证顺序

```bash
aide workspace status <workspace>
aide connector list -w <workspace>
aide connector run gitlab-issues -w <workspace>
aide connector jobs -w <workspace>
aide session list -w <workspace>
```

如果还要验证 agent 交互路径，可再补：

```bash
aide chat -w <workspace> -M "检查当前 GitLab 集成是否就绪"
```

## 常见问题

### connector 没抓到 issue / note

检查：
- `GITLAB_TOKEN` 是否有效
- `GITLAB_PROJECT_ID` 是否正确
- 自建实例下 `GITLAB_URL` 是否正确
- 标签过滤是否匹配 `GITLAB_ISSUE_LABELS`

### connector 能跑，但没有持续监听

检查：
- 是否真的运行了 `aide worker <workspace>`
- 是否设置了 `AIDE_GITLAB_POLL_CRON`
- `aide workspace status <workspace>` 中 runtime 是否活跃

### 能抓到消息，但没有历史或结果

检查：

```bash
aide connector jobs -w <workspace>
aide session list -w <workspace>
aide session show <session-id> -w <workspace>
```

## 进一步参考

- 仓库级完整说明可从 `aide/src/intent_claw/workspace/resources/gitlab.yaml` 和相关集成文档继续深入
- 通用运营检查单：`workspace-operations.md`
- 缺失 channel / connector 的交付流程：`aide/docs/integrations/channel-connector-development.md`
