# Worker 扇出协议（worker-fanout，A18）

> 适用对象：客户端里的 **coordinator**（主 Agent）与它 spawn 出来的 **worker**（子 Agent）。
> 依据：CONTRACT A18（角色/容量/编排/worker 一等公民）。上层入口见 `../SKILL.md`。
> 核心事实：一个客户端 = 1 个 coordinator + 若干 worker；worker 是**真实蜂群成员**——有自己的
> agent_id、claim、lease、delivery，不是"同一个 Agent 被多次调用"。

## 1. 何时触发

- `enter` 之后项目已有 board（进去/规划完），且本客户端还有容量空位。
- 可认领任务 ≥2、`client_capacity.slots_free > 0`、且确实有可分配工作需要并行。
- 已有 worker 变 stale/退出，需要补充或替换（第 8 节）。
- **不要 fan out** 的情况：只有 1 个可认领任务（coordinator 自己做）、容量已满、任务全部被
  claim、或本客户端没有 sub-agent 能力（降级为单 Agent，第 11 节）。

判定式（全部满足才 spawn）：

```text
claimable_tasks >= 2
slots_free      = capacity - active_agents            # capacity >= 1，coordinator 占 1
active_agents   = 同 client 且 last_seen 在 agent_stale_seconds 内的 agent 数
spawn_count     = min(slots_free, assignable_tasks, workers_needed)
spawn_count     > 0
```

## 2. 前置读取

1. `swarm.config.json:defaults`：`max_agents_per_client`（1..32，默认 4，coordinator 计入）、
   `agent_stale_seconds`（60..86400，默认 900）、`lease_seconds`、`claim_renew_seconds`。
2. `python scripts/swarm.py agents --project "$PROJECT_ID" --json`：每个 agent 的
   `role/parent_agent/status/last_seen/stale/current_tasks/max_concurrency`，以及
   `clients[{client,capacity,agents,active,slots_free}]`。
3. `python scripts/validate_task.py list --ready-only --json` 与
   `python scripts/claim_task.py available --limit 20 --json`：可分配任务与分数。
4. `PROJECT.json`：`status`（`archived` 时停止）、`policy.require_verification`、
   `policy.require_independent_verification_for_high_risk`、`goal.budget`。
5. 本客户端 sub-agent 能力：`../reference/worker-adapters.md` 的 spawn 表；未知客户端按"无能力"处理。
6. Worker 工作单模板：`../templates/worker/WORK_ORDER.md`；内联 prompt 模板：
   `../templates/worker/WORKER_PROMPT.md`（由 Lead 维护，按路径引用，不要在这里复制内容）。

## 3. 角色、身份与容量（A18.1/A18.2）

| 维度 | Coordinator | Worker |
|---|---|---|
| agent_id | `A-<client>-<host>` | `A-<client>-<host>-w<N>`（N=1..32，沿用现有 agent_id 规则） |
| `metadata.role` | `coordinator`（默认） | `worker` |
| `metadata.parent_agent` | — | coordinator 的 agent_id（可选，未知只告警） |
| `metadata.client_slot` | 可选（如 0） | 可选，本客户端内槽位号（如 1..capacity-1） |
| `max_concurrency` | 客户端配置 | 默认 `1` |
| 规划权 | 空项目可竞争 plan lease | **永不规划**（`needs_plan=false`、`planning.owner=false`） |
| 任务/交付 | 自己 claim + 自己交付 + 协调 | 自己 claim + 自己交付 + 向 coordinator 报告 |
| 退出顺序（v1.3） | **首个入群者（`PROJECT.created_by`）必须最后退出**：`session-guard` 在有 `active_peers` 时保持 `may_end=false` | 完成/交接后按 `session-guard` 正常退出 |

先入后出（v1.3）：项目 `created_by` 是首个入群者，默认承担 coordinator/收尾者职责。项目完成
（`completed`）后，其他 Agent 的 `session-guard --assert` 放行先退出；首个入群者必须等到
`active_peers` 为空（都退出或 stale）才允许结束，紧急情况才用 `session-guard --force` 并报告。
`enter` 返回的 `first_entrant` / `is_first_entrant` 用于识别这个角色。

容量规则（A18.2）：

- `capacity = defaults.max_agents_per_client`（默认 4，**coordinator 占 1**）。
- `active_agents` = 同 `client` 且 `last_seen` 在 `defaults.agent_stale_seconds`（默认 900s）内的
  agent 数；stale（`swarm.py agents` 的 `stale:true`）不算 active，也不占容量。
- 注册**新** agent（`enter`/`join`，含新 worker）时若 `active_agents >= capacity` →
  exit 5 `CLIENT_CAPACITY_EXCEEDED`（details: `client`、`capacity`、`active_agents`）。
  对已存在 agent 重新注册/心跳永远允许。
- `enter` 的 `data.client_capacity` = `{"client","capacity","active_agents","slots_free"}`；
  coordinator 以它为准，不要自己估算。
- 已存在的 agent 可用 `join --role --parent-agent` 更新登记（如把已有 worker 记录补上
  `parent_agent`）；这不新建 agent、不占新容量。

**容量算例（3 clients × capacity 4 = 最多 12 个 agent）**：

| client | capacity | active（含 coordinator） | slots_free | 本轮可 spawn |
|---|---:|---:|---:|---:|
| dsh | 4 | 2（coord + w1） | 2 | 2 |
| zcode | 4 | 4（coord + w1..w3） | 0 | 0 |
| workbuddy | 4 | 1（coord，1 个 stale 不计） | 3 | 3 |

合计最多 12 个 agent、本轮可 spawn `2+0+3 = 5`；若 ready 任务 7 个、需要 6 个 worker，
实际 spawn `min(5, 7, 6) = 5`，加上 3 个 coordinator 共 8 个 agent 在跑。

## 4. 步骤（Coordinator）

### 步骤 1 — 入场并确认容量

```bash
python scripts/discover_project.py enter --goal-file /tmp/agent-swarm-goal.txt \
  --agent "$COORD" --client "$CLIENT" --session "$SESSION" \
  --capabilities research,implementation,testing --max-concurrency 3 \
  --pick random --top-k 5 --jitter-ms 800 --claim --json
```

- 默认 `--role coordinator`；`data.client_capacity` 给出 `slots_free`。
- **多认领（策略 C §5.2）**：协调者 `--max-concurrency` 取 `defaults.coordinator_max_concurrency`（默认 **3**，
  原 2→3，提高在途/流水线吞吐）；worker 取 `defaults.worker_max_concurrency`（默认 1，短批次可 2）。
  claim 引擎在锁内校验 `max_concurrency`，不会超领。
- 若 `needs_plan=true` 且 `planning.owner=true`：先按 [goal-decomposition.md](goal-decomposition.md)
  规划；worker 永不做这一步。
- `PROJECT_ARCHIVED` / `wait_status=planning`：按 [goal-decomposition.md](goal-decomposition.md) 处理。

### 步骤 2 — 读 agent 面板与可分配任务

```bash
python scripts/swarm.py agents --project "$PROJECT_ID" --json
python scripts/validate_task.py list --ready-only --json
python scripts/claim_task.py available --limit 20 --json
```

记录 `active_agents/slots_free`、stale worker（要替换的）、可分配任务数 `assignable_tasks`。

### 步骤 3 — 计算 spawn 数量与模式

```text
spawn_count = min(slots_free, assignable_tasks, workers_needed)
```

- `workers_needed`：coordinator 自己做 1 个任务，其余并行；可参考
  `ceil(assignable_tasks / 期望每人任务数)`，但上限是 `slots_free`。
- **assigned 模式**（优先，适合独立批次任务，例如 25 个产品视频）：给每个 worker 分一个
  明确 `--task`；coordinator 先确认这些任务都 `ready` 且未被 live claim。
- **pull 模式**（适合动态市场）：worker 自己 `--pick random` 认领；coordinator 只给范围与限制。
- 无论哪种模式，**不要**让两个 worker 拿同一任务；coordinator 维护"已分配 task_id 集合"，
  分配前去掉 live-claimed 与已分配项。

### 步骤 4 — 生成 worker 工作单并 spawn

每个 worker 一份自包含工作单（模板 `../templates/worker/WORK_ORDER.md`；spawn prompt 用
`../templates/worker/WORKER_PROMPT.md`）。工作单**必须**含：

1. `agent_id`（`A-<client>-<host>-w<N>`，N 在容量内且不与现有 worker 冲突）、`role: worker`、
   `parent_agent`、`client`；
2. `project_id`、`home`（共享盘绝对路径，本机视角）、`skill_root`（skill 目录绝对路径）；
3. 模式：assigned 的 `--task T-###`，或 pull 模式的范围/优先级/上限；
4. 运行限制：最多连续 `wait_status=timeout` 次数（K=3）、最大任务数/墙钟上限（工作单字段，
   不是 CONTRACT 字段）；
5. 报告格式（第 10 节字段）、停止条件（第 6 节）、禁止事项（不规划、不改 board、不自验）。

spawn 通过客户端原生 sub-agent 机制（见 `../reference/worker-adapters.md`），并显式传
"skill root + home + agent id"——子 Agent 不会自动继承这些。

### 步骤 5 — Coordinator 自己认领 1 个任务

```bash
python scripts/claim_task.py claim --task T-101 --lease 1800 --json
python scripts/claim_task.py start --task T-101 --reason "coordinator execution" --json
```

除非 `assignable_tasks` 远大于容量（例如 > 2×capacity，coordinator 应做纯调度），否则
coordinator 自己也干一个，避免"只发号施令"。

### 步骤 6 — 监控

循环（每 30–60s 或每个 worker 状态变化时）：

```bash
python scripts/swarm.py agents --project "$PROJECT_ID" --json
python scripts/validate_task.py list --status review --json
python scripts/claim_task.py renew --task T-101 --lease 1800 --json   # 自己的 claim
python scripts/publish_event.py tail --limit 20 --json
```

- worker 的 claim/lease/delivery 全部在 board 上；不要靠子 Agent 的口头回复判断进度。
- stale worker（`stale:true`）→ 第 8 节替换；不要同时保留新旧两个 worker 抢同一任务。
- coordinator 自己的租约照常续，别因为调度忘记 renew。

### 步骤 7 — 验收与聚合

1. 每个 worker 的交付按 [verification.md](verification.md) 验证；**验证者优先级**见第 9 节。
2. 聚合每个 worker 的结果（第 10 节字段），记录失败/被接管/替换的 worker。
3. 结束条件：board 上不再有 `ready|claimed|in_progress|review` 的可处理任务，且没有本 client
   的 active worker 在跑；否则继续监控/补 spawn。项目级完成判定仍按
   [verification.md](verification.md) 步骤 8。

## 5. Worker 循环契约（A18.3 第 6 步）

Worker 的第一条命令固定为（把占位符换成工作单里的值）：

```bash
python scripts/discover_project.py enter --goal-file /tmp/agent-swarm-goal.txt \
  --agent "$WORKER_ID" --client "$CLIENT" --session "$SESSION" \
  --role worker --parent-agent "$COORD" \
  --capabilities research,implementation \
  --follow 60 --claim --pick random --jitter-ms 300 --json
```

- 命中任务 → `python scripts/claim_task.py start --task T-### --reason "worker start" --json`
  → 执行 → 按 `claim_renew_seconds`（默认 300s）`renew`
  → `validate_delivery.py check/submit` → 向 coordinator 报告（第 10 节）。
- `wait_status=claimed` 表示已认领；`timeout`/`no_tasks`/`planning`/`all_claimed`/`blocked`/
  `claim_failed` 见 [goal-decomposition.md](goal-decomposition.md) 步骤 2 表。
- **停止条件**：连续 `K=3` 次 `wait_status=timeout` → 退出并报告；收到
  `LEASE_LOST` / `PROJECT_ARCHIVED` / `CLIENT_CAPACITY_EXCEEDED` → 立即停止并报告；
  工作单里的最大任务数/墙钟上限到达 → 停止并报告。
- **禁止**：规划（永不 `needs_plan=true`）、创建首个任务（非 owner 会被
  `PLANNING_LEASE_HELD`）、手工编辑 `board/`、自己验证自己的任务、超过 capacity 再 spawn。

`--task T-###`（assigned 模式，仅与 `--claim` 同用）：尝试认领指定任务；不可认领/已被抢时
回退到正常候选选择，响应给出 `requested_task_id` 与
`task_assignment: "requested"|"fallback"`。worker 必须报告实际拿到的是哪个。

## 6. 认领模式：assigned vs pull

| 模式 | 何时用 | 命令 | 冲突处理 |
|---|---|---|---|
| assigned | 独立批次、任务彼此等价/可预先编号（如 25 个视频） | `enter ... --claim --task T-###` | `task_assignment=fallback` 时按 pull 继续；把实际任务写进报告 |
| pull | 动态市场、任务类型混合、依赖不断出现 | `enter ... --claim --pick random` | `CLAIM_TAKEN` → 换下一候选（≤3 次）或下一轮 follow；不重复抢 |

防重复分配：coordinator 只把"当前没被 live claim、且不在已分配集合"的任务放进工作单；
assigned 模式下 worker 回退时报告 `fallback`，coordinator 更新分配表，避免再派同一任务。
**不要**用 board 外的共享文件记录分配（board 的 claim 才是唯一事实）。

## 7. 失败、stale、替换与接管

1. `swarm.py agents` 中 `stale:true`（`last_seen` 超过 `agent_stale_seconds`，默认 900）视为
   不活跃：它不占容量，可以补一个新 worker（新 `-w<N>` id，N 不重复）。
2. 替换前确认旧 worker 的 claim：有效租约 → 不要抢；过期 → 按 [recovery.md](recovery.md)
   `claim_task.py takeover --task T --reason "worker stale > agent_stale_seconds"`。
3. 替换上限仍是 `capacity`；stale 释放的是 active 计数，不是凭空扩容。
4. worker 报 `CLIENT_CAPACITY_EXCEEDED` → 不重试 spawn，先检查 stale/退出，等空位。
5. coordinator 自己崩溃/退出：worker 继续按自己的 lease 工作；新的 coordinator 通过
   `swarm.py agents` 发现它们（`parent_agent` 可能已 stale），可接管父角色并继续验收。
6. 不接管有效租约；不删除/改写 agent 记录；worker 退出时尽量 `release` 或写交接
   （见 [recovery.md](recovery.md)）。

## 8. 验收者优先级（A18.3 第 7 步）

对 worker 的交付（按顺序选第一个可用的验证者）：

1. **其他客户端的 agent**（独立性最好）；
2. **同客户端另一个 worker**（同机不同 agent，独立上下文）；
3. **coordinator**（最后选择；coordinator 自己认领的任务，优先用 1/2 验证）。

`risk_level: "high"` 且 `policy.require_independent_verification_for_high_risk` 时，自验证直接
`PERMISSION_DENIED`；`--allow-self-verify` 只用于已记录的例外（见 [verification.md](verification.md)
步骤 7）。worker **永不自验自己的任务**。

## 9. 报告与聚合

Worker 每完成一个任务/退出前，向 coordinator 报告（文本即可；需要落盘时写本机临时文件，
不要写 `board/`）：

| 字段 | 内容 |
|---|---|
| `agent_id` / `client` / `parent_agent` | 身份 |
| `task_id` / `delivery_id` | 实际认领/交付的任务与交付号（assigned 回退时写明） |
| `artifacts` | `path` + `sha256` + `bytes`（与 delivery 一致） |
| `tests` | 命令、`exit_code`、输出路径 |
| `acceptance` | 每条验收条件 → 证据（与 delivery.acceptance 一致） |
| `known_limits` / `follow_ups` | 已知限制、后续建议 |
| `stop_reason` | `completed|timeout_x3|lease_lost|archived|capacity|run_limit` |
| `requested_vs_actual` | assigned 模式下 `requested_task_id` / `task_assignment` |

Coordinator 聚合（最终 run summary，建议写 `artifacts/` 或 `decisions/` 引用，不新增事件类型）：

- 每个 worker 一行：`agent_id`、任务、结果（verified/rejected/failed）、失败原因；
- 模式与容量：`capacity`、`spawn_count`、`slots_free_before/after`、assigned/pull；
- 替换/接管记录：旧 worker、新 worker、被接管 claim；
- 剩余 board 状态：`ready|review` 数量、未解决阻塞、下一步。

## 10. 降级模式（无 sub-agent 能力）

- 客户端没有可用的 sub-agent 机制（或 `reference/worker-adapters.md` 中标记 unknown）→
  coordinator 单 Agent 继续，**不要伪造 worker**（不编造 agent_id、不写假 claim）。
- 在 run summary 记录降级：客户端、原因、影响（并行度=1）。
- 容量 `max_agents_per_client` 可设为 1 时效果相同；这是合法配置，不是错误。
- 降级不影响 worker 契约本身：一旦换成支持 spawn 的客户端，按本协议恢复 fan-out。

## 11. 事件与产物

**不新增事件类型**。Worker 是 board 一等公民，复用现有事件：

| 事件 | 来源 |
|---|---|
| `agent.joined` / `agent.heartbeat` | worker `enter` 注册/心跳 |
| `task.claimed` / `task.renewed` / `task.released` / `task.taken_over` | worker 自己的 claim 流程 |
| `task.progress` / `task.blocked` / `task.failed` / `task.completed` | worker 执行 |
| `delivery.submitted` / `delivery.verified` / `delivery.rejected` | worker 交付 + 验证者 |
| `error.reported` | spawn 失败/降级/容量错误等 |

产物：

| 产物 | 路径 |
|---|---|
| Worker 工作单（spawn 输入） | `../templates/worker/WORK_ORDER.md` 的实例（运行时传递，不必落盘） |
| Worker 内联 prompt | `../templates/worker/WORKER_PROMPT.md` 的实例 |
| Agent 记录 | `agents/<agent_id>.json`（`metadata.role/parent_agent/client_slot`） |
| 交付/claim | `board/claims/`、`delivery/`、`board/tasks/`（由 worker 走脚本写） |
| 聚合摘要 | `artifacts/`（或事件 details），不新增 schema |

## 12. 反模式

1. **spawn 超过 capacity**：用 stale/退出状态硬扩容，触发 `CLIENT_CAPACITY_EXCEEDED`。
2. **worker 规划**：worker 看到空 board 就自己拆任务（应 `needs_plan=false`，等 owner/coordinator）。
3. **两个 worker 抢同一任务**：assigned 分配表与 live claim 不一致；必须按 board 事实分派。
4. **coordinator 只调度不干活**：任务数不远超容量时，coordinator 自己也 claim 一个。
5. **把 worker 当"重复调用同一 Agent"**：没有独立 agent_id/claim/delivery 就不是 A18 的 worker。
6. **自验自己的任务**：worker 自验 = 没有验证；按第 8 节优先级。
7. **伪造 worker 数量**：无 spawn 能力时谎报并行度。
8. **手工写 board/claims**：绕过 `O_EXCL`/fencing，直接制造重复执行。
9. **接管未过期租约**：用 `swarm.py agents` 的 `stale` 判断，过期才 takeover。
10. **不清理 stale worker 记录**：容量被幽灵占用；stale 不算 active，但记录要能识别。
11. **用口头回复代替 board**：worker 说"做完了"不等于 `delivery.verified`。

## 13. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；coordinator/worker 都通过同一条 `enter` 进入同一项目。
- [ ] 已跑 `swarm.py agents --project P --json`，拿到 `capacity/active/slots_free/stale`。
- [ ] 判定式成立（claimable≥2、slots_free>0、spawn_count>0）才 spawn；否则单 Agent。
- [ ] `spawn_count = min(slots_free, assignable, needed)`，没有超过 `max_agents_per_client`。
- [ ] 每个 worker 有独立 agent_id（`-w<N>`）、`role=worker`、`parent_agent`，工作单含 home/skill root/模式/限制/报告格式。
- [ ] 模式明确（assigned 用 `--task`，pull 用 `--pick random`）；已分配集合与 live claim 无重叠。
- [ ] worker 循环：`enter --role worker --parent-agent ... --follow 60 --claim --pick random --jitter-ms 300`；K=3 timeout 退出；`LEASE_LOST/PROJECT_ARCHIVED/CLIENT_CAPACITY_EXCEEDED` 停止报告。
- [ ] coordinator 自己 claim 了 1 个任务并正常 renew（除非任务 ≫ capacity）。
- [ ] 交付按"其他 client → 同 client 其他 worker → coordinator"顺序验证；worker 未自验。
- [ ] 聚合摘要含每 worker 结果、容量/模式、替换/接管、剩余 board 状态；无新增事件类型。
