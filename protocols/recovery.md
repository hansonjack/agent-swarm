# 故障恢复协议（recovery）

> 适用对象：巡检者、接管者、即将退出的执行者、失败任务的接手人。
> 机制来源：CONTRACT §6.3（租约/fencing）、§5（失败重试）、§7.6（heartbeat/handoff）、
> **A16.2/A16.4（错峰入场、follow 报告过期租约、跨机慢盘）、A18（worker 替换/接管）**；
> 共享盘部署与 `verify-share` 见 [cross-machine.md](cross-machine.md)；
> worker 扇出与容量见 [worker-fanout.md](worker-fanout.md)。

## 1. 何时触发

- 通过 `/agent-swarm <goal>` 重新 `enter` 进入同一项目（幂等）后，检查自己旧 claim 是否已被接管。
- `enter --follow` 的返回里出现 `takeover_ready`（别的机器/客户端留下的过期租约）。
- 定期巡检时发现租约将在 `claim_renew_seconds`(300s) 内到期且无人续租。
- `claim_task.py status` 返回 `expired: true`。
- 收到 `task.blocked`、`task.failed`、`delivery.rejected` 事件。
- 客户端即将关闭 / 会话即将结束，手上有 `claimed|in_progress` 任务。
- 旧执行者重新上线，发现自己的 claim 已被接管（fencing 失配）。
- `validate_task.py lint` 报 stale lease。

## 2. 前置读取

1. `board/claims/<task_id>.json`（若存在）与 `board/claims/history/<task_id>.<claim_seq>.json`：
   `lease_until`、`fencing_token`、`agent_id`、`status`。
2. `board/tasks/<task_id>.json`：`status`、`claim`、`retry`、`result`、`notes`。
3. `agents/<agent_id>.json`：原执行者 `last_seen`、`status`、`current_tasks`。
4. `handoffs/<task_id>.<handoff_seq>.json`：已完成、未解决、风险、未验证假设。
5. `delivery/` 中该任务的交付：是否已有 `submitted|verified`。
6. `board/events/<今天>.jsonl` 的 `task.progress`/`task.renewed`/`agent.heartbeat`：最后活动时间。
7. `artifacts/` 下该任务产物的 mtime 与内容：是否已有可用成果。
8. `enter --follow` 返回的 `takeover_ready`（过期租约列表）、`wait_status`、`peers`；
   共享盘慢时先看 [cross-machine.md](cross-machine.md) 的 `verify-share` 推荐值。

## 3. 步骤：心跳与续租（常规健康维护）

| 动作 | 命令 | 频率/规则 |
|---|---|---|
| 心跳 | `python scripts/publish_event.py heartbeat --json` | 每 ≤60s 去重；更新 agent `last_seen`、emit `agent.heartbeat` |
| 续租 | `python scripts/claim_task.py renew --task T-101 --lease 1800 --json` | 每 `claim_renew_seconds`(300s)；必须带匹配 `fencing_token` |
| 状态检查 | `python scripts/claim_task.py status --task T-101 --json` | 巡检/接管前必跑 |

`lease_seconds` 默认 1800；`policy.lease_seconds` 可覆盖。**租约是有限承诺**，不是所有权：
到期即失效，别人可以接管（见第 5、6 节）。

**跨机慢盘注意（A16.1）**：

- 每台机器时钟用 NTP 同步；所有时间戳是 UTC。时钟偏差会让 `lease_until` 提前/延后失效。
- 共享盘延迟高时，按 `verify-share` 的 `recommendations.lease_seconds_min` 抬高 `lease_seconds`，
  并把续租间隔取 `claim_renew_seconds` 的一半开始（不要卡到期前几秒）。
- `agent.heartbeat` 每机器各发各的（≤60s/次）；它只证明该机器 Agent 活着，不证明任务在推进。
- 不要在慢盘上用 mtime 判断"是否仍在写"；以事件（`task.progress`/`task.renewed`）与 claim 状态为准。

### 3.1 规划租约过期与接管（A17.3）

空项目（任务数 0）的规划权在 `<project>/board/plan.lease.json`（内部文件）：

1. **先读租约**：`lease_until > now` 且 holder 是别人 → **不要接管规划**，也不要创建首任务
   （`validate_task.py create` 会 exit 3 `PLANNING_LEASE_HELD`）；用 `enter --follow` 等 owner
   的任务出现（`wait_status=planning`）。
2. 租约已过期（或不存在）：重跑同一条 `enter` 即可原子重新竞争租约（`O_EXCL` + CAS）；
   赢的人 `planning.owner=true` 才可规划。没有单独的"plan lease takeover"命令，也**不要**
   手工删/改租约文件。
3. owner 在规划中途崩溃：最多等 `defaults.plan_lease_seconds`(默认 900) 后重跑 `enter`。
   若此时已有部分任务（任务数 > 0），你只是普通后入者：不要 reset/重规划，按缺口用
   `--dedup-mode strict` 补动态任务即可（A17.3 只保护"首个任务"）。
4. 规划完成后 owner 的任务出现，`enter` 会删除其租约；不要保留过期租约占位。

### 3.2 归档项目（A17.4）

`PROJECT.json:status == "archived"` 的项目**只读**，不属于可恢复对象：

- 不 claim/renew/release/start、不 create/update task、不 submit/verify delivery（exit 4
  `PROJECT_ARCHIVED`）；只读命令可用来读历史。
- 不"重新激活"归档项目来继续工作；按 `links`/archive reason 找 canonical 项目。
- 归档项目里的旧 claim 不再接管；向用户报告并记录，不要新建同名项目绕过。

### 3.3 Worker 的 stale/替换/接管（A18）

Worker 是完整 board 成员（`agents/<agent_id>.json` 的 `metadata.role=worker/parent_agent`），
coordinator 用 `python scripts/swarm.py agents --project P --json` 巡检：

1. `stale:true`（`last_seen` 超过 `defaults.agent_stale_seconds`，默认 900）的 worker 视为退出：
   它不占容量，可以 spawn 新 worker（`-w<N>` 新 id）补位；**替换总数不超过
   `defaults.max_agents_per_client`**（coordinator 计入）。
2. 替换前查旧 worker 的 claim：有效租约 → 不抢，等它到期；过期 → `claim_task.py takeover
   --task T --reason "worker stale > agent_stale_seconds"`（判定流程仍按第 5 节）。
3. 旧 worker 恢复上线：先 `claim_task.py status`；`LEASE_LOST` 就停写，改领新任务，不抢回。
4. coordinator 自己 stale/退出：worker 继续按自己的 lease 工作；新的 coordinator 通过
   `swarm.py agents` 发现它们（`parent_agent` 可能已 stale），接管父角色继续监控/验收。
5. Worker 报 `CLIENT_CAPACITY_EXCEEDED`：不要重试 spawn，先等 stale/退出释放 active 计数。
6. 不手工删 agent 记录/claim 文件；不接管有效租约。

## 4. 步骤：`enter --follow` 报告的过期租约（A16.2）

错峰入场时，`enter --follow` 每轮会**报告** `takeover_ready`（过期 claim），但**不会自动接管**。
处理流程：

1. 读 `takeover_ready` 条目：`task_id`、`agent_id`、`lease_until`、`fencing_token`。
2. 按第 5 节判定原执行者状态；任一活跃迹象 → 本轮不接管，下轮 follow 再看。
3. 确认中断 → `claim_task.py takeover --task T --reason "..."`（理由写清复核证据）。
4. 接管后按第 6 节继续；被接管者若稍后回来，会收到 `LEASE_LOST`（见第 11 节）。
5. 慢盘上不要因为"刚过期 5 秒"就抢：先看 `verify-share` 推荐 lease 与最后事件时间。

## 5. 步骤：租约过期后的接管判定（先验证，再接管）

顺序执行，任何一步显示"仍在进行"就**不要**接管：

1. `claim_task.py status --task T-101`：确认 `expired: true` 且无新 claim。
2. 看原执行者：`agents/<agent_id>.json:last_seen` 是否在近 2 个租约周期内；`status` 是否 `offline`。
3. 看活动痕迹：`publish_event.py tail --task T-101 --limit 20 --json`，最后 `task.progress` 时间。
4. 看产物：`artifacts/` 是否有 mtime 新于最后事件的半成品；`delivery/` 是否已有 `submitted` 交付。
5. 有交接记录？有则直接按交接的 `recommended_next_steps` 继续，**不要从头重做**。
6. 综合判断：仍有活跃迹象 → 等待下一个周期并 `heartbeat` 记录观察；确认中断 → 第 6 节接管。

判定原则：**宁可晚一个周期，也不要双执行者并发写同一产物**。

## 6. 接管理由与动作

```bash
python scripts/claim_task.py takeover --task T-101 --reason "holder last_seen 41m ago, no progress event 35m, artifacts unchanged" --json
```

等价命令：`claim_task.py claim --task T-101 --takeover`（只对过期 claim 有效）。

v1.13.8 机器强制护栏（把第 5 节的判定原则落进代码）：

- 旧持有者在 `lease_until` **之后**仍有心跳（`last_seen > lease_until`）→ `HOLDER_STILL_ALIVE`
  (exit 3)，默认拒绝接管——它活着、在干活，不是死了。确需强抢（如 holder 卡死循环刷心跳）
  用 `--force` 并在 `--reason` 写清证据；planner 的 `transfer-gate` 不受限。
- 接管成功的同时回收旧持有者的 `current_tasks` 并发槽；其 `release/renew` 因 `LEASE_LOST`
  失败时，下一次 heartbeat / claim 的对账自愈也会清掉残留。

内部结果（CONTRACT §6.3 第 5 条）：旧 claim 历史记录置 `expired` 并移入
`claims/history/<task_id>.<old_seq>.json`；新 `claim_seq = old_seq + 1`；
`takeover_of = 旧 fencing_token`；任务 CAS 更新；emit `task.taken_over`。

接管后必须：
1. 读 `handoffs/` 与 `artifacts/`，按第 8 节幂等规则继续，**不重复已完成步骤**。
2. 开始执行前调用 `claim_task.py start --task T-101 --reason "resume after takeover"` 把任务置
   `in_progress`（holder-only 入口，`validate_task.py transition` 不能代替）。
3. 若旧执行者留下了未验证假设，要么验证，要么在交付 `known_limits` 披露。
4. 对会写产物的任务，先确认没有并发写入者（服务端/外部系统也要检查）。

## 7. 交接记录（必含项）

```bash
python scripts/publish_event.py handoff --file /tmp/H-T-101.json --json
```

前提：`from_agent` 持有 live claim 且 `fencing_token` 匹配（否则脚本拒绝）。文件从
`<project>/templates/HANDOFF_TEMPLATE.json` 复制（skill 源
`../templates/project/handoffs/HANDOFF_TEMPLATE.json`；A11），九项必填：

| 字段 | 必含内容 |
|---|---|
| `completed_work` | 已完成项，带产物路径 |
| `artifact_paths` | 真实存在的产物文件路径 |
| `verification` | `{status: passed|partial|failed, notes}`：验了什么、怎么验 |
| `open_issues` | 未解决问题 + 复现线索 |
| `risks` | 下一位可能踩的坑 |
| `recommended_next_steps` | 下一步动作 + 验收提示 |
| `unverified_assumptions` | 对方不得直接假设成立的事项 |
| `claim_fencing_token` | 当前 fencing token（证明交接来自合法执行者） |
| `to_agent` | 指定接收者或 `null`（广播给接管者） |

交接后通常 `release --reason "handoff"`（任务回 `ready`），让接收者用正常 claim 流程接手；
不要保留 live claim 让任务被自己空占。

编号口径（A7）：`handoffs/<task_id>.<handoff_seq>.json` 的 `handoff_seq` **每任务**从 1 递增
（`max(existing seq for that task)+1`）；`handoff_id`（`H-###`）是**项目级**单调计数。两者都在
`project` 锁内分配，交接文件以 `O_EXCL` 写入，不会互相覆盖。

## 8. 幂等与外副作用防护

**幂等键约定**：`<task_id>/<step>/<target>`，例如 `T-101/build/artifacts/report.pdf`。写入位置：
`board/events` 事件的 `details.idempotency_key` + `delivery.notes` + 产物旁注（`artifacts/<name>.meta.txt`）。
外部对象若有原生 key（部署 release 名、支付单号、消息 id），优先用它。

重试前检查清单：

1. 产物是否已存在且 `sha256` 与目标一致 → 一致则跳过写入，只补事件。
2. 事件里是否已有同 `idempotency_key` 的成功记录 → 有则不重复执行。
3. 外部系统是否已产生副作用（查单号/版本/发布记录）→ 有则只做核对，不重放。
4. 副作用是否可逆？不可逆（付款、删除、发布）且无确认记录时，先 `task.blocked` 请求审批/确认。
5. `policy.high_impact_actions` 命中时：必须 `risk_level: "high"` + 已审批 + 非旧 fencing 持有者。

### 8.1 写前意向日志（v1.10：多步命令的崩溃恢复）

跨文件多步写（`validate_task.py split` 的"发子任务 → 改父任务 → 放 claim"；交付 submit 的
"分配 DL → 任务转 review"）无法做成单文件原子。异常路径由命令自己回滚；**崩溃路径**由意向日志兜底：
命令动手前把 `{command, agent_id, task_id, files, expect_status}` 写进 `<project>/.pending/<key>.json`
（O_EXCL），完成写之后才删除。进程死在中间时该文件留存：

- `swarm.py status` 列出 `stale_intents`（哪个命令、哪个任务、何时）；
- 任何 Agent 跑 `swarm.py recover --project <P>`：任务已到 `expect_status` → 只清日志（命令其实成功了）；
  否则删除 `files` 里列出的孤儿文件（已核查未被引用/不是任务文档本身）并上报；
- `.pending` 是内部控制状态（同 `board/plan.lease.json`），不进 lint、不发事件。

对等蜂群没有中央看门狗：**看到 `stale_intents` 就顺手 recover**，不要等出问题。
来源：dsh-superagent 的 stored-work/effects 模式（先落盘意图、提交后执行、失败退避重试），见
[../reference/dsh-superagent-mapping.md](../reference/dsh-superagent-mapping.md)。

## 9. 失败后处理路径

### 9.1 有界重试

```bash
python scripts/validate_task.py transition --task T-101 --to failed \
  --reason "attempt 2: integration test still red on T-099 contract" --json
python scripts/validate_task.py transition --task T-101 --to ready \
  --reason "retry attempt 3 of 3; narrowed to unit-level contract" --json
```

- `failed -> ready` 由 transition 自动把 `retry.count` +1；`retry.count + 1 > retry.max` →
  exit 5 `RETRY_EXHAUSTED`（新增错误码），此时不得继续重试。
- `retry` 也可用 `validate_task.py update --file` 修正（约束 `0 <= count <= max`、`max >= 1`）；
  手工修正只用于纠正计数，不用于绕过 `RETRY_EXHAUSTED`。
- `blocked -> ready`（解除阻塞）**不**递增 retry。
- 重试必须**改变策略**（缩小范围/加日志/换方法），原样重跑同一失败不算重试。

### 9.2 缩小（split）

原任务范围过大时：新建更小任务，原任务缩为集成/汇总并改 `dependencies`：

```bash
python scripts/validate_task.py create --file /tmp/T-112.json --dedup-mode strict --json
python scripts/validate_task.py update --task T-101 --file /tmp/patch-T-101.json --expect-version 4 --json
```

### 9.3 转交（transfer）

`handoff` + `release`（交接见第 7 节）；接收者按正常流程 `claim`。不要直接把任务文件里的
`claim.agent_id` 改成别人。

### 9.4 人工介入

无法自动解决（方案冲突、无权限、预算耗尽、外部系统故障）：

```bash
python scripts/publish_event.py emit --type task.blocked --task T-101 \
  --summary "need human: cannot delete production data without approval" \
  --details '{"need":"approval","impact":"T-101 blocked","deadline":null}' --json
```

`risk_level: "high"` → 走 `needs_approval`，由用户 `--approve --approved-by "user:<id>"` 放行。
人工介入期间**不要**让任务无限被占用：`release` 或维持短租约定期续。

### 9.5 任务不可恢复

`task.failed` + 决策记录 + 新建替代任务；原任务保留（`failed`/`superseded`），不删除历史。

## 10. 客户端离线：任务不永久绑定

- 认领是有租约的临时授权；客户端退出后租约自然到期，其他 Agent 可接管（第 6 节）。
- **不要假设事件能唤醒离线客户端**：写入 `task.created` 不等于 Claude Code/DSH 会自动恢复执行。
  需要额外确认该客户端是否有持续运行或外部唤醒能力；没有就只能靠下次人工/启动时自行 `search`。
- 主动退出前：写交接（第 7 节）+ `release`（第 3 节表）优先于"留着 claim 以防万一"。
- OpenViking/记忆层不能替代任务调度与唤醒（见 [memory.md](memory.md) 第 6 节）。

### 10.1 停滞项目（stalled）与孤儿认领（v1.2）

如果所有客户端都已退出/失联，项目会停在「有未完成任务、但没有活 Agent」的状态：

- `swarm.py status` 会标 `stalled: true` 并列出 `orphaned_claims`（claim 已过期但任务非终态）；
  `enter` 的响应同样带 `stalled` / `orphaned_claims`。
- **协调者/新入场者必须恢复，而不是等待**：对每个孤儿认领先 `claim_task.py status` 读交接记录，
  再决定 `claim --takeover`（有证据可继续）或 `release`（无进展，回 ready 让别人做）。
- 恢复后按正常循环推进；确认目标已完成时，先补齐已验证交付，再过
  [verification.md](verification.md) §3.5 的项目完成门，而不是让项目永远 active。
- 不要把「没人推进」当成完成：`session-guard` 会阻止在 active 项目上结束会话，直到项目完成门通过。
- **先入后出**：项目 `created_by`（首个入群者）必须最后退出。恢复完成后，如果 owner 还在线，
  应由 owner 等 `active_peers` 退出后收口；如果 owner 已失联，接管者完成收尾后按
  `session-guard` 正常退出，并在报告里说明「owner 已失联、由 X 接管收尾」。

## 11. 旧执行者恢复时的 fencing 防护

旧 Agent 回来时可能持有陈旧状态，必须按 fencing 收敛：

1. 重新 `claim_task.py status --task T-101`：读取当前 live claim 与 fencing token。
2. 试图 `renew`/`release`/`submit`/`verify` 时，若你的 token 不是当前 live token →
   `LEASE_LOST`(exit 3)。**这是保护，不是错误**：立即停止写入。
3. 若任务已被接管：不要抢回；读 `handoffs/` 与新执行者的进度，改为做别的任务或等待协作请求。
4. 若任务回到 `ready`（前一位 release）：重新走 `claim` 正常流程，凭 claim_seq+1 获得新 token。
5. 若你已经在旧租约下写了产物：不要回滚他人的新产物；把你写的部分作为证据写进事件，让当前
   执行者决定是否复用（可能产生合并工作）。
6. 服务端/外部系统同样要校验 fencing（或幂等键），否则旧执行者恢复后可能覆盖新结果。

## 12. 产物

| 产物 | 路径 | 必含 |
|---|---|---|
| 交接记录 | `handoffs/<task_id>.<handoff_seq>.json` | 九项必填字段 + `claim_fencing_token` |
| 历史认领 | `board/claims/history/<task_id>.<claim_seq>.json` | 终态 `released|expired|taken_over|completed` |
| 任务状态/结果 | `board/tasks/<task_id>.json` | `claim: null` 或新 claim；`retry`；`notes` 记恢复过程 |
| 恢复证据 | `artifacts/<task_id>-recovery-*.txt` | 巡检命令输出、mtime 列表、接管判定依据 |
| 事件 | `board/events/<日期>.jsonl` | heartbeat/renew/taken_over/handoff/blocked/failed/`task.updated`（start） |

## 13. 事件

| 事件 | 触发点 | `summary` 要点 |
|---|---|---|
| `agent.heartbeat` | 心跳 | agent_id、last_seen、current_tasks 数（60s 去重） |
| `task.renewed` | 续租 | 新 lease_until（60s 内可静默） |
| `task.updated` | `claim_task.py start` | `claimed → in_progress`、reason |
| `task.taken_over` | 接管 | 旧 fencing、新 claim_seq、判定依据 |
| `handoff.created` | 交接 | 已完成、未解决、推荐下一步 |
| `task.released` | 主动释放 | 原因、剩余工作位置 |
| `task.blocked` / `task.unblocked` | 阻塞/解除 | 缺什么、谁提供 |
| `task.failed` | 重试耗尽/不可恢复 | 原因、已尝试、建议 |
| `error.reported` | 引擎/环境异常 | 命令、退出码、错误码、影响面 |

## 14. 反模式

1. **租约一过期就立刻接管**：不检查原执行者状态，造成双执行者并发写。
2. **老 Agent 用旧 fencing 继续写**：覆盖新执行者成果（应被 `LEASE_LOST` 拦下）。
3. **留 live claim 后直接退出**：任务被锁到租约到期，其他人无法接手。
4. **交接只写"完成一半"**：接收者被迫重新推理，最容易产生重复副作用。
5. **重试不改变策略**：同一失败循环 3 次，预算烧完。
6. **无幂等键重放外部副作用**：重复部署、重复付款、重复发消息。
7. **假设事件会唤醒离线客户端**：任务写进 shared 目录就以为会有人执行。
8. **删掉失败任务/旧 claim 历史**：丢失审计与 `claim_seq` 连续性。
9. **巡检只读不记录**：没人知道你已经判断过"仍在执行"，下一轮又判断一次。

## 15. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；`enter --follow` 报告的 `takeover_ready` 才是过期租约来源，不靠猜谁在线。
- [ ] 空项目先读 `board/plan.lease.json`；租约有效且 holder 是别人时未接管规划、未建首任务（避免 `PLANNING_LEASE_HELD`）。
- [ ] 规划租约过期后才通过重跑 `enter` 重新竞争；未手工删/改租约文件。
- [ ] 归档项目只读：未在 `archived` 项目上 claim/create/update/submit/verify，按 link 去 canonical。
- [ ] Worker stale（`swarm.py agents` 的 `stale:true`）才替换/接管；替换不超过 `max_agents_per_client`，未接管有效租约（A18）。
- [ ] 巡检会 `status` + 读 `last_seen` + `tail` 事件 + 看产物 mtime，再判定是否接管。
- [ ] 接管前确认 claim 已 `expired`，接管命令带可复核的 `--reason`（含 last_seen/最后事件/慢盘推荐值）。
- [ ] 慢共享盘上按 `verify-share` 推荐值抬高 stale/lease，时钟 UTC/NTP，不用 mtime 判断活跃。
- [ ] 退出前写了含九项字段的交接并 `release`，未空占租约。
- [ ] 接管/重试前按幂等键检查了产物、事件与外部副作用。
- [ ] 重试有界且改变策略；`RETRY_EXHAUSTED`(exit 5) 后不继续重试，改走拆分/转交/人工介入。
- [ ] 旧执行者恢复时先读 live claim，`LEASE_LOST` 后立即停写。
- [ ] 不假设事件能唤醒离线客户端；离线期间的进展通过 shared 状态与交接表达。
- [ ] 恢复全过程有事件与证据，未删除历史 claim/失败任务。
