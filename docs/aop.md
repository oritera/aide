# AOP 接入

AIDE gateway 实现中立的 AOP Envelope WebSocket，Python protobuf 生成模块位于
`intent_core.aop`，AIScan 仅作为 `intent_core.executor.aiscan` executor 接入。

## 启动

```powershell
aide gateway
```

应用端点为 `/api/aop/application/ws`。每个 binary WebSocket message 是一个
protobuf binary `aop.Envelope`；AIScan stdio 则是一行一个 protobuf JSON
Envelope。`OpenSession.node_id` 填 AIDE workspace 名。

最小顺序：`OpenSession` → `WatchEvents` → `RunTurn` → 等待 `turn_ended`。
变更请求必须使用全局唯一的 `Envelope.id`，响应通过 `Envelope.reply_to`
关联。相同请求会从
`intent.db.aop_request_journal` 重放原响应；不同请求复用 ID 返回
`ALREADY_EXISTS`。

AIDE 当前应用策略只接收 text content；非文本 content 返回 `UNIMPLEMENTED`
rejection，但协议消息本身仍按原始 protobuf 完整表达。

## 验证

```powershell
$env:PYTHONPATH='src'
python -m compileall -q src aide
pytest -q tests/unit/gateway/test_aop_service.py
```
