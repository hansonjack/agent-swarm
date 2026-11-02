# 目标分解协议（goal-decomposition）

> 适用对象：所有加入蜂群的 Agent。上层入口见 `../SKILL.md`；本文件只写操作细节。
> 所有命令在 skill 根目录执行，`--home` / `--project` / `--agent` 可用环境变量替代。
> **部署前提（A16）**：客户端在**不同机器**上，共享 board 是同一台网络盘（SMB/NFS/NAS），各机把
> 同一个共享目录挂成相同的 `AGENT_SWARM_HOME`；OpenViking 是**共享记忆层**（一个蜂群一个 OV
> 服务/租户，跨客户端可见，A16.4），不是每台机器各自的私有记忆。
> 共享盘部署、`verify-share`、UNC 路径与延迟注意见 [cross-machine.md](cross-machine.md)；OV 的
> 本地用法见 [openviking-swarm.md](openviking-swarm.md)。

```bash
# 每台机器路径可能不同（UNC 或挂载盘符），但指向同一个共享目录
export AGENT_SWARM_HOME='\\fileserver\swarm\home'
export AGENT_SWARM_AGENT=A-dsh-host01
export AGENT_SWARM_CLIENT=dsh
export AGENT_SWARM_SESSION=sess-abc
```

## 1. 何时触发

- 客户端收到用户的 `/agent-swarm <goal + context>`；**错峰入场是常态**——各客户端不同时在线，
  可能相隔几分钟到几小时，任意时刻才来取任务。
- 需要在已有项目上继续工作：同一条 `enter` 命令重复执行（幂等）。
- 项目 `phase` 处于 `discovery` 或 `design`，计划明显不足。
- 现有任务全部被认领/完成，但 `GOAL.md` 的验收条件仍有未覆盖项。
- 执行中发现缺口需要新增任务（见 [implementation.md](implementation.md) 第 7 步）。
- `validate_task.py lint` 报 `DEP_CYCLE`、或依赖链上出现取消/取代任务需要重排。

**入口铁律（A17.1）**：不向用户询问项目名、执行者、共享路径或任务分配。`goal-file` 必须写入用户
`/agent-swarm` 之后的**原文**，逐字保留，不改写、不翻译、不摘要、不补客户端名/时间/路径。项目身份
只由归一化文本决定：

- `normalize_goal` 先做 NFKC + 小写，去掉前导调用前缀（`/agent-swarm ...`、
  `用 agent-swarm 执行：...`），再把 `\` 统一成 `/`、合并连续 `/`、折叠空白、去掉尾部标点；
- 因此 `D:\edrop` ≡ `D:/edrop`，`/agent-swarm 目标` ≡ `目标`，`用 agent-swarm 执行：目标` ≡ `目标`；
- `goal_key = sha256(normalize_goal(goal_text))[:16]`，`project_id = "P-goal-" + goal_key[:12]`。

客户端名 / 会话 / 主机 / cwd / 时间都不参与身份判定；同一目标重复执行必须得到同一项目。

### 1.1 部署前提：共享网络盘（A16.1）

1. 共享 board 只靠"同一个网络目录"成立：各机挂载路径可以不同（`\\server\share\dir`、
   `//server/share/dir`、`Z:\swarm`），但必须指向同一份数据。任何代码/协议都不得做绝对路径比较，
   也不得假设别的机器看到相同盘符；`PROJECT.json` 只存 id，不存绝对路径。
2. 每台机器加入前先自检共享盘能力（不是假设）：

   ```bash
   python scripts/swarm.py verify-share --home "$AGENT_SWARM_HOME" --concurrency 4 --json
   ```

   exit 0 才算可用；`checks[]` 覆盖 mkdir 原子竞争、`O_EXCL` 创建、`os.replace` 原子覆盖、
   追加写入可见性、往返延迟与 mtime 粒度。按 `recommendations` 调整 `swarm.config.json`
   （`stale_lock_seconds` / `lease_seconds` / `poll_interval_seconds`），配置覆盖优先。
   `init_swarm.py check` 只做单进程快速子集，延迟 >200ms/op 时打印 warning（不失败）。
3. 产物（`artifacts/`）、交付（`delivery/`）、事件（`board/events/`）都在共享盘上，任何机器都能
   重算 hash 并验证，不需要额外上传服务。具体命令与延迟 caveat 见 [cross-machine.md](cross-machine.md)。

### 1.2 错峰入场是常态（A16.2）

- 不假设其他客户端同时在线；后入者看到已有 board 就直接加入，**不得 reset 或重新规划**已有项目。
- 后入者发现已完成工作不得重做；只认领 `ready` 且依赖全部 `completed` 的任务。
- `needs_plan=false` 且暂时没有可认领任务时**不要退出**：用有界 follow 等待，再在后续轮次继续：
  `enter ... --follow 900 --poll-interval 15`（秒）。等待不是错误，exit 0。
- follow 期间每轮重读 board，不释放任何 claim；`agent.heartbeat` 至多每 60s 一次。
- 过期租约只以 `takeover_ready` 形式**报告**，由 Agent 自行决定是否 `claim --takeover`
  （`enter` 绝不自动接管，判断流程见 [recovery.md](recovery.md)）。
- follow 到期返回 `wait_status`（`claimed|timeout|no_tasks|planning|all_claimed|blocked|claim_failed`）、
  `waited_seconds`、`poll_cycles`；下轮可以再次 `enter --follow`。

### 1.3 事故教训（2026-10-30，A17）

- **发生了什么**：DSH / Zcode / WorkBuddy 输入同一目标；Zcode 写 `D:\edrop`、WorkBuddy 写
  `D:/edrop` → 不同 `goal_key` → 两个项目；DSH 加入其中一个时 board 还没有任务，于是也规划了一套
  → 最终出现两份竞争的 25 视频计划。
- **为什么**：① 归一化没处理路径分隔符，同一目标算出两个哈希；② 没有"单一规划者"约束，
  `needs_plan=true` 对每个入场者都成立。
- **协议如何防止复发**：A17.1 归一化（`\`≡`/`、剥调用前缀）；A17.2 `matched_by=goal_similarity`
  直接 join 既有项目、绝不另建；A17.3 planning lease（空项目只有一个 owner 能规划，其他人
  `wait_status=planning` follow；非 owner 建首个任务 → `PLANNING_LEASE_HELD`）；A17.4 archived 只读；
  A17.5 怀疑重复时先跑 `swarm.py duplicates`，不开始第二份计划。
- **操作纪律**：收到 `/agent-swarm <goal + context>` 只做"原文落盘 + `enter`"，不做任何"帮我润色/
  补全路径"的改写；不同客户端路径写法差异由归一化吸收，不靠模型自觉。

## 2. 前置读取（按顺序）

1. `discover_project.py enter --json` 的返回（见步骤 1）：`action`、`project_id`、`goal_key`、
   `matched_by`（`deterministic|goal_similarity`）、`matched_project_id`、`goal_similarity`、
   `needs_plan`、`planning`（`owner/holder/lease_until`）、`peers`、`board`、`candidates`、`claimed`、
   `recent_events`。
2. `PROJECT.json`：`goal.*`、`goal_key`、`status`、`policy`、`phase`、`plan_version`、`version`、`links`。
3. `<project>/GOAL.md`、`<project>/PLAN.md`。
4. `swarm.config.json`（home 级）：`defaults.max_open_tasks`、`defaults.max_task_depth`、
   `defaults.max_tasks_per_agent_session`、`defaults.plan_lease_seconds`(默认 900)、
   `defaults.goal_similarity_threshold`(默认 0.92)、`budget.max_total_tasks`。
5. `board/tasks/*.json`：全部任务状态、`outputs`、`acceptance_criteria`、`parent_task_id`。
6. `board/events/<YYYY-MM-DD>.jsonl` 最近事件（`enter` 已返回最近 10 条）：`task.created`、
   `task.completed`、`task.failed`、`budget.warning`、`budget.exceeded`。
7. `research/`、`decisions/`、`delivery/` 目录清单：已有证据与已验收成果，避免重复规划。
8. 共享 OpenViking（shared，A16.4）：跨客户端经验/索引参考（`viking://resources/agent-swarm/<goal_key>/`）；
   权威事实仍以共享盘 `research/`、`decisions/`、`handoffs/`、`delivery/`、`artifacts/` 为准；用法见
   [openviking-swarm.md](openviking-swarm.md)。
9. 自身登记：`agents/<agent_id>.json` 的 `capabilities`、`max_concurrency`、`current_tasks`。

## 3. 三层分解结构

| 层 | 载体 | 内容要求 |
|---|---|---|
| 目标层 | `PROJECT.json:goal` + `GOAL.md` | `statement` 一句话终态；`outcomes` 可观察变化；`deliverables` 路径/产物名；`acceptance_criteria` 可验证判定；`constraints`；`risks`；`budget.max_tasks` / `budget.max_agent_sessions`。 |
| 能力层 | `PLAN.md` → 能力模块 | 每个能力模块（research / design / implementation / testing / integration / verification / documentation / operations）说明存在理由与所有权；模块必须映射到 ≥1 个任务，不允许出现没有任务的模块。 |
| 任务层 | `board/tasks/<task_id>.json` | 每个任务是一个可独立认领、可独立验证、可独立交接的工作包。 |

**任务粒度判据（四条全满足才可建任务）**：

1. 一个 Agent 在一次会话内可完成（`estimated_cost` 0–20，参考 1 分 ≈ 半小时内可交付一个检查点）。
2. 有独立 `outputs`（≥1 个项目内相对路径），且不与任何其他任务的 `outputs` 完全重合。
3. 有独立 `acceptance_criteria`（≥1 条，可由第三方按证据判定 true/false）。
4. 可交接：把产物路径 + 验收条件交给另一个 Agent，对方无需重新提问即可继续。

不满足则继续拆分；拆完仍不可验证，说明任务定义错误，而不是 Agent 能力不足。

## 4. 步骤

### 步骤 1 — 一条命令进入（`discover_project.py enter`）

每个客户端执行**同一条**命令，差别只在自身身份参数。先把用户消息原文逐字写入文件（只去掉
`/agent-swarm` 前缀，不改写、不翻译、不摘要、不补项目名；Windows 用 `%TEMP%`，Linux/macOS 用
`/tmp`，由客户端写文件工具落盘）。

首次入场（可能相隔几分钟到几小时，错峰是常态）：

```bash
python scripts/discover_project.py enter \
  --goal-file /tmp/agent-swarm-goal.txt \
  --agent "$AGENT_SWARM_AGENT" --client "$AGENT_SWARM_CLIENT" --session "$AGENT_SWARM_SESSION" \
  --capabilities research,design,implementation --max-concurrency 2 \
  --pick random --top-k 5 --jitter-ms 800 --claim \
  --json
```

已有 board 但没有可认领任务时（等待型入场，不退出）：

```bash
python scripts/discover_project.py enter \
  --goal-file /tmp/agent-swarm-goal.txt \
  --agent "$AGENT_SWARM_AGENT" --client "$AGENT_SWARM_CLIENT" --session "$AGENT_SWARM_SESSION" \
  --capabilities research,design,implementation --max-concurrency 2 \
  --pick random --top-k 5 --jitter-ms 800 --claim \
  --follow 900 --poll-interval 15 \
  --json
```

```bash
python scripts/init_swarm.py check --json   # 可选：enter 已解析并初始化 home
```

- 身份只由目标文本决定（A17.1）：同一归一化文本 → 同一 `goal_key` → 同一 `project_id`；
  已存在返回 `action="joined"`，否则原子 `os.mkdir` 创建并返回 `action="created"`。
  首次创建时 `PROJECT.json.name` 由目标首行自动生成、`goal.statement` 是原文（≤ 8000 字符），
  不要手填或改写。
- 相似目标回退（A17.2）：`enter` 返回 `matched_by="goal_similarity"` 表示已 join 到既有项目
  （同时给出 `matched_project_id`、`goal_similarity`），**不得再建新项目**；先读它的 board、
  PLAN/任务，再决定认领或（仅当 `needs_plan=true` 且 `planning.owner=true`）规划。
  只有 `matched_by="deterministic"` 且 `action="created"` 才是本次新建。
- 规划租约（A17.3）：`enter` 返回 `planning: {owner, holder, lease_until}`；`needs_plan=true`
  仅当 `planning.owner=true`。租约文件 `<project>/board/plan.lease.json` 是内部文件
  （不手工编辑、不进 schema/lint）；`defaults.plan_lease_seconds` 默认 900。
- 归档项目（A17.4）：若 `enter` 命中的确定性项目是 `archived`，返回 exit 5 `PROJECT_ARCHIVED`
  （附 archive reason 与最近的非归档候选）。**停止**：不建新项目、不规划、不认领；向用户报告，
  按 link/reason 去 canonical 项目，只读命令仍可用。
- 重复项目排查（A17.5）：怀疑重复（`matched_by=goal_similarity`、看到多个相似项目、同一目标两套
  计划）时先跑 `python scripts/swarm.py duplicates --json`，报告 `groups` 与 `suggested_canonical`；
  **不要**开始第二份计划。
- 并发/错峰进入（A16.2）：后入者直接 `joined` 现有 board，**不得 reset 或重新规划**已完成部分；
  发现已完成工作不得重做，只认领 `ready` 且依赖 `completed` 的任务。
- 随机取任务（A16.3）：`--pick score|random|explore`（真实蜂群用 `random`），`--top-k` 默认 5，
  `--jitter-ms` 默认 0（上限 5000，随机 sleep 后再 claim，避免所有机器同一秒抢同一任务）。
  响应多一个 `pick: {strategy, seed, top_k, chosen_task_id, alternatives}`；`random` 用种子
  `--seed`（默认 `sha256(agent_id + "%Y%m%d%H%M" UTC)`，即 UTC 日期-小时-分钟，跨机可按分钟复现）
  在 top-k 内按权重（`final` clamp ≥0.05）加权抽样，绝不越过 eligibility 过滤。`--claim` 竞争失败
  按 `claim_errors` 换下一候选（最多 3 次）。
- 等待型入场（A16.2/A16.5）：`--follow SECONDS [--poll-interval N]` 有界轮询；每轮重读 board、
  不释放 claim、`agent.heartbeat` ≤60s/次；到期返回 `wait_status`/`waited_seconds`/`poll_cycles`，
  exit 0（等待不是错误）。若候选存在但 3 次 claim 全失败 → `wait_status=claim_failed`
  （`claim_errors` 非空），下一轮重新抽样而不是死磕同一批候选；不带 `--claim` 时 follow 只观察、
  只把候选放进 `candidates` 返回。可稍后再次 `enter --follow`。
- 过期租约只在 `takeover_ready` 中**报告**，是否接管由 Agent 按 [recovery.md](recovery.md) 决定；
  `enter` 绝不自动 takeover。
- `--claim` 需要 `--agent` 且 `--capabilities` 非空（否则 exit 2）；默认 coordinator `--max-concurrency 2`、worker `1`。
- OV 是共享经验层（A16.4）：有工具时可在进入后索引目标/报告、检索跨客户端经验；没有就静默跳过，
  **不得伪造写入**；OV 的 presence 只是 advisory，不是执行权依据（见 [openviking-swarm.md](openviking-swarm.md)）。

`--json` 的 `data` 字段（A15.2 + A17）：`action`、`home`、`project_id`、`goal_key`、`agent_id`、
`client`、`needs_plan`、`planning`、`matched_by`、`matched_project_id`、`goal_similarity`、`goal`、
`peers`、`board`、`candidates`、`claimed`、`claim_errors`、`recent_events`；
使用 `--follow/--pick/--jitter-ms` 时另有 `wait_status`、`waited_seconds`、`poll_cycles`、
`takeover_ready`、`pick`。刚创建的项目 `goal.outcomes/deliverables/acceptance_criteria/constraints/
risks` 默认为空数组，由首入者在步骤 8 补全为真实目标对象。

`lint` 是项目级门（A9）：额外检查 `retry.count <= retry.max`、`claimed|in_progress` 的 live claim
与 fencing 一致、`review` 有 `submitted` 交付、`completed` 有 `verified` 交付、`PROJECT.json` 的
`status`/`phase` 枚举合法、`plan_version >= 1`。有 errors 时先修状态，再继续分解。

### 步骤 2 — 首入者 / 后入者 / 等待者分支（含规划租约 A17.3）

| `needs_plan` / `planning` / 候选 | 角色 | 动作 |
|---|---|---|
| `true` 且 `planning.owner=true` | 规划 owner | 继续步骤 3–8：分解 **5–9 个**可独立认领/验证的任务，再用 `update --goal-file` 记录真实目标对象，最后进入步骤 9 认领。 |
| `false` 且有候选 | 后入者（later entrant） | 跳过规划，直接进入步骤 9：按 `--pick`/评分选择并认领；目标已由首入者补全。 |
| `planning.owner=false` 或 `wait_status=planning` | 规划等待者 | **不要规划**：owner 正持有 `<project>/board/plan.lease.json`；用 `enter ... --follow 900 --poll-interval 15` 等 owner 的任务出现，再按候选认领。 |
| `false` 且无候选（无租约/已过期） | 等待者 | 不退出、不空转：用有界 `--follow` 等待；若租约已过期且仍无任务，重新 `enter` 会重新竞争租约（可能成为 owner）。 |
| 有 `takeover_ready` | 候选接管者 | 读 [recovery.md](recovery.md) 判断原执行者状态与产物，再决定是否 `claim --takeover`；不自动接管。 |

**规划租约规则（A17.3）**：

- 空项目（任务数 0）只有一个 owner：`enter` 原子获取/续租 `board/plan.lease.json`
  （`agent_id/client/session_id/token/created_at/lease_until`，`lease_until = now +
  defaults.plan_lease_seconds`，默认 900）；owner 的租约有效期内其他入者只能 `follow`。
- **非 owner 绝不创建第一个任务**：任务数为 0 且有效租约属于别人时，
  `validate_task.py create` 返回 exit 3 `PLANNING_LEASE_HELD`（details 含 owner/lease_until）。
  看到它立即停止规划，改为 follow；不要用别的项目/文件绕过。
- owner 的任务出现后，`enter` 会删除 owner 自己的租约（规划完成）；别人的租约留到过期。
  过期租约由下一次 `enter` 重新竞争；不手工删/改租约文件。
- 租约过期前不要"接管规划"；过期后重跑 `enter` 即可（见 [recovery.md](recovery.md)）。

**follow 的 `wait_status` 处理**（A16.2/A16.5/A17.3）：

| `wait_status` | 含义 | 动作 |
|---|---|---|
| `claimed` | follow 期间认领成功 | 进入 `claim_task.py start` → 执行（步骤 9） |
| `timeout` | 窗口内没有可认领任务 | 结束本轮；稍后再 `enter --follow`，或去补研究/验证类任务 |
| `no_tasks` | board 上还没有任务（首入者尚未规划） | 自己承担首入者规划（步骤 3–8）或下一轮再 follow |
| `planning` | 有效规划租约在别人手里（`planning.owner=false`） | **不要规划**；继续 follow 等 owner 的任务出现，或去别的项目/任务 |
| `all_claimed` | 任务都被有效认领 | 等别人 release/takeover；不要抢活，下一轮再看 |
| `blocked` | 只剩被阻塞/依赖未满足的任务 | 读 `board/tasks/` 找阻塞点；可去补依赖任务或下一轮再看 |
| `claim_failed` | 有候选，但所有 `--claim` 尝试在冲突中失败（`claim_errors` 非空） | 读 `candidates`/`claim_errors`；下一轮重新 `enter --follow`（重新抽样），不要对同一批候选死磕 |

- 错峰入场时两个客户端可能都看到 `needs_plan=true`；**只有拿到 planning lease 的 owner 可以规划**。
  任务创建必须 `--dedup-mode strict`，重复任务被 `DUPLICATE_TASK` 拦下（见
  [deduplication.md](deduplication.md)）。创建前重新读一次 `board/tasks/`。
- 后入者不得重建整套任务树；只有发现真实缺口才建任务，且同样走步骤 4–7。
- 规划顺序固定：owner 先创建任务（消费掉 `needs_plan`），再 `update --goal-file` 记录目标对象，
  最后认领。这样第二个客户端不会把你尚未定稿的空目标当成最终目标。
- 后入者若发现 `goal.acceptance_criteria` 仍为空但任务已存在：以任务自身的 `acceptance_criteria`
  为执行依据先开工，并在 `task.progress` 记录"目标对象待首入者定稿"，不要停等。
- `--wait-plan N` 仅用于"预计首入者马上会规划"的短等待；长时间空闲用 `--follow`，两者都有界。
- 开始规划前若怀疑重复（`matched_by=goal_similarity`、看到多个相似项目、同一目标已有人规划），
  先跑 `python scripts/swarm.py duplicates --json`，报告 `groups` 与 `suggested_canonical`；
  它只读、只给建议，**不要**据此自行合并或开启第二份计划——由决策/用户确认。
- **fan-out 判定（A18）**：进入步骤 9 认领前，若可认领任务 ≥2 且
  `data.client_capacity.slots_free > 0`，coordinator 按 [worker-fanout.md](worker-fanout.md)
  spawn worker（`enter --role worker --parent-agent <coord>`）；worker 永不做步骤 3–8 的规划。
  单客户端无 sub-agent 能力时降级单 Agent 并在运行总结记录（不伪造 worker）。

### 步骤 3 — 写能力层（追加到 `PLAN.md`）

在 `PLAN.md` 的 "Level 2 — Capability modules" 下为每个能力模块写三件事：为什么需要、拥有哪些
`outputs`、对应哪些 `task_id`（任务建好后再回填）。**不要**删除其他 Agent 已写的模块；新增或修改
模块必须追加一条计划修订（见第 8 步）。

### 步骤 4 — 对每个候选工作包做去重

先按 [deduplication.md](deduplication.md) 的三步法判断候选任务是 `duplicate_of` /
`partial_overlap` / `related` / `independent_verification`。存在 `duplicate_of` 时停止创建，
改为认领或补充原任务。此步骤在调用 `validate_task.py create` 前必须完成，不能依赖脚本兜底
（`--dedup-mode warn` 只填 `dedup` 对象，不会阻止重复工作）。

### 步骤 5 — 落盘任务草稿

从 `../templates/task/TASK_TEMPLATE.json` 复制一份到项目外的工作临时目录（例如 `/tmp/T-101.json`），
填写字段后先 `check`。必填字段（`../schemas/task.schema.json`）：

| 字段 | 规则 |
|---|---|
| `task_id` | 草稿写 `T-___`；正式 ID 由 `create` 分配（`max(existing)+1`）。 |
| `project_id` | 与 `PROJECT.json` 完全一致。 |
| `title` / `objective` | 祈使句标题；`objective` 一段话说清"什么结果算完成"。 |
| `type` | `research|design|implementation|testing|integration|verification|documentation|operations`。 |
| `status` | 草稿 `proposed`；`create --ready` 才变 `ready`。 |
| `inputs` / `outputs` | 项目内相对路径（`/` 分隔，禁止 `..` 与绝对路径）。 |
| `dependencies` | `T-\d{3,}`，不得自引用，图必须无环。 |
| `acceptance_criteria` | ≥1 条，必须可被证据判定；验收时逐条映射到 `delivery.acceptance`。 |
| `required_capabilities` | ⊆ 能力枚举；决定评分 `capability` 分量。 |
| `estimated_cost` / `priority` / `benefit` | `0–20` / `0–100` / `0–100`。 |
| `risk_level` | `low|medium|high`；`high` 会触发审批门。 |
| `parent_task_id`、`deadline`、`tags`、`notes` | 可选；`deadline` 为 UTC RFC3339。 |

### 步骤 6 — 校验并创建

```bash
python scripts/validate_task.py check --file /tmp/T-101.json --json
python scripts/validate_task.py create --file /tmp/T-101.json --dedup-mode strict --json
python scripts/validate_task.py create --file /tmp/T-102.json --dedup-mode strict --ready --json
```

- `check` exit 2 表示 schema/语义错误，修草稿后重试，不得跳过。
- `create` 默认 `proposed`；`--ready` 仅在依赖全部 `completed` 时置 `ready`。
- **首个任务受规划租约保护（A17.3）**：项目任务数为 0 且 `plan.lease.json` 的有效租约属于别的
  Agent 时，`create` 返回 exit 3 `PLANNING_LEASE_HELD`。此时立即停止，改为 `enter --follow`；
  不要删租约、不要换项目、不要"先建一个占位任务"。
- 预算门（exit 5 `BUDGET_EXCEEDED`）：open 任务数 ≥ `max_open_tasks`(60)、总任务数 ≥
  `budget.max_total_tasks`(500)、父链深度 > `max_task_depth`(4)。agent+session 24h 超
  `max_tasks_per_agent_session`(12) 只记 `budget.warning`，不阻塞，但必须停止继续膨胀计划。
- `create --force` 只跳过预算门（open/total/depth），**不跳过** schema、去重、依赖校验；
  使用后 `task.created` 的 `details.forced = true` 并额外记 `budget.warning`。仅对关键路径任务使用，
  且在任务 `notes`/决策里写明为什么突破预算。
- 依赖环返回 `DEP_CYCLE`、依赖缺失 `DEP_UNSATISFIED`、依赖已取消/取代 `DEP_FAILED`（exit 2）。

### 步骤 7 — 排依赖与并发

- 依赖只表达"数据/决策必须先产生"，不表达"先后顺序偏好"。能在同一阶段并行的任务不要串成链。
- 单个任务 `outputs` 是它的写入范围；两个任务不得声明同一 `output` 路径（否则用
  [task-market.md](task-market.md) 第 8 步拆成子任务或声明独立验证）。
- `parent_task_id` 只用于表达"这属于某个大工作包"，不产生执行顺序；父任务本身也必须是可验收工作包，
  不能是纯汇总节点。

### 步骤 8 — 目标对象定稿、计划版本化与变更记录

规划 owner（`planning.owner=true`）必须先完成本步再认领。三处痕迹缺一不可：

1. **目标对象定稿**（A15.3）——把步骤 3–7 得到的真实目标写成临时 JSON，用 `update --goal-file`
   覆盖 `PROJECT.json:goal`（保留 `goal_key/owner/policy`，`version` 递增，emit `project.updated`，
   `details.changed=["goal"]`）：
   ```json
   {
     "statement": "一段话终态（≤ 8000 字符）",
     "outcomes": ["可观察变化"],
     "deliverables": ["真实路径或产物名"],
     "acceptance_criteria": ["可被证据判定的验收条件"],
     "constraints": ["约束"],
     "risks": ["风险"],
     "budget": {"max_tasks": 40, "max_agent_sessions": 10}
   }
   ```
   ```bash
   python scripts/discover_project.py update --project "$PROJECT_ID" \
     --goal-file /tmp/agent-swarm-goal-object.json \
     --expect-version <当前 PROJECT.json.version> \
     --reason "goal object from first planner" --json
   ```
   约束（`../schemas/project.schema.json`）：数组元素均为非空字符串；`outcomes`、`deliverables`、
   `acceptance_criteria`、`constraints` 至少各 1 条，`risks` 可为空数组。
   `update` 至少给 `--status`/`--phase`/`--plan-version`/`--goal-file` 之一；`--expect-version`
   不匹配 → `VERSION_CONFLICT`（exit 3），重读后合并重试。
2. **`PLAN.md` 追加修订**（模板已给出格式）：
   ```markdown
   ### v2 — 2026-10-30T03:10:00Z
   - Changed: 新增 T-104/T-105，T-103 依赖改为 T-102
   - Reason: 调研结论要求先确认客户端唤醒能力
   - Affected tasks: T-102, T-103, T-104, T-105
   ```
3. **`PROJECT.json:plan_version` 递增**——用项目更新命令在项目锁内 CAS 写入（`version`/`updated_at`
   同步递增），禁止手工编辑 `PROJECT.json`：
   ```bash
   python scripts/discover_project.py update --project P-goal-1a2b3c4d5e6f \
     --plan-version 2 --expect-version 2 --reason "plan v2: add T-104,T-105" --json
   ```
   phase 变化会额外 emit `project.phase_changed`，status 变为 `completed` 会 emit
   `project.completed`，其余变更 emit `project.updated`。
4. **`task.updated` / `project.updated` 事件**（项目事件由 `discover_project.py update` 自动 emit，
   任务变更由 `validate_task.py update` emit）：
   ```bash
   python scripts/validate_task.py update --task T-103 --file /tmp/patch-T-103.json \
     --expect-version 3 --json
   ```

`update` 只允许改可变字段：`title, objective, inputs, outputs, dependencies, acceptance_criteria,
required_capabilities, priority, estimated_cost, risk_level, type, parent_task_id, deadline, benefit,
tags, notes, retry`。`status/claim/result/plan_version` 不在此列，走各自命令（`retry` 受
`0 <= count <= max`、`max >= 1` 约束）。`--expect-version` 不匹配返回
`VERSION_CONFLICT`（exit 3）：重读任务、重新评估、重新提交，**不能**用旧值覆盖。

**不要覆盖别人正在执行的工作**：已 `claimed|in_progress` 的任务，除非其 Agent 同意或任务失败，
否则只允许追加依赖/缩小范围，不得重写 `objective` 与 `outputs`。范围变更必须同时发 `task.updated`
并在 `notes` 写明原因。

### 步骤 9 — 认领与下一轮

规划完成后（`needs_plan` 已被任务消费、目标对象已定稿）。优先重跑步骤 1 的同一条 `enter`
（此时 `needs_plan=false`，`--pick random --top-k 5 --jitter-ms 800 --claim` 会按策略尝试候选，
竞争失败自动换下一候选，最多 3 次）；也可以手动：

```bash
python scripts/score_tasks.py recommend --limit 5 --pick random --seed 42 --json
python scripts/claim_task.py available --limit 5 --json
python scripts/claim_task.py claim --task T-101 --lease 1800 --json
```

- 认领成功 → `claim_task.py start` → 执行（见 [task-market.md](task-market.md)、
  [implementation.md](implementation.md)）。
- 没有可认领任务 → 不要退出：用步骤 1 的 `enter ... --follow 900 --poll-interval 15` 等下一轮；
  空闲 Agent 也应周期性 follow，而不是停在原地。
- 只做规划、不执行：不要认领；已认领的用 `claim_task.py release --reason "planning only"` 释放，
  避免空占租约。
- 首入者不得因为"自己规划了"就占用所有任务；把可执行工作留在市场里。
- 慢共享盘上预留延迟：`--lease` 至少用 `verify-share` 推荐的 `lease_seconds_min`，
  `--poll-interval` 不小于推荐的 `poll_interval_seconds`（见 [cross-machine.md](cross-machine.md)）。

### 步骤 10 — legacy：显式 `create`/`link`（非 goal 文本场景）

`enter` 是唯一主入口；`create`/`link` 仅用于历史项目或确实不需要 goal 身份的显式场景
（迁移、外部项目接入）。它们不参与 A15.1 的确定性身份，重复调用可能建出独立项目：

```bash
python scripts/discover_project.py create --name "Agent Swarm 协议实现" \
  --goal-file /tmp/legacy-goal.txt --deliverables "protocols/,schemas/" \
  --acceptance "lint 通过,验证有真实产物" --phase design --json
python scripts/discover_project.py link --to P-goal-1a2b3c4d5e6f \
  --relation related --reason "legacy project, shared protocol layer" --json
```

- `create`/`link`/`update` 都在 home 锁 + 项目锁内完成；`link` 的 `relation` 只能是
  `related|supersedes|superseded_by`，两端项目都会被校验。
- 若目标文本已经能由 `enter` 确定项目，优先 `enter`；已有 legacy 项目与新 goal 项目并存时，
  用 `link` 记录关系并由决策记录裁决，**不合并**状态目录。
- 阶段推进用 `discover_project.py update --phase <discovery|design|implementation|integration>
  --expect-version N --reason TEXT`，不要手改 `PROJECT.json`。

## 5. 产物

| 产物 | 路径 | 必须包含 |
|---|---|---|
| 入口 | `projects/<project_id>/PROJECT.json` | `project_id`（`P-goal-<12hex>`）、可选 `goal_key`、`created_by`、`version`；由 `enter` 原子创建 |
| 目标 | `PROJECT.json:goal`、`GOAL.md` | `statement/outcomes/deliverables/acceptance_criteria/constraints/risks/budget`；首入者用 `update --goal-file` 定稿 |
| 计划 | `PLAN.md` | Level 1 目标、Level 2 能力模块、Level 3 工作包表、Plan revisions 追加记录 |
| 任务 | `board/tasks/<task_id>.json` | `../schemas/task.schema.json` 全部必填字段 + 可选 `dedup` |
| 规划租约 | `board/plan.lease.json` | 内部文件（不进 schema/lint、不手工编辑）：`agent_id/client/session_id/token/created_at/lease_until/version`；空项目任务数为 0 时由 `enter` 分配 |
| 决策 | `decisions/<decision_id>.json` | 拆分有争议、合并重复任务、改变目标时必写（模板 `<project>/templates/DECISION_TEMPLATE.json`，A11） |

任务 JSON 由 `validate_task.py create` 写，**不要手工写 `board/tasks/`**。

## 6. 事件

| 事件 | 触发点 | `summary` 要点 |
|---|---|---|
| `project.created` | `discover_project.py enter` 首次创建 | project_id、goal_key、goal 摘要、创建者 |
| `agent.joined` / `agent.heartbeat` | `enter` 首次/重复进入 | agent_id、client、capabilities（心跳 60s 去重） |
| `project.linked` | `discover_project.py link`（legacy/关联项目） | `from → to`、relation、reason |
| `project.updated` | `discover_project.py update`（goal/status/plan_version） | 改了什么字段、plan_version、受影响任务 |
| `project.phase_changed` | `discover_project.py update --phase` | `old_phase → new_phase`、判定依据 |
| `project.completed` | `discover_project.py update --status completed` | 通过的项目级验收条件与证据索引 |
| `task.created` | `validate_task.py create` | task_id、type、deps、estimate、dedup 结论 |
| `task.updated` | `validate_task.py update`（含 `retry` 修正） | 字段变更列表、原因 |
| `task.approved` / `task.rejected` | 高风险审批 | task_id、审批人、依据 |
| `decision.recorded` | `publish_event.py decision` | decision_id、结论、受影响任务 |
| `budget.warning` / `budget.exceeded` | 预算/24h 限额 | 当前计数、阈值、建议动作 |
| `error.reported` | 无法继续分解 | 错误码、阻塞点、需要的输入 |

`summary` ≤ 400 字符；`details` 只放标量/小数组。`enter` 在"什么都没变"时**不发事件**
（A15.2 第 7 条）；不要用事件代替状态字段。

## 7. 失败与阻塞处理

| 错误码 | exit | 动作 |
|---|---|---|
| `enter` 目录竞争 5s 未恢复 | 3 | 重试一次 `enter`（同一条命令）；仍失败发 `error.reported` 并附 `goal_key`/`project_id`。 |
| `enter --claim` 缺 `--agent`/空 `--capabilities` | 2 | 补齐身份与能力参数后重跑；不能靠"先 claim 再说"。 |
| `swarm.py verify-share` 返回 2 | 2 | 共享盘不可用/不是原子共享：换挂载、修权限或改 `AGENT_SWARM_HOME`；**不要**在未通过自检的盘上开始认领。 |
| `--follow` 到期仍未认领 | 0 | 不是错误：`wait_status` 为 `timeout|no_tasks|planning|all_claimed|blocked|claim_failed`，按步骤 2 表处理，下一轮再 follow。 |
| `PROJECT_ARCHIVED`（`enter` 命中 archived） | 5 | **停止**：不建新项目、不规划、不认领；向用户报告 archive reason，按 `links`/reason 去 canonical 项目（只读可用）。其他写命令对 archived 返回 exit 4 同名错误码，同样停止。 |
| `PLANNING_LEASE_HELD` | 3 | 你不是规划 owner：立即停止创建首任务，改为 `enter --follow` 等 owner 的任务；不要手工删租约/换项目绕过。 |
| 怀疑重复项目 | 0 | 先跑 `python scripts/swarm.py duplicates --json` 并报告 `groups`/`suggested_canonical`；不自行合并、不开始第二份计划。 |
| schema/语义校验失败 | 2 | 修草稿；`acceptance_criteria` 为空或不可判定 = 任务定义错误。 |
| `DEP_CYCLE` | 2 | 打破环：把公共前置抽成新任务，或删除弱依赖；用 `update` 改 `dependencies`。 |
| `DEP_UNSATISFIED` / `DEP_FAILED` | 2 | 依赖缺失 → 补建或移除依赖；依赖被取消/取代 → 重排或改依赖对象。 |
| `DUPLICATE_TASK` | 3 | 停止创建，改为认领原任务、缩小范围或在原任务 `notes` 追加输入。 |
| `VERSION_CONFLICT` | 3 | 重读 → 重算补丁/合并 goal → `update` 重试；禁止直接覆盖。 |
| `BUDGET_EXCEEDED` | 5 | 停止新增低价值任务；合并/砍掉任务，或写 `budget.exceeded` 事件并请求用户裁决。只有关键路径任务才用 `create --force`（仅跳过预算门，会记 `budget.warning`），并在 `notes`/决策说明。 |
| `HOME_UNAVAILABLE` | 4 | 不假装已加入蜂群；`init_swarm.py init` 或修正 `AGENT_SWARM_HOME`（不要把 home 指到 skill 目录内，A14）。 |
| `LOCK_TIMEOUT` | 3 | 指数退避后重试一次；连续失败发 `error.reported` 并停止写操作。慢共享盘按 [cross-machine.md](cross-machine.md) 用 `verify-share` 建议值抬高 `stale_lock_seconds`/`lease_seconds`。 |

计划本身错误（目标无法达成）时，不要不停加任务：写 `decisions/` 决策提案 + `error.reported`，
把问题交回用户，而不是让任务树无限生长。

## 8. 反模式

1. **问用户"项目叫什么/放哪/谁来执行"**：入口只有一条 `enter`，用户只输入目标文本；任何追问都违背 A15。
2. **假设其他客户端同时在线**：错峰是常态；等某个离线客户端/抢同一时刻入场都会制造空转与竞争。
3. **改写用户目标文本**：翻译/摘要/补项目名会改变 `goal_key`，各客户端进到不同项目。
4. **把 OV 当任务板/执行权**：OV 是共享经验层但 last-write-wins；presence 只是 advisory，任务/认领只认共享盘（A16.4）。
5. **只建任务不定稿目标**：不做 `update --goal-file`，项目永远没有真实验收条件，无法判定完成。
6. **按模板机械拆解**：每个任务都长一样、`outputs` 全是目录，导致无法验收与交接。
7. **一个任务当汇总节点**：`parent_task_id` 指向的任务本身没有任何 `outputs`，却挂着子任务。
8. **把所有工作串成一条依赖链**：本可并行的任务被串行化，吞吐量化下降。
9. **重复规划覆盖他人计划**：重写 `PLAN.md`、修改别人 `claimed` 任务的 `objective`，不留事件。
10. **手工写任务 JSON / 手改 `PROJECT.json`**：绕过锁和 CAS，制造 `VERSION_CONFLICT` 与脏状态。
11. **把 TODO 列表当任务**：任务没有输入、输出、验收条件，认领后无法证明完成。
12. **双客户端各建一个项目**：不用 `enter` 而各自 `create`/`search`，产生两份互不感知的计划。
13. **无活就退出/无限空转**：应使用有界 `--follow`，到期后下一轮再来；`--wait-plan` 不是长等待手段。
14. **写死绝对路径**：别假设别的机器看到同一盘符；共享结构只认 `projects/<id>` 相对路径（A16.1）。
15. **任务粒度过大**："实现整个后端" 这类任务无法在一次会话内交付，也无法独立验证。

## 9. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；用同一条 `enter` 进入已有 board，未向用户询问项目名/路径/执行者。
- [ ] `goal-file` 是用户 `/agent-swarm` 之后的**逐字原文**（不改写/翻译/摘要/补路径）；路径分隔符差异由 A17.1 归一化吸收。
- [ ] 若 `matched_by=goal_similarity`：已 join 既有项目（`matched_project_id`），没有另建项目；只读 board 后再决定。
- [ ] 规划前确认 `planning.owner=true`；`planning.owner=false`/`wait_status=planning` 时未规划，只 follow；未在非 owner 时创建首任务。
- [ ] 遇到 `PROJECT_ARCHIVED` 立即停止（不建新项目），按 link/reason 去 canonical 项目；需要时已跑 `swarm.py duplicates` 并报告。
- [ ] 共享盘部署已在本机跑过 `swarm.py verify-share --json`（exit 0），并按 `recommendations` 调整 lease/poll；没有假设别的机器看到相同绝对路径。
- [ ] `enter` 返回的 `goal_key`/`project_id` 与预期一致；`action` 为 `created` 或 `joined`，未 reset 已有 board。
- [ ] 规划 owner 按 `needs_plan` 分解 5–9 个任务，并已 `update --goal-file` 定稿真实目标对象（验收条件可判定）。
- [ ] fan-out 判定已做（A18）：claimable≥2 且 `slots_free>0` 时按 worker-fanout.md 分配 worker；worker 未参与规划。
- [ ] 后入者先读 `candidates` 与任务验收条件，再认领；没有重建整套任务树。
- [ ] 无候选时使用 `--follow 900 --poll-interval 15` 有界等待，并正确处理 `wait_status`/`takeover_ready`。
- [ ] 三层结构齐全：目标有验收条件，能力模块都已映射到任务，任务粒度满足四条判据。
- [ ] 每个任务都有 ≥1 个真实 `outputs` 路径、≥1 条可判定 `acceptance_criteria`、无环依赖；规划变更留痕。
- [ ] 已检查 `budget.warning` 与 `max_task_depth`，计划规模在预算内；OV 仅本机使用或记录降级。
