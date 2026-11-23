# 各客户端如何派生 worker 子 Agent

蜂群的目标是 **N 个客户端 × 每客户端 M 个 Agent**，而不是 N 个 Agent。协调者（coordinator）负责
用本客户端原生的"子 Agent / Task / Team"能力派生 worker，并把
`templates/worker/WORKER_PROMPT.md`（或填好的 `WORK_ORDER.md`）作为初始任务交给它。

## 硬规则

1. **子 Agent 必须是独立蜂群参与者**：自己的 `agent_id`（`A-<client>-<host>-w<N>`）、自己的认领、
   自己的租约、自己的交付。不要把它当成主 Agent 的一次工具调用。
2. **显式传路径**：prompt 里必须包含 skill 根目录、project id、home（非默认时）、worker agent id、
   parent agent id。子 Agent 不一定会继承你的上下文。
3. **容量硬上限**：同一 client 的活跃 Agent 数 ≤ `defaults.max_agents_per_client`（默认 4，协调者算 1）。
   例：协调者 + 3 个 worker；第 5 个会被拒绝（`CLIENT_CAPACITY_EXCEEDED`）。
4. **派生后必须确认**：`python scripts/swarm.py agents --project <P> --json` 能看到新 worker，
   `role=worker`、`parent_agent=<coordinator>`。看不到就说明没派生成功，按降级处理。
5. **不能派生子 Agent 的客户端**：协调者单 Agent 工作并在总结里写"degraded: no sub-agent capability"，
   绝不假装有 worker。
6. **不要派生超过任务数的 worker**：空闲 worker 只会空转和刷心跳。

## 已知客户端的用法（以客户端实际文档为准）

| 客户端 | 派生方式（示例） | 传递方式 |
|---|---|---|
| DSH | Team/子 Agent 工具（如 `spawn_teammate`），可多次派生；用 `list_agents`/`send_message` 协调 | 初始任务=填好的 WORKER_PROMPT；结束后收集其报告 |
| Claude Code | Task 工具 / subagent（`Task`），一次一个子任务 | prompt 作为 task 描述，输出作为报告 |
| Codex | subagent / 子进程 agent（若该版本提供）；否则降级 | prompt 作为子 agent 指令 |
| Zcode | 客户端原生 agent/subagent 工具（查其文档/设置） | 同上 |
| Qwen / WorkBuddy / 豆包 | 客户端原生 agent/subagent 工具（查文档） | 同上 |
| 仅能执行 shell 的客户端 | 无 LLM 子 Agent → 降级单 Agent | 在总结标注 degraded |

> 不确定时不要猜：先看客户端是否有"新建 Agent / 子任务 / Task / Team"入口；没有就降级。

## 策略 C：宿主弹性扩缩（autoscaler）与两类扇出

并行单位 = **agent（执行上下文）**，不是客户端。扇出分两条路，互补：

| 客户端类型 | 扇出方式 | 谁触发 | 容量上限 |
|---|---|---|---|
| 桌面（dsh/zcode/workbuddy/豆包…） | 协调者用本客户端**原生 sub-agent/Task/Team** 派生 worker | 协调者（LLM）按 worker-fanout 协议 | `max_agents_per_client`（默认 4） |
| CLI（claude_code/pi/codex/qoder/opencode/agy） | 宿主 **autoscaler** burst spawn **无头 CLI worker**（`injectViaCli` + pull prompt） | 宿主 `host/autoscaler.js` 每 tick | `cli_hard_cap`（默认 8，动态提 `client_capacity`） |

- **autoscaler 只扩「已验证 CLI」**（cli-check ok）；桌面不自动扩（桌面扇出是协调者职责）。
- 无头 worker 自己跑 `enter --role worker --claim --pick random --follow` 认领（claim 引擎锁内校验
  `max_concurrency`），做完一单立刻回任务市场领下一单（**pull 循环**）；连续 K=3 无活 / 到 run_limit 自然退出 → 缩容。
- 硬约束：单客户端 ≤ `cli_hard_cap`、全局 ≤ `global_max_agents`（默认 40）、单轮 ≤ `burst`（4）、
  两次扩容 ≥ `cooldown`（60s）；与 watchdog/竞选注入器共享 inject-lock **防双 spawn**。
- 身份 `A-<client>-auto-w<N>`（N 不与现有 worker 冲突）、`parent_agent`=该客户端协调者；
  容量由宿主写 `swarm.config.json:defaults.client_capacity.<client>`（只升不降，≤ hard_cap）。
- 观测：`GET /agent-swarm-console/api/autoscaler/status`（stats + 每项目 ready/open/contexts/扇出率）、
  `POST /autoscaler/tick`（手动触发）。**不伪造 worker**：spawn 失败/无能力就如实降级标注。

## 协调者派生流程（最小版）

```bash
# 1) 看容量与现有 agent
python scripts/swarm.py agents --project <P> --json
# 2) 看可领任务
python scripts/validate_task.py list --project <P> --ready-only --json
# 3) 对每个 worker（示例 w1..w3）：
#    - 生成 agent id A-<client>-<host>-wN
#    - 填 WORKER_PROMPT（assigned: --task T-00N；pull: 留空）
#    - 用本客户端机制派生子 Agent，把 prompt 交给它
# 4) 确认
python scripts/swarm.py agents --project <P> --json   # 应看到 role=worker、parent_agent 正确
# 5) 协调者自己也领 1 个任务，然后监控/验收/汇总
```

## 何时不要扇出

- 可领任务 < 2；
- 容量槽位 = 0（已有活跃 Agent 到上限）；
- 任务之间有强顺序依赖（先串行做前置任务）；
- 本客户端拿不到子 Agent 能力。

## 失败处理

| 现象 | 处理 |
|---|---|
| 派生失败/无此能力 | 降级单 Agent，总结标注；不要把主 Agent 重复算成 worker |
| 新 worker 未出现在 `agents` | 检查 prompt 是否包含正确 project/agent id；重试一次；仍失败则降级 |
| worker 心跳/`last_seen` 超过 `agent_stale_seconds` | 视为失联：`agents` 里 stale=true；容量槽位释放；可派生替补 |
| worker 的 claim 租约过期 | 按 `recovery.md` 先查交接/产物，再 `claim --takeover`，不要盲目重跑 |
| 超过容量 | 不要绕过；等槽位释放或减少 worker 数 |
