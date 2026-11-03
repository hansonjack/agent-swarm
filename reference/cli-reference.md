# CLI Reference — agent-swarm

所有命令从 skill 根目录执行：`python scripts/<script>.py ...`。字段与状态的机器契约以
`../schemas/` 为准（schema 是唯一权威；旧的 `_build/CONTRACT.md` 不随 skill 发布，不要引用）。
若本文档与 schema 冲突，以 schema 为准并报修文档。

## 0. 通用约定

| 项 | 说明 |
|---|---|
| `--home PATH` | swarm home 覆盖（默认见解析顺序） |
| `--project P-xxx` | 项目 ID（多数命令必需） |
| `--agent A-xxx` | 执行者 ID（环境变量 `AGENT_SWARM_AGENT`）；变更类命令必需 |
| `--client NAME` | 客户端：`dsh/zcode/workbuddy/qwen/claude-code/codex/doubao/other`（env `AGENT_SWARM_CLIENT`） |
| `--session ID` | 会话标识（env `AGENT_SWARM_SESSION`） |
| `--json` | 机器输出（stdout 只有单个 JSON 对象） |
| `--quiet` | 静默人类输出 |

成功信封：

```json
{"ok": true, "command": "claim_task.claim", "project_id": "P-x-y-3f9a2c", "data": {}}
```

失败信封：

```json
{"ok": false, "command": "claim_task.claim", "error": {"code": "CLAIM_TAKEN", "message": "...", "details": {}}}
```

退出码：`0` 成功 · `2` 用法/校验/验收失败 · `3` 冲突 · `4` 未找到/环境不可用 ·
`5` 权限/预算/审批 · `6` 内部错误。`--json` 是稳定接口。

v1.2 项目级错误（任何写命令都可能返回）：

| 错误码 | 退出码 | 含义 / 动作 |
|---|---|---|
| `PROJECT_NOT_COMPLETE` | 2 | 置 completed 时有未完成任务/活认领/待验交付：按 `details.blockers` 收尾；仅用户明确要求时 `--force` |
| `PROJECT_COMPLETED` | 4 | 项目已完成只读：claim/start/renew/takeover、task create/update/transition、delivery submit/verify/reject 被拒；结束并报告，重开需 `update --status active` |
| `SESSION_NOT_SAFE` | 5 | `session-guard --assert` 判定不能结束会话：按 `next_actions` 继续 |

`release`、`handoff`、只读命令（`status`/`show`/`list`/`board read` 等）不受 completed 限制。

v1.4 审批门错误（`approval.py`，exit 码见括号）：

| 错误码 | 退出码 | 含义 / 动作 |
|---|---|---|
| `APPROVAL_PENDING` | 3 | 项目已有待用户答复的审批（或该任务在等答复）：**不要重复问用户**，等 holder 答复/过期 |
| `APPROVAL_ALREADY_ANSWERED` | 3 | 用户已答复过：读 `decision` 继续，不要重复追问 |
| `APPROVAL_NOT_OWNER` | 3 | 你不是提问者：让 requester 落盘；或 `--relay` 如实声明用户在别的客户端答复 |
| `APPROVAL_EXPIRED` | 3 | 审批提问已过 TTL：不要硬答，重新 `ask` 后再请用户确认 |
| `APPROVAL_NOT_FOUND` | 4 | 该任务没有审批记录：先 `approval.py ask` 再问用户 |
| `APPROVAL_NOT_PENDING` | 2 | 任务不在 `needs_approval`：不要为它提问 |
| `CLAIM_REQUIRED` | 3 | 审批任务还没有 owner：先 claim 审批任务，再由 claim 者 ask |
| `CLAIM_TAKEN`（审批） | 3 | 审批任务已被别人 claim：等待，不要重复问用户 |
| `NON_ATOMIC_TASK` | 2 | 任务不够原子（验收>6/产物>4/成本>8/链式描述）：先 `validate_task.py split` 或 `--allow-non-atomic --reason` |
| `TASK_NOT_ATOMIC` | 2 | 开工时发现任务非原子：先 split 再 start |

v1.8 评审修复（状态机/交付/审批不变量）：

| 错误码 | 退出码 | 含义 / 动作 |
|---|---|---|
| `DELIVERY_STATE_CONFLICT` | 3 | verify/reject 时交付已不是 `submitted`（已被验证/拒绝）：读当前状态，不要重复验证或翻转 |
| `RISK_DOWNGRADE_FORBIDDEN` | 5 | 非终态任务禁止降低 `risk_level` 绕过高危审批：保持原风险或走审批 |
| `PERMISSION_DENIED` | 5 | 非 claim 持有者修改任务，或用 Agent id 冒充用户答复/审批：改用真实用户或 claim 者 |
| `APPROVAL_RELAY_UNANCHORED` | 3 | `approval.py answer --relay` 没有 live claim 锚定：记录为未锚定转发并提示，不据此声称用户已确认 |
| `FILE_BUSY` | 3 | 文件共享冲突重试预算（默认 10s，`AGENT_SWARM_FILE_RETRY_SECONDS`）耗尽：等待后重试，不要把该错误当数据冲突 |

---

## 1. `init_swarm.py`

| 子命令 | 作用 |
|---|---|
| `init` | 创建 home 目录结构、`.lock/`、`projects/`，必要时写 `swarm.config.json`（幂等） |
| `check` | 校验 home 布局、可写性、schema 可加载；不健康退出 4 |

```bash
python scripts/init_swarm.py init --home /shared/agent-swarm --json
python scripts/init_swarm.py check --json
```

## 2. `discover_project.py`

| 子命令 | 关键参数 | 作用 |
|---|---|---|
| `enter` | `--goal-file`/`--goal-text`/`--goal-stdin`，`--agent` `--client` `--session`，`--capabilities`，`--max-concurrency`（省略时保留已有值），`--role coordinator\|worker`，`--parent-agent A-...`，`--task T-###`，`--claim`，`--lease`，`--follow SECONDS`，`--poll-interval N`，`--pick score\|random\|explore`，`--top-k N`，`--jitter-ms N`，`--seed N`，`--wait-plan` | **一键入场（主入口）**：目标文本 → 确定性 `goal_key`/`project_id`，创建或加入同一项目、登记 Agent；`matched_by` 可为 `deterministic`、`goal_code`（v1.10：共享 6-10 位产品号 + ≥50% 字符对包含）、`goal_similarity`；`needs_plan`/`candidates`/`peers`/`board`/`client_capacity`；v1.1 起返回 `deadline`（§6 三档）与 `wait_status=timeout` 时的 `nudge`；v1.2 起返回 `project_status`、`completion{ready,blockers}`、`stalled`、`orphaned_claims`；v1.3 起返回 `first_entrant`、`is_first_entrant`（先入后出）；v1.4 起返回 `approvals{active,pending}`；项目 `completed` 时短路返回 `action=completed`、`wait_status=project_completed`、`nudge.kind=completed`（不 claim/不规划）；`--role worker` 登记子 Agent 且永不规划；`--task` 指定认领；`--follow` 等活；`--pick random` 加权随机领取 |
| `search` | `--goal-text` 或 `--goal-file`，`--limit` | 高级：按目标匹配已有项目，返回候选+分数 |
| `create` | `--name`，`--goal-file`/`--goal-statement`，`--slug`，`--deliverables`，`--acceptance`，`--force-new`，`--phase` | 高级：显式创建项目（并发同名/同目标 → `reused`） |
| `update` | `--status` `--phase` `--plan-version` `--goal-file` `--deadline ISO` `--expect-version` `--reason` `--force` | CAS 更新项目状态/阶段/计划版本/截止期/完整 goal 对象；发 `project.updated`（阶段变化另发 `project.phase_changed`，完成发 `project.completed`）；`--deadline` 非 UTC ISO8601 → `DEADLINE_INVALID`（退出 2）；**`--status completed` 先过完成门**（未完成任务/活认领/待验交付 → `PROJECT_NOT_COMPLETE` 退出 2），`--force --reason` 显式覆盖（事件记 forced）；`--status active` 可重开已完成的只读项目 |
| `join` | `--agent` `--client` `--capabilities` `--name` `--role` `--parent-agent` | 显式登记/更新参与者（含 worker 角色），发 `agent.joined` |
| `link` | `--to P-yyy --relation related\|supersedes\|superseded_by --reason` | 关联项目提案，不合并 |
| `show` | | PROJECT.json + 统计 |
| `list` | | home 下所有项目 |

```bash
# 主入口：同一条目标文本在每台机器执行 → 同一个 project_id（先后入场都适用）
python scripts/discover_project.py enter --goal-file goal.txt \
  --agent A-dsh-host01 --client dsh --capabilities research,implementation,testing \
  --follow 600 --poll-interval 5 --pick random --top-k 5 --jitter-ms 800 \
  --claim --json
# 返回 needs_plan=true  → 分解任务 + update --goal-file → 认领
# 返回 needs_plan=false → claimed 则 start；否则 candidates 选一个 claim
# 返回 wait_status=timeout → 等不到活，本轮做复核/写经验，稍后重试 follow

# 扇出：coordinator 先看容量/可领任务，再派生 worker（每个 worker 用自己的 agent id）
python scripts/swarm.py agents --project P-goal-d0142621bf1d --json
python scripts/discover_project.py enter --goal-file goal.txt \
  --agent A-dsh-host01-w1 --role worker --parent-agent A-dsh-host01 \
  --client dsh --capabilities implementation,testing \
  --task T-002 --claim --json

# 首批入场者补齐验收标准（替换 PROJECT.json.goal）
python scripts/discover_project.py update --project P-goal-0123456789ab \
  --goal-file goal-detailed.json --expect-version 1 --agent A-dsh-host01 \
  --reason "首版分解与验收标准" --json

# 项目完成（v1.2 完成门；有未完成任务/活认领/待验交付会失败，列出 blockers）
python scripts/discover_project.py update --project P-goal-0123456789ab \
  --status completed --agent A-dsh-host01 --reason "验收条件全部满足" --json
# 用户明确要求提前收尾时才允许：
python scripts/discover_project.py update --project P-goal-0123456789ab \
  --status completed --agent A-dsh-host01 --reason "用户要求收尾" --force --json

# 高级：显式项目操作
python scripts/discover_project.py search --goal-text "统一多客户端任务认领" --json
python scripts/discover_project.py create --name "Swarm 协议" --goal-file goal.json \
  --agent A-dsh-host01 --client dsh --json
python scripts/discover_project.py join --project P-swarm-3f9a2c \
  --agent A-claude-host01 --client claude-code --capabilities research,testing --json
```

## 3. `validate_task.py`

| 子命令 | 关键参数 | 作用 |
|---|---|---|
| `check` | `--file` | 校验草稿（schema+语义），不写盘 |
| `create` | `--file`，`--dedup-mode strict\|warn\|off`，`--ready`，`--force`，`--allow-delivery-task`，`--allow-non-atomic`，`--reason` | 校验→去重→分配 `T-###`→写入→`task.created`（`--force` 只绕过预算门；截止期 `delivery` 阶段默认拒绝新建任务，`--allow-delivery-task` 放行；`final`/`expired` 阶段直接 `BUDGET_EXHAUSTED`）；v1.5 起原子性不满足 → `NON_ATOMIC_TASK`（退出 2），`--allow-non-atomic --reason` 才可覆盖（写 notes+事件） |
| `update` | `--task`，`--file` patch，`--expect-version`，`--allow-non-atomic`，`--reason` | CAS 更新可变字段并重新校验；改出非原子任务同样 `NON_ATOMIC_TASK` |
| `transition` | `--task`，`--to STATUS`，`--reason`，`--approve`，`--approved-by` | 合法手动状态转换 |
| `split` | `--task T`，`--file children.json`，`--reason`，`--allow-delivery-task` | **v1.5 拆任务**：要求调用者持有父任务 live claim；children.json 是任务草稿数组；原子创建子任务（`parent_task_id=T`、继承父依赖、逐个原子性校验），父任务→`blocked` 并释放 claim |
| `list` | `--status` `--type` `--assignee` `--ready-only` | 任务摘要 |
| `show` | `--task` | 任务 + 活认领 + 交付 + 相关事件 |
| `lint` | `--strict` | 项目一致性检查（错误退出 2） |

```bash
python scripts/validate_task.py check --file task.json --json
python scripts/validate_task.py create --project P-swarm-3f9a2c --file task.json \
  --agent A-dsh-host01 --dedup-mode strict --json
python scripts/validate_task.py update --project P-swarm-3f9a2c --task T-003 \
  --file patch.json --expect-version 2 --agent A-dsh-host01 --json
python scripts/validate_task.py lint --project P-swarm-3f9a2c --json
```

去重：`0.6 * 文本相似度(title+objective) + 0.4 * outputs Jaccard`；达到阈值时
`strict` 报 `DUPLICATE_TASK`（退出 3），`warn` 落 `dedup` 字段并警告，`off` 跳过。

预算：`max_open_tasks` / `max_total_tasks` / `max_task_depth` 超限 → `BUDGET_EXCEEDED`（退出 5，
`--force` 可覆盖）；`max_tasks_per_agent_session` 只警告。v1.10：`defaults.max_verify_rounds`
（整数 1–10，默认 3）限制每任务被拒交付轮数，超限 → `VERIFY_ROUNDS_EXHAUSTED`（退出 5，
无覆盖旗标——只能升级人工或关单）。

v1.2：项目 `completed` 后 `create/update/transition` 返回 `PROJECT_COMPLETED`（退出 4）；
`list/show` 仍可读。

## 3b. `swarm.py election`（v1.12 预规划竞选）

| 子命令 | 关键参数 | 作用 |
|---|---|---|
| `status` / `show` | `--project` | 只读阶段/截止时间/platforms/ballots/result/planner/misrouted_gates |
| `platform` / `propose` | `--file`，`--project`，`--agent`，`--client` | campaign 期提交/更新本客户端 platform（O_EXCL/CAS；截止冻结） |
| `vote` | `--for CLIENT`，`--reason`，`--project`，`--agent`，`--client` | voting 期每客户端 1 票；可自投 |
| `seal` | `--project`，`--agent`，`--client` | 仅当截止已到：推进 campaign/vote 并封盘 |
| `finish` | `--sources c1,c2`，`--absorption FILE`，`--project`，`--agent`，`--client` | 当选 planner 整合完成后进入 execution，发 `plan.integrated` |

campaign/vote/integrating 期间 `validate_task.py create` 与 `update --goal-file` 返回
`ELECTION_IN_PROGRESS`（退出 3）。详见 `protocols/planner-election.md`。

## 4. `claim_task.py`

| 子命令 | 关键参数 | 作用 |
|---|---|---|
| `claim` | `--task`，`--lease`，`--takeover` | 原子认领（O_EXCL + CAS），写 `task.claimed`；v1.5 起 `ready` 与 `needs_approval` 都可 claim（gate 任务 claim 后保持 `needs_approval`，claim 者独占审批提问权） |
| `renew` | `--task`，`--lease` | 续租（需 fencing 匹配），更新 `last_seen` |
| `start` | `--task`，`--reason` | 持有者把任务从 `claimed` 推到 `in_progress`，发 `task.updated` |
| `release` | `--task`，`--reason` | 释放，任务回到 `ready`，写 `task.released` |
| `drop` | `--task`，`--reason`，`--fencing-token` | v1.10：持单者报告"无需处理"（不可复现/重复/已被替代）→ claim 归档、任务置终态 `dropped`、原因进 notes，写 `task.dropped`；同伴可 `transition --to ready` 重开 |
| `status` | `--task` | 活认领、是否过期、持有人 |
| `available` | `--limit` | 依赖满足、未认领、非我的任务 + 评分 |
| `takeover` | `--task`，`--reason` | 显式接管过期租约（等同 `claim --takeover`） |
| `transfer-gate` | `--task`，`--reason`，`--lease` | v1.12：planner client 把非 planner 持有的 `needs_approval` gate 转给自己（旧 claim 过期留痕，发 `attention.transferred`） |

```bash
python scripts/claim_task.py available --project P-swarm-3f9a2c --agent A-dsh-host01 --json
python scripts/claim_task.py claim --project P-swarm-3f9a2c --task T-003 \
  --agent A-dsh-host01 --client dsh --lease 1800 --json
python scripts/claim_task.py renew --project P-swarm-3f9a2c --task T-003 --agent A-dsh-host01 --json
python scripts/claim_task.py start --project P-swarm-3f9a2c --task T-003 --agent A-dsh-host01 --json
python scripts/claim_task.py release --project P-swarm-3f9a2c --task T-003 \
  --agent A-dsh-host01 --reason "转去处理阻塞项" --json
python scripts/claim_task.py takeover --project P-swarm-3f9a2c --task T-003 \
  --agent A-claude-host01 --reason "原执行者租约过期，已检查交接记录" --json
```

认领失败语义：`CLAIM_TAKEN`（有效租约）/ `LEASE_EXPIRED`（需 `--takeover`）/
`VERSION_CONFLICT`（期间被改）/ `DEP_UNSATISFIED` / `DEP_FAILED` / `BUDGET_EXCEEDED`（并发上限，
或项目截止期已进入 `final`/`expired` 阶段——此时 `claim`/`start` 一律拒绝，`release` 仍可用）。
同一 agent 的并发上限检查与 `current_tasks` 追加都在 project 锁内完成，两个进程同时 claim
不会超过 `max_concurrency`。

v1.2：项目 `completed` 后 `claim/renew/start/takeover` 返回 `PROJECT_COMPLETED`（退出 4）；
`release/status/available` 仍可用（用于收尾清理）。

## 5. `publish_event.py`

| 子命令 | 关键参数 | 作用 |
|---|---|---|
| `emit` | `--type`，`--task`，`--summary`，`--details`，`--evidence` | 追加事件（速率/重复保护） |
| `tail` | `--limit`，`--since`，`--task`，`--type` | 读取事件 |
| `decision` | `--file` | 分配 `D-###`、写入 `decisions/`、`decision.recorded` |
| `handoff` | `--file` | 校验持有认领 + fencing，分配 `H-###`、`handoff.created` |
| `heartbeat` | | 更新 `last_seen`，60s 内不重复发事件 |

```bash
python scripts/publish_event.py emit --project P-swarm-3f9a2c --type task.progress \
  --task T-003 --summary "协议草稿完成，进入交叉复核" --agent A-dsh-host01 --json
python scripts/publish_event.py decision --project P-swarm-3f9a2c --file decision.json --agent A-dsh-host01 --json
python scripts/publish_event.py handoff --project P-swarm-3f9a2c --file handoff.json --agent A-dsh-host01 --json
python scripts/publish_event.py tail --project P-swarm-3f9a2c --limit 20 --json
```

事件类型全表见 `../schemas/event.schema.json`。`task.completed`/`task.failed`/
`delivery.verified`/`error.reported` 不受速率限制。

## 6. `validate_delivery.py`

| 子命令 | 关键参数 | 作用 |
|---|---|---|
| `check` | `--file` | 静态检查（schema、hash、验收覆盖），不写盘 |
| `submit` | `--task`，`--file` | 写 `delivery/DL-###.json`，任务 → `review`，**v1.11 自动释放 claim（handoff，`claim_released:true`，容量槽释放）**，`delivery.submitted`；返回 `verify_round`（第几轮）；v1.10 起被拒交付达 `defaults.max_verify_rounds`（默认 3）轮后再交 → `VERIFY_ROUNDS_EXHAUSTED`(5)（升级人工或关单）；最后一轮同时发 `budget.warning`；写前意向日志（`.pending`，崩溃可 `swarm.py recover`） |
| `verify` | `--delivery`/`--task`，`--by`，`--allow-self-verify`，`--dry-run` | 重算 hash+测试+验收；通过则任务 `completed`；失败 → 任务回 `ready`（无 holder，claim 归档 + `task.released`），验收者无需持有 claim |
| `reject` | `--task`，`--reason` | 交付 `rejected`，任务回 `ready`（无 holder；v1.11 handoff） |
| `show` | `--delivery` | 交付全文 |

```bash
python scripts/validate_delivery.py check --file delivery.json --json
python scripts/validate_delivery.py submit --project P-swarm-3f9a2c --task T-003 \
  --file delivery.json --agent A-dsh-host01 --json
python scripts/validate_delivery.py verify --project P-swarm-3f9a2c --task T-003 \
  --by A-claude-host01 --json
python scripts/validate_delivery.py verify --project P-swarm-3f9a2c --task T-004 --by A-dsh-host01 --dry-run --json
```

验收通过条件（六项，v1.1 起）：产物存在且 sha256/bytes 匹配；实现/测试/集成类任务有 `exit_code=0`
的测试，且给出 `result_path` 时该文件必须存在；`acceptance[].criterion` 与任务验收条件集合完全一致
且全部 `passed`；高风险任务禁止自我验证（除非显式 `--allow-self-verify`）；**证据质量门**——
每条 `acceptance[].evidence` 非空、不是占位词（`TBD/pending/N/A/未验证/应该可以/…`）、不含模糊措辞、
且带具体锚点（路径/`#L`/`::`/sha256/`exit_code`/测试命令/带扩展名文件），否则 `EVIDENCE_INVALID`
（退出 2，`check`/`submit`/`verify` 都拒绝，且不写盘）；`--by` 必须是项目内已注册 Agent
（`agents/<id>.json` 存在，否则 `AGENT_NOT_FOUND` 退出 4）。

v1.2：项目 `completed` 后 `submit/verify/reject` 返回 `PROJECT_COMPLETED`（退出 4）；
`check/show` 仍可只读执行。

## 7. `score_tasks.py`

| 子命令 | 关键参数 | 作用 |
|---|---|---|
| `recommend` | `--limit`，`--explore RATIO`，`--seed` | 候选评分 + 探索/利用建议 |
| `explain` | `--task` | 逐项分解分数 |
| `pheromone add` | `--kind`，`--tags`，`--tasks`，`--p0`，`--lambda`，`--note`，`--evidence` | 写信息素信号（必须有证据） |
| `pheromone list` | | 当前信号 + 衰减后强度 |
| `pheromone prune` | | 归档低强度/过期信号 |

```bash
python scripts/score_tasks.py recommend --project P-swarm-3f9a2c --agent A-dsh-host01 --limit 5 --json
python scripts/score_tasks.py explain --project P-swarm-3f9a2c --task T-003 --agent A-dsh-host01 --json
python scripts/score_tasks.py pheromone add --project P-swarm-3f9a2c --kind success_path \
  --tags research,documentation --tasks T-001 --p0 0.8 \
  --evidence delivery/DL-001.json --note "文档优先路径一次通过验收" --agent A-dsh-host01 --json
```

评分公式、衰减与探索比例见 `../protocols/task-market.md` 与
`../protocols/pheromone-and-exploration.md`。

## 8. `swarm.py`

| 子命令 | 作用 |
|---|---|
| `home` | 打印解析后的 home 与是否存在 |
| `init` | 等价 `init_swarm.py init` |
| `verify-share` | `--concurrency N`：跨机器共享盘自检（跨进程验证 `mkdir`/`O_EXCL`/`os.replace`/硬链接/追加/延迟），返回调参建议；失败退出 2 |
| `enter` | 等价 `discover_project.py enter`（一键入场；`--goal-file/--goal-text/--goal-stdin`） |
| `duplicates` | `[--threshold 0.9]`：检测重复项目组并给 `suggested_canonical`，只读 |
| `doctor` | Python 版本、home、可写性、schema（12 份）、模板、脚本导入自检（失败退出 2） |
| `agents` | `--project P`：列 Agent（role/parent_agent/stale/current_tasks）与每客户端容量（capacity/active/slots_free），只读 |
| `status` | 任务状态统计、过期租约、阻塞、活认领、最近事件，以及 `deadline`（§6 三档）；v1.2 起每项目增加 `completion{ready,blockers,categories,counts}`、`stalled`、`orphaned_claims`，顶层增加 `stalled_projects`、`completion_ready_projects`；v1.3 起每项目增加 `first_entrant`；v1.4 起每项目增加 `pending_approvals` 摘要；v1.10 起每项目增加 `stale_intents`（崩溃的多步命令），顶层增加 `projects_with_stale_intents` |
| `deadline` | `--project P`（只读）或 `--set ISO8601-UTC` / `--clear`：读写 `PROJECT.json.policy.deadline_at`（CAS + `project.updated` 事件），返回 `deadline_state`。阈值：`final` 剩余 ≤300s、`delivery` 剩余 ≤2700s（长任务）；总时长 ≤2700s 的短任务 final/delivery 同为 300s，实际只有 normal→final |
| `session-guard` | `--project P --agent A [--assert] [--force]`：会话结束硬门。返回 `may_end`（仅项目 completed/archived 为 true）、`first_entrant`、`is_first_entrant`、`active_peers`、`pending_approvals`、`my_live_claims`、`open_tasks`、`ready_tasks`、`pending_verification`、`takeover_ready`、`orphaned_claims`、`completion`、`next_actions`、`notice`；v1.3 先入后出：owner 在还有 `active_peers` 时 `may_end` 为 false，`--force` 仅解除该等待（不写盘，notice 记录强制）；`--assert` 且 may_end=false → 退出 5 `SESSION_NOT_SAFE`；v1.4 起 `next_actions` 会提示「已有待答审批（由 X 提问），不要重复问用户」 |
| `recover` | v1.10：解析 `<project>/.pending/` 写前意向日志——任务已达预期终态 → 只清日志；否则回滚该命令的孤儿文件并上报。任何 Agent 可跑；`status` 的 `stale_intents` 指向它 |
| `next` | 按 agent 选择最高分可认领任务（仅建议，不认领） |
| `version` | skill 版本 |

```bash
python scripts/swarm.py doctor --json
python scripts/swarm.py verify-share --home \\nas\swarm --concurrency 4 --json
python scripts/swarm.py agents --project P-goal-d0142621bf1d --json
python scripts/swarm.py status --project P-swarm-3f9a2c --json
python scripts/swarm.py session-guard --project P-swarm-3f9a2c --agent A-dsh-host01 --assert --json
python scripts/swarm.py deadline --project P-swarm-3f9a2c --set 2026-11-01T08:00:00Z \
  --agent A-dsh-host01 --json
python scripts/swarm.py next --project P-swarm-3f9a2c --agent A-dsh-host01 --json
python scripts/swarm.py recover --project P-swarm-3f9a2c --json
```

## 9. `approval.py`（人工审批门，v1.4 新增）

同一项目同一时刻**只允许一个**待用户答复的问题；问用户前先 `ask`，同链路多个待批任务用 `--also`
合并成一次提问。数据：`approvals/AP-<主任务>.json`（`schemas/approval.schema.json`）。

| 子命令 | 关键参数 | 作用 |
|---|---|---|
| `ask` | `--task T`，`--also T-008,...`，`--summary TEXT`，`--ttl S`（默认 1800），`--agent A` | 原子登记一次审批提问。**要求调用者持有 batch 内每个任务的 live claim**（缺失 → exit 3 `CLAIM_REQUIRED`；被他人持有 → exit 3 `CLAIM_TAKEN`）。同一任务已 asked → 幂等 `deduplicated=true`；项目已有别的 asked → `APPROVAL_PENDING`；任务不在 needs_approval → `APPROVAL_NOT_PENDING` |
| `status` | `--project P`，`--task T`（可选） | 只读：全部审批记录 + `active` + `pending` 摘要 |
| `answer` | `--task T`，`--decision approve\|reject`，`--agent A`，`--by "user:<id>"`，`--note`，`--relay` | 落盘用户答复（幂等；重复 → 退出 3 `APPROVAL_ALREADY_ANSWERED`）。approve 批量写 `approval` 并把 tasks 推进 `ready`，reject 置 `cancelled`；发 `task.approved`/`task.rejected`；非 requester 或 claim 已丢失时必须 `--relay`（跨客户端代答留痕），否则 `APPROVAL_NOT_OWNER` / `LEASE_LOST` |
| `cancel` | `--task T`，`--agent A`，`--reason` | requester 撤回提问（→ `cancelled`），释放单点让别的任务提问 |

```bash
python scripts/approval.py ask --project P --task T-007 --also T-008 \
  --agent A-zcode-host01 --summary "P003 成片通过独立 QC；批准后 Spreado 发布抖音（含 AI 声明）。是否批准？" --json
python scripts/approval.py status --project P --json
python scripts/approval.py answer --project P --task T-007 --decision approve \
  --agent A-zcode-host01 --by "user:jack" --note "同意发布" --json
python scripts/approval.py cancel --project P --task T-007 \
  --agent A-zcode-host01 --reason "用户要求先改片" --json
```

`validate_task.py transition --to ready --approve --approved-by` 旧路径仍可用；但任务存在未答复
asked approval 时会被 `APPROVAL_PENDING` 拦住，必须先 `approval.py answer`。

## 10. `board.py`（短共享上下文，v1.1 新增）

类型：`FACT` / `OBSERVED` / `FAIL` / `CLAIM` / `PATCH_SUMMARY`；content 上限 100 字符
（`PATCH_SUMMARY` 300）；长内容走 `--detail-file`；`read/snapshot` 只重放最近 2000 条，
`grep` 扫全历史。`note`/`ack`/`snapshot` 的 `--agent` 必须已注册（`AGENT_NOT_FOUND` 退出 4）。
存储：`board/notes/N-###.json`（不可变）+ `board/notes/detail/` + `board/cursors/<agent>.json`。

| 子命令 | 关键参数 | 作用 |
|---|---|---|
| `note` | `--type`，`--content`，`--delegation-id`，`--ttl`，`--detail-file`/`--detail-text` | 追加一条 gist；`PATCH_SUMMARY` 必须 `files= \| idea= \| evidence=` 且 evidence 非占位词（否则 `EVIDENCE_PLACEHOLDER`，不落盘）；超长截断并返回 `truncated/original_length` |
| `read` | `--all` | 实时视图（去重+过期过滤+分组渲染）；`--all` 保留过期 CLAIM 与原始字段；**不推进游标** |
| `snapshot` | `--peek` | 取未读并推进游标（`--peek` 只读）；推进到本轮扫描到的最大 raw note id；返回 `unread/cursor_before/cursor_after/rendered/board_degraded` |
| `ack` | `--cursor N` | 单调推进游标（不倒退）；重复 ack 返回 `advanced=false` |
| `grep` | `--words EXPR`，`--types LIST`，`--limit N`，`--since YYYY-MM-DD` | 布尔检索：`&` 优先于 `|`，括号分组，空格字面；词项 ≤50、limit ≤500（越界夹取并 `limit_clamped`）；返回 `total/returned/truncated` |
| `unfold` | `--labels N-000123,...` | 展开 detail 全文；标签 >100 进 `dropped_over_cap`，缺失进 `unknown` |

```bash
python scripts/board.py note --project P --agent A-dsh-host01 --type FAIL \
  --content "tests/test_x.py::test_retry fails on Windows: os.replace PermissionError" --json
python scripts/board.py note --project P --agent A-dsh-host01 --type PATCH_SUMMARY \
  --content "files=swarmlib.py | idea=retry replace | evidence=unittest 212 passed" \
  --delegation-id T-004 --json
python scripts/board.py snapshot --project P --agent A-dsh-host01 --json
python scripts/board.py read --project P --all --json
python scripts/board.py grep --project P --words "(timeout|lease)&fencing" --types FAIL|FACT --json
python scripts/board.py unfold --project P --labels N-000123 --json
```

## 11. 常见工作流

```bash
# 主流程：每个客户端拿到同一段 /agent-swarm 目标文本
python scripts/discover_project.py enter --goal-file goal.txt \
  --agent A-<client>-<host> --client <client> --session <session> \
  --capabilities <真实能力> --json
# needs_plan=true  → create 5-9 个任务 + update --goal-file → claim
# needs_plan=false → candidates → claim

# 认领/开工/交付/互验
python scripts/claim_task.py claim --project P-xxx --task T-00N --agent A-... --client <client> --json
python scripts/claim_task.py start --project P-xxx --task T-00N --agent A-... --json
python scripts/publish_event.py emit --project P-xxx --type task.progress --task T-00N --summary "..." --agent A-... --json
python scripts/validate_delivery.py submit --project P-xxx --task T-00N --file delivery.json --agent A-... --json
python scripts/validate_delivery.py verify --project P-xxx --task T-00N --by A-other --json

# 客户端退出前的交接
python scripts/publish_event.py handoff --project P-xxx --file handoff.json --agent A-... --json
python scripts/claim_task.py release --project P-xxx --task T-00N --agent A-... --reason "会话即将结束" --json
```
