# Aide 文档索引

## 快速上手

- [Quick Start](getting-started/quickstart.md) — 安装与第一个 Agent

## intent-lang（Python DSL）`[Experimental]`

> intent-lang 处于实验阶段，API 可能发生变化。

- [使用指南](intent-lang/guide.md) — State、Intent、@intent 装饰器、组合算子、流程控制
- [Intent 逻辑](intent-lang/intent-logic.md) — 六大定律的形式化推导

## intent-core（APG 运行时）

- [APG 设计文档](intent-core/apg-design.md) — Agent Pattern Graph 的完整设计：动机、节点类型、执行语义、Prompt 编译
- [APG Supervisor FSM](intent-core/apg-supervisor-fsm.md) — 解释 APG 图如何被固定的 4 节点 Supervisor 逐步执行，并结合内置 pattern 实例说明实际路由方式
- [事件系统](intent-core/event-system.md) — EventBus、RuntimeEvent 层次、订阅与流式消费

## intent-claw（编排层）

- [intent-claw 文档](intent-claw/README.md) — 包含阅读顺序建议
  - [总览](intent-claw/overview.md) — 快速开始与核心架构
  - [核心概念](intent-claw/concepts.md) — Workspace、Session、Channel、Connector 语义边界
  - [Prompt 构造](intent-claw/prompt-construction.md) — System / User prompt 生成逻辑
  - [统一执行链](intent-claw/execution-gateway.md) — ExecutionRequest → AgentLoop → Executor 全流程
  - [调度架构](intent-claw/scheduling.md) — 串行化、并发控制、定时任务
  - [Workspace 生命周期](intent-claw/workspace-lifecycle.md) — 启动、热重载、关闭
  - [Hooks](intent-claw/hooks.md) — 生命周期钩子 payload 与返回契约
  - [HITL Bridge](intent-claw/hitl-bridge.md) — 人机协作审批桥接
  - [Gateway API](intent-claw/gateway-api.md) — HTTP API 端点
  - [测试指南](intent-claw/testing.md) — 测试分层与回归命令

## aide CLI

- [CLI 参考](aide/cli-reference.md) — 所有命令与用法

## 集成

- [GitHub 集成](integrations/github.md) — GitHub Channel 与 Connector 配置

