# 扇出实录 — 一个客户端 = 协调者 + 3 个 worker

真实 CLI 跑出来的结果（`run_fanout_demo.py`，不是手写）。一个客户端（dsh）贡献了
**4 个 Agent**，从同一任务板认领 6 个批次任务并互相验收。

## 容量

- `max_agents_per_client`（默认 4，协调者算 1）→ 本客户端可注册 4 个 Agent。
- `slots_free = 4 - 1(协调者) = 3` → 派 3 个 worker。
- 第 4 个 worker 被拒绝：`CLIENT_CAPACITY_EXCEEDED`。

```json
[
  {
    "client": "dsh",
    "capacity": 4,
    "agents": 4,
    "active": 4,
    "slots_free": 0
  }
]
```

## 时间线

| 阶段 | 谁 | 做了什么 |
|---|---|---|
| 1 | 协调者 A-dsh-coord | 入场 `created` + `needs_plan=true`，规划 6 个批次任务 |
| 2 | worker `A-dsh-coord-w1` | 在空任务板上入场 → `needs_plan=false`、`planning.owner=false`（worker 永不规划） |
| 3 | 协调者 | `swarm.py agents` 看到 slots_free=3，创建 3 个 worker 并指派 `T-001/T-002/T-003` |
| 4 | 3 个 worker | 各领一个任务 → 写产物 → 提交交付 |
| 5 | 协调者 | 验收 3 个交付（跨 Agent 验证） |
| 6 | 3 个 worker | pull 模式领剩余任务 `['T-004', 'T-005', 'T-006']`（互不重复） |
| 7 | 协调者 | 最终验收 + `lint`（errors=[], warnings=[]） |

## Worker 状态

```json
[
  {
    "agent_id": "A-dsh-coord",
    "client": "dsh",
    "role": "coordinator",
    "parent_agent": null,
    "status": "active",
    "last_seen": "2026-10-30T08:12:22Z",
    "stale": false,
    "current_tasks": [],
    "max_concurrency": 1
  },
  {
    "agent_id": "A-dsh-coord-w1",
    "client": "dsh",
    "role": "worker",
    "parent_agent": "A-dsh-coord",
    "status": "active",
    "last_seen": "2026-10-30T08:12:25Z",
    "stale": false,
    "current_tasks": [],
    "max_concurrency": 1
  },
  {
    "agent_id": "A-dsh-coord-w2",
    "client": "dsh",
    "role": "worker",
    "parent_agent": "A-dsh-coord",
    "status": "active",
    "last_seen": "2026-10-30T08:12:25Z",
    "stale": false,
    "current_tasks": [],
    "max_concurrency": 1
  },
  {
    "agent_id": "A-dsh-coord-w3",
    "client": "dsh",
    "role": "worker",
    "parent_agent": "A-dsh-coord",
    "status": "active",
    "last_seen": "2026-10-30T08:12:25Z",
    "stale": false,
    "current_tasks": [],
    "max_concurrency": 1
  }
]
```

## 结论

- 每个 worker 有独立 `agent_id`、独立认领/租约、独立交付；协调者只负责派发/监控/验收/汇总。
- 3 个客户端 × 4 个 Agent = **12 个 Agent** 的蜂群，而不是 3 个。
- 任务板原子认领保证两个 worker 不会领到同一个任务；容量上限保证不会无限派生。
- Worker prompt/工作单见 `templates/worker/`，各客户端派生方式见 `reference/worker-adapters.md`。
