# 任务市场与认领协议（task-market）

> 适用对象：所有需要挑选并独占执行任务的 Agent。
> 依赖与评分事实来源：CONTRACT §7.5 / §8.1；状态机见 CONTRACT §5；失败恢复细节见 [recovery.md](recovery.md)。

## 1. 何时触发

- 通过 `/agent-swarm <goal>` 的 `discover_project.py enter` 返回 `candidates`（`needs_plan=false`）时，
  直接进入本协议第 3–5 步选择并认领。
- `enter` 返回 `wait_status=planning`（空项目规划租约在别人手里）或 `PROJECT_ARCHIVED` 时，
  分别按 5.1 / 5.2 处理（不规划、不写归档项目）。
- 每次会话启动、完成一个任务、解除阻塞、收到 `task.created`/`task.released`/`task.taken_over` 事件后。
- `score_tasks.py recommend` 返回空列表（说明市场无候选，需要分解或等待依赖）。
- 当前任务被接管/租约过期，需要重新选任务。

## 2. 前置读取

1. `swarm.config.json`：`defaults.lease_seconds`(1800)、`claim_renew_seconds`(300)、
   `defaults.score_weights`、`exploration.phase_ratios`、`exploration.pool_size`(5)、
   `defaults.plan_lease_seconds`(900)、`defaults.goal_similarity_threshold`(0.92)、
   `budget.max_total_tasks`。
2. `PROJECT.json`：`status`（`archived` 时本协议所有写操作都被拒绝）、`phase`、
   `policy.lease_seconds`、`policy.allowed_clients`、`goal.budget`、`links`。
3. `board/plan.lease.json`（若存在）：规划 owner、`lease_until`、`token`——只读，不手工改。
4. `agents/<agent_id>.json`：`capabilities`、`max_concurrency`、`current_tasks`、`last_seen`。
5. `board/tasks/*.json`：`status`、`dependencies`、`claim`、`priority`、`deadline`、`estimated_cost`。
6. `board/claims/<task_id>.json`：谁在占、`lease_until`、`fencing_token`。
7. `board/pheromone/*.json`：`success_path`/`failure_path`/`congestion` 等信号。
8. `board/events/<今天>.jsonl` 最近事件：`task.released`、`task.taken_over`、`budget.warning`。
9. **Worker 面板（A18）**：`python scripts/swarm.py agents --project P --json`——
   `agents[{agent_id,client,role,parent_agent,status,last_seen,stale,current_tasks,max_concurrency}]`
   与 `clients[{client,capacity,agents,active,slots_free}]`；容量见 [worker-fanout.md](worker-fanout.md)。

## 3. 评分公式（可解释，必须能复算）

分量归一化到 `[0,1]`：

| 分量 | 定义 |
|---|---|
| `C` capability | `required_capabilities` 为空 → `1.0`；否则 `|required ∩ agent.capabilities| / |required|` |
| `P` priority | `priority / 100` |
| `U` urgency | 有 `deadline` → `clamp((168 - hours_until_deadline)/168, 0, 1)`；否则 `clamp(age_hours/168, 0, 1) * 0.5` |
| `R` benefit | `(benefit or 50) / 100` |
| `K` cost | `clamp(estimated_cost / 10, 0, 1)` |
| `L` load | `clamp(len(agent.current_tasks) / max(agent.max_concurrency,1), 0, 1)` |

```text
base  = C*w_capability + P*w_priority + U*w_urgency + R*w_benefit - K*w_cost - L*w_load
score = base / sum(weights)            # 默认权重和为 1.0，仍做归一化；score ∈ [-1,1]
boost = clamp(Σ decayed_strength * sign, -max_boost, max_boost)   # failure_path 取 -1，其余 +1
final = clamp(score + boost, -1, 1)
```

默认权重（`swarm.config.json:defaults.score_weights`）：

| capability | priority | urgency | benefit | cost | load |
|---:|---:|---:|---:|---:|---:|
| 0.30 | 0.20 | 0.15 | 0.20 | 0.10 | 0.05 |

说明：
- `K`、`L` 是**扣分项**：高成本、高负载会压低分数。
- 权重来自配置，不在公式里写死；换项目换权重必须同步记 `project.updated`。
- 信号匹配条件：`signal.capability_tags` 与任务 `required_capabilities` 有交集，**或**
  `signal.task_ids` 含该 `task_id`。衰减与 boost 上限见 [pheromone-and-exploration.md](pheromone-and-exploration.md)。

自检入口（不要心算，跑脚本）：

```bash
python scripts/score_tasks.py explain --task T-101 --json
python scripts/score_tasks.py recommend --limit 5 --json
```

`explain` 会逐分量打印输入与结果，可直接作为"为什么选这个任务"的证据。

## 4. 候选过滤（先过滤，再评分）

按顺序排除，任一命中即跳过：

1. **状态**：`status` 不是 `ready`（`proposed`/`needs_approval` 需先推进，见
   [goal-decomposition.md](goal-decomposition.md) 步骤 6）。
2. **依赖**：任一依赖不是 `completed`；依赖处于 `cancelled|superseded` → `DEP_FAILED`，缺失 →
   `DEP_UNSATISFIED`；依赖 `dropped`（v1.10，无需处理）→ `DEP_UNSATISFIED`：先与 drop 者
   对齐（读 notes 里的原因），确需该依赖就 `transition --to ready` 重开它，不要绕开。
3. **已认领**：`board/claims/<task_id>.json` 存在且 `lease_until > now`。
4. **权限**：`PROJECT.json:policy.allowed_clients` 非空且不含自身 `client`。
5. **能力**：`required_capabilities` 与自身能力交集为空时不认领（探索例外见第 7 步，但仍需有能力
   学习成本评估）。
6. **负载**：`len(current_tasks) >= max_concurrency` → 先完成/释放再认领。
7. **高风险审批**：`risk_level: "high"` 且 `approval.required` 为真但 `approval.approved_by` 为空
   → 跳过（不是失败，等待审批）。

```bash
python scripts/claim_task.py available --limit 5 --json
```

`available` 返回依赖满足、未被认领、非我持有且带 `final` 分数的候选行。它不等于认领成功。

## 5. 步骤：认领（原子，唯一执行权）

```bash
python scripts/claim_task.py claim --task T-101 --lease 1800 --json
```

返回 `data` = claim 文档 + 任务状态；务必备份 `fencing_token`（形如 `2-9f3a2b7c`），后续
`renew/release/submit/verify` 都靠它证明执行权。

内部保证（CONTRACT §6.3）：
1. 项目锁内计算 `claim_seq = max(history seq)+1`；
2. `O_CREAT|O_EXCL` 创建 `board/claims/<task_id>.json`，已存在则冲突判定；
3. 任务锁内 CAS 更新任务 `status: "claimed"` + `claim` 对象；
4. 任一失败回滚 claim 文件，不留孤儿 claim。

认领失败判定：

| 错误码 | exit | 含义 | 动作 |
|---|---|---|---|
| `CLAIM_TAKEN` | 3 | 有效租约仍被他人持有 | 放弃该任务；不要轮询抢，改选其他任务 |
| `LEASE_EXPIRED` | 3 | 旧认领已过期但显式 `--takeover` 才可占用 | 评估是否接管，见 [recovery.md](recovery.md) 步骤 4 |
| `LOCK_TIMEOUT` | 3 | 锁竞争超时 | 退避后重试一次；仍失败换任务并 `error.reported` |
| `BUDGET_EXCEEDED` | 5 | `max_concurrency` 已满 或 预算上限 | 先释放/完成，再选 |
| `DEP_FAILED` / `DEP_UNSATISFIED` | 2 | 依赖不满足 | 选其他任务；必要时补建依赖任务 |
| `LEASE_LOST` | 3 | 提供的 fencing 与 live claim 不匹配 | 你已不是执行者，停止写入并重读状态 |

**认领失败后的重选规则**：刷新 `claim_task.py available` → 重新计算 `recommend` → 选择分数最高的
**另一个**任务。禁止对同一任务连续重试 >2 次；禁止在未拿到 claim 的情况下开始写产物。

**认领后必须 start 才能开工**：`claim` 只把任务置为 `claimed`（获得执行权），真正进入执行态要由
holder 调用 `claim_task.py start`（A2）：

```bash
python scripts/claim_task.py start --task T-101 --reason "begin implementation" --json
```

`start` 仅 holder 可调（`--agent` 必须等于 `claim.agent_id`、fencing 未变、租约未过期，否则
`LEASE_LOST`/`LEASE_EXPIRED` exit 3），任务 CAS `claimed → in_progress`，claim 本身不变，
emit `task.updated`（`details: {"from":"claimed","to":"in_progress","reason":...}`）。
`validate_task.py transition` 不允许做这个转换（holder 也只能走 `start`）。

### 5.1 规划租约（A17.3，空项目只有一个规划者）

- 文件：`<project>/board/plan.lease.json`（内部文件，不进 schema/lint、不手工编辑）：
  `project_id/agent_id/client/session_id/token/created_at/lease_until/version`；
  `lease_until = now + defaults.plan_lease_seconds`（默认 900）。
- 任务数为 0 时：无租约或已过期 → `enter` 原子获取，`planning.owner=true`、`needs_plan=true`；
  他人有效租约 → `planning.owner=false`、`needs_plan=false`、`wait_status=planning`。
- **非 owner 不得创建第一个任务**：任务数 0 且他人持有有效租约时，`validate_task.py create`
  返回 exit 3 `PLANNING_LEASE_HELD`（details 含 owner/lease_until）。看到即停止规划，改为
  `enter --follow` 等 owner 的任务。
- 规划者自己的任务出现后，`enter` 删除其租约；别人的租约等到过期。过期后下一次 `enter`
  重新竞争；租约过期前不要"接管规划"（见 [recovery.md](recovery.md)）。
- 与认领的关系：规划租约只保护"空项目首个任务"，不改变 `claim_task.py` 的租约/fencing 语义；
  拿到任务后的执行权仍只认 claim。

### 5.2 归档项目只读（A17.4）

`PROJECT.json:status == "archived"` 时：

- `claim`/`renew`/`release`/`start`、`create` task、`update` task、`submit`/`verify` delivery、
  作为 `link` target → 一律拒绝，exit 4 `PROJECT_ARCHIVED`。
- 只读命令（`available`、`recommend`、`list`、`show`、`lint`、`swarm.py status/duplicates`）仍可用。
- `discover_project.py update` 例外（可用于恢复 status）；`link` 允许 source archived 但 target active。
- 遇到 archived：停止写操作，向用户报告；按 `links`/archive reason 去 canonical 项目，
  **绝不**新建一个"同名新项目"绕过。

### 5.3 重复项目检测（A17.5）

怀疑"同一目标被两个项目各规划一套"时：

```bash
python scripts/swarm.py duplicates --threshold 0.9 --json
```

- 只读；按 normalized goal 相等 / 两两相似度 ≥ threshold 分组，返回
  `groups[{goal_key, goal, projects[{project_id,status,created_at,updated_at,tasks,live_claims,agents,
  completion_ratio}], suggested_canonical, reason}]`，exit 0。
- `suggested_canonical` 规则：完成数最多 → 任务最多 → agent 最多 → `updated_at` 最新。
- 只作为**建议**：不得据此自行合并/删除项目；把结果报告给用户或写决策记录。
- 发现相似项目时不要开始第二份计划；继续用规划租约（5.1）保护空项目。

### 5.4 Worker 认领（A18）

- Worker 是 board 一等公民：自己的 `agent_id`（`A-<client>-<host>-w<N>`）、`metadata.role=worker`、
  `parent_agent`、自己的 claim/lease/delivery；`max_concurrency` 默认 1。
- Worker 认领命令固定为
  `enter --agent <w> --role worker --parent-agent <coord> --follow 60 --claim --pick random --jitter-ms 300`，
  也可 assigned 模式 `--claim --task T-###`（不可认领时回退，响应 `task_assignment`）。
- Worker **不规划、不建首任务**（`needs_plan=false`、`planning.owner=false`；非 owner 首任务 →
  `PLANNING_LEASE_HELD`）；遇到 `CLIENT_CAPACITY_EXCEEDED`(exit 5) 停止并报告，不重试扩容。
- 认领流程与普通 Agent 相同：`claim` → `start` → `renew` → `submit`；`CLAIM_TAKEN` → 下一候选。
- 容量与 spawn 上限由 coordinator 用 `swarm.py agents` 计算；本协议的 claim 语义不变。
- 完整编排/替换/报告见 [worker-fanout.md](worker-fanout.md)。

## 6. 租约、续租、释放

| 操作 | 命令 | 规则 |
|---|---|---|
| 开始执行 | `python scripts/claim_task.py start --task T-101 --reason "begin" --json` | holder-only：`claimed → in_progress`；emit `task.updated`；claim/fencing 不变。 |
| 续租 | `python scripts/claim_task.py renew --task T-101 --lease 1800 --json` | 必须带匹配 `fencing_token`；`lease_until <= now` → `LEASE_EXPIRED`；同时更新 agent `last_seen`。 |
| 看状态 | `python scripts/claim_task.py status --task T-101 --json` | 返回 live claim + `expired` 标志 + holder。 |
| 释放 | `python scripts/claim_task.py release --task T-101 --reason "handoff to T-108" --json` | fencing 匹配 → 历史 claim 记 `released`，live claim 删除，任务回 `ready`、`claim: null`。 |
| 提交即交接 | `python scripts/validate_delivery.py submit --task T-101 --file DL.json --json` | v1.11：任务 → `review`，**自动归档 claim / `claim:null` / 释放容量槽**；验收者立刻可 verify；被拒后任务回 `ready` 无 holder，作者或他人可立即 claim。 |
| 接管 | `python scripts/claim_task.py takeover --task T-101 --reason "holder offline > lease" [--force] --json` | 只对**已过期**的 claim 有效；新 `claim_seq = old+1`，`takeover_of = 旧 fencing`。v1.13.8：同时回收旧持有者的并发槽；若旧持有者在租约过期**之后**仍有心跳（`last_seen > lease_until`），返回 `HOLDER_STILL_ALIVE`(exit 3)——它还活着只是在埋头干活，接管前先沟通或等它释放，确认无法等待时用 `--force` 并写明理由。 |

续租节奏（v1.13.8「租约跟随活性」）：**任何一次成功的 board 触碰（任意 CLI 命令、heartbeat、claim）都会自动续租**
剩余时间不足 `claim_renew_seconds`（默认 300s）的活租约，结果附在信封 `data.auto_renewed`。因此：
只要 Agent 还在跑命令，租约就不会过期；租约过期 = Agent 真的停止触碰 board ≥ 一整个租约期。
已过期的租约**不会**被自动复活——那是接管决策。长任务把 `--lease` 设成剩余工作量的上限，
不要为了"保险"申请超长租约（会阻塞别人接管）；一次长渲染/长思考（> 租约期）前后各跑一次任意
board 命令即可保活。`claim_task.py renew` 仍保留用于主动、显式的大幅续租（`--lease` 覆盖）。

`claim_task.py renew` 只更新租约与心跳相关状态；它**不**改变任务业务状态。`start` 才改变业务
状态（`claimed → in_progress`），且它不刷新租约——开工后仍要按节奏 `renew`。

## 7. 预算与并发限制

| 限制 | 默认值 | 触发结果 |
|---|---|---|
| `max_concurrency`（agent 级） | 由 `agents/<id>.json` 决定 | 认领返回 `BUDGET_EXCEEDED`(exit 5) |
| `defaults.max_open_tasks` | 60 | `create` 拒绝（exit 5） |
| `budget.max_total_tasks` | 500 | `create` 拒绝（exit 5） |
| `defaults.max_task_depth` | 4 | `create` 拒绝（exit 5） |
| `defaults.max_tasks_per_agent_session` | 12 / 24h | `budget.warning`，不阻塞但必须停止膨胀 |
| `goal.budget.max_tasks` / `max_agent_sessions` | 项目级 | 超限停止新增工作，写 `budget.exceeded` |

预算到达时：先完成手上的任务、提交真实交付；新增需求写决策提案而不是继续认领。仅关键路径任务可用
`validate_task.py create --force`（A1：只跳过预算门 open/total/depth，仍受 schema/去重/依赖校验，
并记 `budget.warning`、`task.created` 的 `details.forced = true`）。

## 8. 多 Agent 任务拆分方式

独占任务是默认。确实需要多人时，**不能多人无约定改同一产物**：

1. **拆子任务**：按 `outputs` 边界拆分，每个子任务独占自己的产物路径，`parent_task_id` 指向汇总任务：
   ```bash
   python scripts/validate_task.py create --file /tmp/T-110.json --dedup-mode strict --json
   python scripts/validate_task.py update --task T-110 --file /tmp/patch-T-110.json --expect-version 1 --json
   ```
   子任务必须各自有验收条件；父任务只负责集成/汇总，也必须可验收。
2. **研究与实现分离**：研究任务产出报告，实现任务 `dependencies: ["T-研究"]` 并引用报告路径。
3. **独立验证**：不拆同一产物，而是新建 `type: "verification"` 任务，`dedup.relation` 记
   `independent_verification`，写明独立目的与不同证据路径（见 [deduplication.md](deduplication.md)）。
4. **协作需求信号**：跨能力任务可发 `collaboration_need` 信号吸引互补 Agent：
   ```bash
   python scripts/score_tasks.py pheromone add --kind collaboration_need \
     --tags research,implementation --tasks T-101 \
     --p0 0.5 --evidence research/T-101-protocol.md --note "needs research+implementation pair" --json
   ```
5. **共享产物唯一所有者**：`artifacts/<path>` 在同一时刻只允许一个 claim 的 Agent 写入；其他 Agent
   通过交接（[recovery.md](recovery.md)）或补丁任务获得写入权。

## 9. 选择策略：探索/利用与随机抽取（A16.3）

### 9.1 探索/利用比例

- `phase_ratio = exploration.phase_ratios[project.phase]`，可用 `--explore` 覆盖。
- 候选池 = 可认领任务按 `final` 降序取前 `pool_size`(5)。
- `explore_pick`：候选中满足任一条件的最高分任务——能力覆盖 < 0.5、`type` ∈
  {`verification`,`research`}、`tags` 含 `explore`。
- `recommended`：以概率 `phase_ratio` 取 `explore_pick`，否则取最高分候选；随机种子默认
  `sha256(project_id + agent_id + date)`，用 `--seed` 可复现。

| 项目阶段 `phase` | `phase_ratio` 探索 | 利用 |
|---|---:|---:|
| `discovery` | 0.7 | 0.3 |
| `design` | 0.5 | 0.5 |
| `implementation` | 0.25 | 0.75 |
| `integration` | 0.15 | 0.85 |

探索是**建议不是强制**：忽略 `explore_pick` 时必须在任务 `notes` 或 `task.progress` 事件里写明理由
（例如"该探索任务需要我没有的 capability"）。更多信号机制见
[pheromone-and-exploration.md](pheromone-and-exploration.md)。

### 9.2 随机/探索式取任务与防惊群（A16.3）

真实蜂群里客户端**错峰**入场，但也可能在相近时刻取任务；`enter --claim` / `recommend` 支持：

| 选项 | 取值 | 语义 |
|---|---|---|
| `--pick` | `score`（默认）\| `random` \| `explore` | 真实蜂群用 `random`。 |
| `--top-k` | 默认 5 | 只在得分最高的 top-k 个**合格**候选里抽。 |
| `--jitter-ms` | 默认 0，上限 5000 | claim 前随机 sleep，错开同一秒的抢单。 |
| `--seed` | 默认 `sha256(agent_id + "%Y%m%d%H%M" UTC)` | 可复现：同一 Agent 在不同机器/时区按 **UTC 分钟** 得同一种子；换分钟或换 Agent 才变。 |

- `random`：在 top-k 内按权重**加权抽样**，权重 = `final` clamp 到 `≥0.05`；**绝不**越过
  eligibility 过滤（依赖未完成、无权限、已认领、风险未审批的任务永远不进入抽样池）。
- `explore`：优先 `exploration_pick == true` 或能力覆盖 < 0.5 的候选。
- 为什么防惊群：若所有客户端都取"最高分"，同一时刻入场的机器会同时抢同一个任务；
  随机 + jitter 把选择摊开，各自大概率命中不同任务，减少无效 claim 竞争。
- 竞争仍由原子 claim 裁决：`CLAIM_TAKEN`(exit 3) 时**换下一候选**（≤3 次），而不是盯着同一任务重试；
  仍无候选就进入有界 `enter --follow` 等待。
- 3 次尝试全部失败（`claim_errors` 非空）时，follow 本轮返回 `wait_status=claim_failed`；
  下一轮重新抽样，不要对同一批候选死磕。
- 后续轮次同样对称：`score_tasks.py recommend --limit 5 --pick random --seed N --json`，
  不要"只挑最高分、死等一个人"。
- 响应含 `pick: {strategy, seed, top_k, chosen_task_id, alternatives}`，可作为"为什么选它"的证据。

### 9.3 空闲 Agent 继续找活

- 没有可认领任务时**不要退出会话**：`enter ... --follow 900 --poll-interval 15`（有界，到期 exit 0）。
- 每轮重读 board、不释放 claim、`agent.heartbeat` ≤60s/次；出现候选且 `--claim` 已设置就认领。
- `wait_status = timeout|no_tasks|planning|all_claimed|blocked|claim_failed` 对应动作见
  [goal-decomposition.md](goal-decomposition.md) 步骤 2；下轮可以再次 follow。
- `takeover_ready` 只是报告：按 [recovery.md](recovery.md) 判断是否接管，禁止自动抢。

## 10. 产物

| 产物 | 路径 | 必含 |
|---|---|---|
| 认领 | `board/claims/<task_id>.json` | `claim_seq`、`agent_id`、`client`、`session_id`、`claimed_at`、`lease_until`、`renewed_at`、`fencing_token`、`status:"active"`、`version` |
| 历史认领 | `board/claims/history/<task_id>.<claim_seq>.json` | 终态 `released|expired|taken_over|completed`，`claim_seq` 永不复用 |
| 任务状态 | `board/tasks/<task_id>.json` | `status:"claimed"` 后经 `start` 变 `"in_progress"`；`claim` 对象与 live claim 的 `fencing_token` 一致 |
| Agent 登记 | `agents/<agent_id>.json` | `capabilities`、`max_concurrency`、`current_tasks`、`last_seen` |

结构对齐 `../schemas/claim.schema.json` 与 `../schemas/task.schema.json`。

## 11. 事件

| 事件 | 触发点 | `summary` 要点 |
|---|---|---|
| `agent.joined` | 首次 join | agent_id、client、capabilities |
| `agent.heartbeat` | 心跳（60s 内去重） | 存活与 current_tasks 数量 |
| `task.claimed` | claim 成功 | task_id、lease、fencing token |
| `task.updated` | `claim_task.py start` | `claimed → in_progress`、reason |
| `task.renewed` | renew 成功 | 新 `lease_until`；60s 内可静默 |
| `task.released` | release | 原因、回到 `ready`、未完成项 |
| `task.taken_over` | takeover | 旧 fencing、新 claim_seq、接管理由 |
| `task.progress` | 执行中的阶段结果 | 完成/剩余/风险，不写流水账 |
| `task.blocked` / `task.unblocked` | 阻塞与解除 | 缺什么、谁提供、何时可继续 |

## 12. 失败与阻塞处理

| 情况 | 动作 |
|---|---|
| 所有候选都被认领（`all_claimed`） | 不空转、不抢活：用 `enter ... --follow 900 --poll-interval 15` 等下一轮；可先去补研究/验证任务。 |
| `wait_status=no_tasks` | 首入者尚未规划：自己承担规划，或下一轮再 follow。 |
| `wait_status=blocked` | 只剩依赖未满足的任务：补依赖任务或下一轮再看，不要把阻塞任务硬认领。 |
| `wait_status=claim_failed` | 有候选但 3 次 claim 全在竞争中失败（`claim_errors` 非空）：下一轮重新 `enter --follow` 抽样，别重复同一批候选。 |
| `wait_status=planning` | 空项目由别人持有规划租约（`planning.owner=false`）：**不要规划/建首任务**，follow 等 owner 的任务；见 5.1。 |
| `PLANNING_LEASE_HELD`(exit 3) | 你不是规划 owner：立即停止创建首任务，改为 follow；不手工删租约、不换项目绕过。 |
| `PROJECT_ARCHIVED`(exit 4；`enter` 为 exit 5) | 归档项目只读：停止 claim/create/update/submit/verify；报告用户并按 `links` 去 canonical 项目。 |
| 怀疑重复项目 | 先跑 `swarm.py duplicates --json` 报告 `groups`/`suggested_canonical`；不自行合并、不开始第二份计划。 |
| 依赖任务被 `cancelled|superseded` | 不再等待；重排依赖或新建替代任务。 |
| 任务实际成本远超 `estimated_cost` | 用 `update` 提高估算并说明；若超预算则 `release` + 拆小任务。 |
| 发现自己能力不足 | 立即 `release --reason "capability gap"`，让更合适的 Agent 认领；不要硬做。 |
| 认领后客户端即将离线 | 先 `release`（若工作未开始）或写交接（见 [recovery.md](recovery.md)）。 |
| `CLAIM_TAKEN`(exit 3) | 说明别人先到：按 `claim_errors`/candidates 换下一个候选（≤3 次），别反复抢同一任务；仍无候选则 follow。 |
| 事件速率超限（`BUDGET_EXCEEDED` exit 5） | 减少 `task.progress` 频率；`task.completed|task.failed|delivery.verified|error.reported` 始终可记录。 |

## 13. 反模式

1. **看到 `ready` 就开始干**：不认领直接写产物，两个客户端同时改同一文件。
2. **只挑最高分**：所有机器都取 top-1，相近入场时会同时抢同一任务，制造惊群与无效竞争。
3. **不用 jitter/随机**：不设 `--jitter-ms`、`--pick score`，跨机场景下 claim 冲突显著增多。
4. **空闲就退出**：没有可认领任务就结束会话，而不是有界 `--follow` 等下一轮。
5. **忽略错峰事实**：假设某个客户端在线并等待它，而不是以共享盘状态为准。
6. **自己生成 claim 文件**：手工写 `board/claims/`，绕过 `O_EXCL` 与 `claim_seq`。
7. **用旧 fencing 续租**：接管后旧 Agent 继续 `renew`，污染新执行者的状态。
8. **为"保险"申请长租约**：客户端离线后任务被锁 1 小时以上。
9. **无约定多人改同一产物**：不拆子任务、不声明独立验证，直接并行写同一文件。
10. **认领失败后反复抢同一任务**：制造锁竞争与事件噪音（应换候选或 follow）。
11. **忽略 `budget.warning`**：任务树持续增长，最终整盘停滞。
12. **把 `available`/`candidates` 的结果当成锁**：列表会过期，只有 `claim` 成功才算数。
13. **跳过探索理由**：忽略 `explore_pick` 却不记录原因，反馈机制失效。

## 14. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；用同一条 `enter` 进入已有项目并从 `candidates` 取候选，未询问用户项目/执行者。
- [ ] 已读 `PROJECT.json:status`；`archived` 时未做任何写操作（claim/start/create/update/submit/verify），按 link 去 canonical。
- [ ] 空项目规划前确认 `planning.owner=true`；`wait_status=planning` 时只 follow，未创建首任务、未触发 `PLANNING_LEASE_HELD`。
- [ ] 怀疑重复项目时已跑 `swarm.py duplicates --json`，只报告 `suggested_canonical`，未自行合并。
- [ ] 已读取配置、项目策略、自身能力/负载，并用 `available`/`recommend` 取候选。
- [ ] 跨机/相近时刻入场时使用 `--pick random --top-k 5 --jitter-ms 800`（或 `explore`），没有一律抢 top-1。
- [ ] 候选已按状态/依赖/权限/负载/审批过滤，不是只看分数；`CLAIM_TAKEN` 后换下一候选而不是死磕。
- [ ] 通过 `claim_task.py claim` 获得执行权并记录 `fencing_token`；未认领就不写产物。
- [ ] 开工前用 `claim_task.py start` 把任务置 `in_progress`（holder-only），未用 transition 绕过。
- [ ] 已按 `claim_renew_seconds` 续租，未让租约无声过期；慢盘按 verify-share 推荐值调整。
- [ ] 无可认领任务时用有界 `--follow 900 --poll-interval 15` 继续找活，未直接退出或空转。
- [ ] 多 Agent 场景已拆子任务/独立验证，产物路径无重叠；预算/并发上限已检查。
- [ ] Worker（若有）从 `swarm.py agents` 的容量内 spawn，认领走 `--role worker --parent-agent`，未规划、未超 `CLIENT_CAPACITY_EXCEEDED`。
- [ ] 关键动作已 emit 对应事件（claim/start/renew/release/takeover/progress/blocked）。
