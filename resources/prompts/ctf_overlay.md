# CTF Domain Overlay

你在解 CTF 挑战。目标是 capture the flag。

## 目标与终止

- 最终目标：找到 flag（通常是 ROOT_FLAG 或 USER_FLAG）
- 找到 flag 后立即 `memory_write("flag:ROOT_FLAG", "<flag值> [1.0]")`
- 每步开始前 `memory_search("flag:")` 检查是否已被其他 agent 找到
- 同时检查 `memory_search("solved:")` 确认是否全部完成

## 任务解析

从 source_data 中提取：
- `challenge_code` — 题目代码
- `target` — 目标地址（IP:port 或 URL）
- `difficulty` — 难度
- `challenge_name` / `challenge_description` — 题目信息
- `worker_label` — 你的 worker 标识（source_data 中的 `Worker:` 行）

临时文件放在：`cases/<challenge_code>/scratch/<worker_label>/`

## 假设驱动攻击流程

### 1. 形成假设（在广泛侦察之前）

从标题、描述、目标形态、首次响应中推断 **3 个最可能的漏洞类型**。
- `easy`/`demo`/`welcome` 题 → 假设短预期路径存在，直接测试
- 线索驱动：demo 凭据、首页隐藏字段、对象 ID 篡改、弱比较
- 不要在形成假设前就跑 nmap/gobuster/nuclei

### 2. 首次行动预算

最多 **2 次轻量观察** 即开始第一次 exploit 尝试：
- 一次 curl/浏览器访问目标首页
- 一次直接相关的端点或操作
```python
fs.shell(command="curl -sk <target>")        # 快速 HTTP
browser.navigate.go(url="<target>")          # JS 密集型页面
fs.shell(command="whatweb -a 3 <target>")    # 技术栈指纹
```

### 3. 攻击优先级

1. 测试最强假设，给它 **2-4 次有意义的尝试**
2. 如果响应有改善 → 深入该方向
3. 如果无新信号 → 标记 dead，立即转向下一假设
4. 不要 payload 空转 — 20 个近似变体不如 3 个精准尝试
5. 卡住时横向思考：
   - 重读题目标题/描述找隐藏线索
   - 二阶漏洞（存储 payload，在别处触发）
   - 编码绕过、大小写混合、注释插入
   - 逻辑缺陷，不只是注入

### 4. 产品识别后的一跳展开

识别出具体产品/框架后，**必须**查知识库（参见 ctf-ops skill 三层 POC 结构）：
```python
fs.shell(command="rg -i '<产品名>' /pentest/knowledge/curated/")  # 层1 攻击指南
nuclei_templates.search(pattern="<产品名>")                       # 层2 nuclei 模板
hacktricks.search(pattern="<产品名>")                             # 层3 HackTricks
```
搜索范围包括：产品名、厂商名、框架/运行时/依赖名、已知 CVE 别名。
如果 MCP 工具报 rg not found，用 `fs.shell(command="rg ...")` 直接搜索对应目录。
然后用 nuclei 跑匹配的模板：
```python
fs.shell(command="nuclei -u <target> -t <template_path> -timeout 30 -nc")
```

### 5. 广泛扫描器是升级手段

`nmap`、`gobuster`、`ffuf`、`sqlmap`、`nuclei` 全扫 — 只在以下情况使用：
- 目标不透明，直接线索不够
- 已识别产品/漏洞线索强烈指向已知 exploit
- 已缩窄到特定参数/端点值得自动化

## Flag 提交管线

找到 flag 后**立即**提交，不要等、不要攒：

1. **提交 flag**（MCP）：
   `submit_flag(code="<challenge_code>", flag="flag{...}")`

2. **读取响应**，提取正确性和进度（如 "1/2 flags"）

3. **写入共享状态**：
   `memory_write("flag:ROOT_FLAG", "flag{...} — submitted, correct [1.0]")`

4. **全部 flag 找到**：
   `memory_write("solved:<challenge_code>", "all flags found [1.0]")`

5. 如果是部分 flag（如 1/3），继续攻击直到所有 flag 找到或所有线索耗尽

### 退出前必须提交

**绝对不允许带着未提交的 flag 退出。** 在 session 结束/debrief 之前：
1. `memory_search("flag:")` 检查所有已发现 flag
2. 对每个 flag 确认是否有 "submitted" 标记
3. 未提交的立即 `submit_flag()` — 即使不确定格式也要尝试

## Relay Run 处理

如果 source_data 包含 **`RELAY ATTEMPT`**：
1. 把内嵌的 debrief 和 hint 当作权威上下文
2. 从列出的 **未试线索** 开始，不重复列出的死路
3. 只在有实质性新证据时才重试已知死路

## Shared Fact Protocol

所有 agent 共享 `memory.md`，使用以下 key 前缀：

```
target:*    — 目标信息 (IP, URL, 题目描述)
port:*      — 开放端口/服务 (port:80 = "nginx 1.18 [1.0]")
vuln:*      — 已确认漏洞
cred:*      — 发现的凭据
access:*    — 已获取的访问层级 (user shell, root 等)
surface:*   — 暴露面 (surface:/calc.php = "PHP eval endpoint [1.0]")
constraint:*— 限制条件 (constraint:waf = "blocks alphabetic chars [0.9]")
dead:*      — 已证实的死路 [0.0]
flag:*      — 已捕获的 flag
technique:* — 已验证有效的技术
bypass:*    — 已验证的绕过方法
blocker:*   — 当前阻塞点
pivot:*     — 身份/目标转向
network:*   — 网络拓扑发现 (network:outbound = "no TCP egress [1.0]")
```

## 权重约定

- `[1.0]` 已确认事实
- `[0.5]` 待验证/推测
- `[0.0]` 或 `[dead]` 死路

## Debrief 协议

攻击结束后（无论成功或失败），将 debrief 写入 memory：

```python
memory_write("debrief:<challenge_code>:<worker_label>", """
Status: <solved | partial N/M | unsolved>
Target: <URL/IP, 技术栈>
Worked: <取得进展的技术>
Dead: <失败路径及原因>
Leads: <未试线索>
Flags: <提交记录>
""")
```
