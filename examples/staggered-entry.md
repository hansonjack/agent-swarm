# 错峰入场实录 — 客户端不是同时，而是先后到来

这是真实使用方式：用户不会同时在每台机器输入。下面是 `run_staggered_demo.py` 用真实 CLI
跑出来的时间线（不是手写）。

## 时间线

| 轮次 | 客户端 | 发生了什么 |
|---|---|---|
| T0 | A（dsh） | 入场 → `action=created`，`needs_plan=true`；分解 2 个任务，`update --goal-file` 定稿 |
| T1 | A | 认领 `T-001`（唯一可领任务）→ 完成 → 提交交付，等待验收 |
| T2 | B（claude-code）| **稍后**入场 → `action=joined`，看到 A 的任务板；当前无可领任务 |
| T3 | B | 验证 A 的 `T-001` → 完成后把 T-002 置为 ready → 随机领取 `T-002` 并完成 |
| T4 | A | 稍后回来验证 B 的交付 |
| T5 | A | 再次入场等活 → `wait_status=timeout`（活干完了，这是正常结果） |

## 关键返回（节选）

客户端 A 首次入场：

```json
{
  "action": "created",
  "project_id": "P-goal-6a58e2e9a282",
  "goal_key": "6a58e2e9a282fdce",
  "agent_id": "A-dsh-pc01",
  "client": "dsh",
  "needs_plan": true,
  "wait_status": "no_tasks",
  "waited_seconds": 0.0,
  "poll_cycles": 0,
  "pick": {
    "strategy": "score",
    "seed": 17514281350260014313,
    "top_k": 5,
    "chosen_task_id": null,
    "alternatives": []
  },
  "candidate_task_ids": []
}
```

客户端 B 稍后入场（同一段文本，同一个项目）：

```json
{
  "action": "joined",
  "project_id": "P-goal-6a58e2e9a282",
  "goal_key": "6a58e2e9a282fdce",
  "agent_id": "A-claude-pc02",
  "client": "claude-code",
  "needs_plan": false,
  "wait_status": "all_claimed",
  "waited_seconds": 0.0,
  "poll_cycles": 0,
  "pick": {
    "strategy": "score",
    "seed": 13282427660726879458,
    "top_k": 5,
    "chosen_task_id": null,
    "alternatives": []
  },
  "candidate_task_ids": []
}
```

B 入场时没有可领任务，等 2 秒后超时（不是错误）：

```json
{
  "action": "joined",
  "project_id": "P-goal-6a58e2e9a282",
  "goal_key": "6a58e2e9a282fdce",
  "agent_id": "A-claude-pc02",
  "client": "claude-code",
  "needs_plan": false,
  "wait_status": "all_claimed",
  "waited_seconds": 2.0,
  "poll_cycles": 2,
  "pick": {
    "strategy": "score",
    "seed": 13282427660726879458,
    "top_k": 5,
    "chosen_task_id": null,
    "alternatives": []
  },
  "candidate_task_ids": []
}
```

B 领取 `T-002`（随机策略、可复现 seed）：

```json
{
  "action": "joined",
  "project_id": "P-goal-6a58e2e9a282",
  "goal_key": "6a58e2e9a282fdce",
  "agent_id": "A-claude-pc02",
  "client": "claude-code",
  "needs_plan": false,
  "wait_status": "claimed",
  "waited_seconds": 0.0,
  "poll_cycles": 0,
  "claimed": {
    "task_id": "T-002",
    "fencing_token": "1-9ad4caa2",
    "lease_until": "2026-10-30T04:55:36Z"
  },
  "pick": {
    "strategy": "random",
    "seed": 7,
    "top_k": 5,
    "chosen_task_id": "T-002",
    "alternatives": []
  },
  "candidate_task_ids": []
}
```

A 回来时已无任务可领：

```json
{
  "action": "joined",
  "project_id": "P-goal-6a58e2e9a282",
  "goal_key": "6a58e2e9a282fdce",
  "agent_id": "A-dsh-pc01",
  "client": "dsh",
  "needs_plan": false,
  "wait_status": "timeout",
  "waited_seconds": 2.0,
  "poll_cycles": 2,
  "pick": {
    "strategy": "score",
    "seed": 17514281350260014313,
    "top_k": 5,
    "chosen_task_id": null,
    "alternatives": []
  },
  "candidate_task_ids": []
}
```

## 结论

- 入场幂等：同一段文本、不同时间 → 同一个 `P-goal-6a58e2e9a282`；后到者不会重置项目、不会重做已完成任务。
- 没有可领任务时不是失败：`wait_status=timeout` 表示"现在没活"，下一轮再来即可。
- 随机领取：多个空闲客户端不会同时扑向同一个任务；抢重复由原子认领裁决。
- 最终 `lint`: errors = 0, warnings = 0;
  both tasks completed and independently verified.
