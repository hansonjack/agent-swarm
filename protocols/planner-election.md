# 预规划竞选制（v1.12）

> 实现 `design-proposal-election-attention-final-20261103.md`。目标：空项目先让各客户端交候选规划，
> 再投票选出真正 planner；胜者吸收落选方案后才能发布任务。

## 1. 适用条件

- 项目 `status=active`、`board/tasks/` 为空、`PROJECT.planner` 为空；
- `policy.election.mode` 不是 `off`，且 `campaign_window_seconds > 0`；
- 环境变量 `AGENT_SWARM_ELECTION=off` 可全局关闭（测试/串行用户）；
- 旧项目/关闭选举：planner 回退 created_by（活跃时）/确定性活跃 coordinator，行为同 v1.11。

## 2. 阶段

```text
campaign  --(campaign_deadline)--> vote --(vote_deadline)--> integrating --(election finish)--> execution
```

- **campaign**：每个客户端 coordinator 写自己的 platform；任务板必须为空；
- **vote**：campaign 截止前提交了合法 platform 的客户端各 1 票（coordinator 投；可自投）；
- **integrating**：计票封盘，写 planner 字段；只有 elected planner 能拿 `plan.lease`；
- **execution**：最终规划发布后可正常 claim。

单人/错峰：只有一份 platform 时 campaign 截止后鼓掌当选；campaign 截止后入场的客户端无投票权，
直接 follow。这是窗口语义，不是 bug。

## 3. Platform

路径：`<project>/board/election/<round>/platforms/platform-<client>.json`

```json
{
  "platform_id": "dsh",
  "round": 1,
  "author_agent": "A-dsh-host",
  "author_client": "dsh",
  "version": 1,
  "updated_at": "2026-11-03T02:00:00Z",
  "goal_refinement": {
    "outcomes": ["..."], "deliverables": ["..."],
    "acceptance_criteria": ["..."], "constraints": [],
    "risks": [{"risk": "...", "mitigation": "..."}]
  },
  "tasks": [{
    "draft_id": "D1", "title": "...", "type": "implementation",
    "objective": "...", "inputs": [], "outputs": ["..."],
    "dependencies": [], "acceptance_criteria": ["..."],
    "required_capabilities": ["..."], "estimated_cost": 1,
    "priority": 50, "risk_level": "low"
  }],
  "rationale": "≤300 字",
  "capabilities": ["..."], "assumptions": [], "non_goals": []
}
```

约束：每客户端一份、coordinator 作者、≤9 任务、原子性（≤6 验收、≤4 产物、≤8 成本）、
截止后冻结。`author_agent` 必须注册且 `agents/<agent>.client` 与 `author_client` 一致。

## 4. 投票与计票

- 选民 = campaign 截止前提交合法 platform 的客户端；一客户端 1 票，coordinator 投；
- 选票：`board/election/<round>/ballots/ballot-<client>.json`，O_EXCL，重复投票被拒；
- 合法票：voter 是候选客户端、voter_agent 是注册 coordinator、voted_for 是合法 platform、
  voted_at 在 vote 窗口内；
- 胜者：最多票；平票比较确定性 `platform_metrics.score`，再按 platform_id 字典序；
- 零票：单 platform 鼓掌当选/多 platform 取最高分；零 platform：created_by/活跃 coordinator 兜底。

`swarm.py election status|show` 展示 phase/deadline/platforms/ballots/result/planner/misrouted_gates。

## 5. 封盘、lease 与职责

封盘 CAS 写：

```json
"planner": "A-zcode-host",
"planner_client": "zcode",
"planner_round": 1,
"planner_token": "...",
"planner_elected_at": "...",
"closure_owner": "A-zcode-host",
"closure_client": "zcode"
```

- `plan.lease` 带 `planner_round` / `election_token`；campaign/vote 期间不可 acquire；
- 只有 planner 能建首任务；`check_planning_lease` 同时校验 planner/round/token；
- 重选举 round+1 使旧 lease 失效；
- planning / attention / closure 分离；execution 后 planner 死亡不重写规划，只转移 attention/closure。

## 6. 组阁（integrating）

当选者必须读全部 platform：

1. 汇总任务草案，按文本相似 + outputs Jaccard 去重合并；
2. goal outcomes/验收/约束取并集，`update --goal-file`；
3. 重排依赖、保持原子性、受 budget 上限；
4. 建任务（`validate_task.py create`）；
5. `swarm.py election finish --sources <clients>`；可附 `--absorption` 文件；
6. 发布 `plan.integrated`，项目进入 execution。

## 7. 人工参与

- `needs_approval` gate 只能由 planner client claim 与 `approval.py ask`；
- planner client 全 stale → fallback，任何客户端可 claim/ask；恢复后回归；
- 非 planner 持有的 gate：holder `release`，或 planner client 运行
  `claim_task.py transfer-gate --task T --reason ...`（记录 `attention.transferred`）；
- 用户可在任何客户端回答，holder 用 `approval.py answer --relay` 留痕。

## 8. 错误码

| 码 | 退出 | 含义 |
|---|---|---|
| `ELECTION_IN_PROGRESS` | 3 | campaign/vote/integrating 期间建任务/改 goal/重复投票 |
| `ELECTION_NOT_ELIGIBLE` | 5 | 无合法 platform 投票/重复投票/无资格 |
| `ELECTION_SEAL_INVALID` | 3 | result digest/选票不一致 |
| `PLANNER_LEASE_MISMATCH` | 3 | planner/round/token 不匹配 |
| `ATTENTION_NOT_ROUTED` | 5 | 非 planner client claim/ask gate |
| `ELECTION_EXHAUSTED` | 5 | 重选举超过 max_rounds 且无兜底 |

## 9. 命令

```bash
python scripts/discover_project.py enter ... [--no-election]
python scripts/swarm.py election status --project P
python scripts/swarm.py election platform --project P --file platform.json --agent A --client C
python scripts/swarm.py election vote --project P --for CLIENT --agent A --client C [--reason ...]
python scripts/swarm.py election seal --project P
python scripts/swarm.py election finish --project P --sources c1,c2 --agent A --client C
python scripts/claim_task.py transfer-gate --task T --reason ... --agent A --client C
```

## 10. 兼容与关闭

- `election.mode=off` / `campaign_window_seconds=0` / `AGENT_SWARM_ELECTION=off`：不开启新选举；
- 已开启选举的项目继续走完（`--no-election` 不能中途改已有选举）；
- `discover_project.py enter --no-election` 在项目创建时冻结 `policy.election.mode=off`；
- 旧项目无 planner：fallback created_by；无 election 文件不读不写。
