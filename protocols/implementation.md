# 实现与协作协议（implementation）

> 适用对象：领取 `type` 为 `implementation|integration|documentation|operations|testing` 任务的执行者。
> 认领规则见 [task-market.md](task-market.md)；验收见 [verification.md](verification.md)；
> 中断恢复见 [recovery.md](recovery.md)；共享 OV 经验见 [openviking-swarm.md](openviking-swarm.md)；
> 共享盘/跨机见 [cross-machine.md](cross-machine.md)。

## 1. 何时触发

- 通过 `/agent-swarm <goal>` 的 `discover_project.py enter` 进入项目后，`candidates` 中有实现类任务
  （或 `needs_plan=true` 时自己规划出实现任务）。**错峰入场是常态**：不假设其他机器同时在线，
  开工前以共享盘上的任务/claim 状态为准。
- 任务 `claim` 成功且任务 `type` 不是 `research`/`verification`。
- **worker 任务（A18）**：`agents/<agent_id>.json` 的 `metadata.role=worker`、
  `metadata.parent_agent=<coordinator>`；交付后必须向 coordinator 报告（见
  [worker-fanout.md](worker-fanout.md) 第 9 节），不得自验、不得规划。
- 作为交接的接收方（`handoff.created` 事件 / `handoffs/<task_id>.<seq>.json`）接手未完成工作。
- 研究结论已发布（`research.published`），实现任务依赖满足。

## 2. 前置读取（开工前必须读完）

1. `board/tasks/<task_id>.json` 全文：`objective`、`inputs`、`outputs`、`dependencies`、
   `acceptance_criteria`、`required_capabilities`、`estimated_cost`、`retry`、`risk_level`。
2. 依赖任务的 `delivery/*.json` 与 `result`：依赖已交付了什么、可靠程度、已知限制。
3. `decisions/*.json`：与本次实现相关的已定方案；冲突时先看决策，不要自行改变架构。
4. `research/` 中任务 `inputs` 指定的报告：方案与 `[ASSUME]` 清单。
5. `handoffs/` 中该任务的历史交接记录（若有）：已完成、未完成、风险、下一步。
6. 共享 OpenViking `<goal_key>/experience/` 与 `research-index.md`（A16.4 shared）：同类任务的
   跨客户端经验；复用前核对版本/环境（见 [openviking-swarm.md](openviking-swarm.md) 步骤 3）。
   跨机复用看共享盘 `research/`、`decisions/`、`handoffs/`、`delivery/`，不是 OV。
7. `PROJECT.json:policy`：`require_verification`、`high_impact_actions`、`allowed_clients`。
8. `agents/<agent_id>.json`：自己的 `current_tasks`、`max_concurrency`。

## 3. 任务契约（执行中不得静默改变）

| 契约项 | 执行义务 |
|---|---|
| `objective` | 产出"什么结果算完成"；中途发现目标不可达 → `blocked` + 决策提案，不自行改目标。 |
| `inputs` | 只这些是权威输入；缺输入先查事件/交接，不要凭空假设。 |
| `outputs` | 你的**写入白名单**。写 `outputs` 之外的共享文件必须先 `update` 扩展范围或新建任务。 |
| `dependencies` | 依赖未 `completed` 不得开工；依赖产物有缺陷 → 发 `task.blocked` 并指出证据。 |
| `acceptance_criteria` | 每条都要能判 true/false；交付时逐条映射证据。 |
| `estimated_cost`/`priority` | 超支 2 倍以上要 `task.progress` 说明并考虑拆任务。 |
| `risk_level` | `high` 涉及 `policy.high_impact_actions` 时必须已有 `approval.approved_by`。 |
| `retry` | `failed → ready` 自动把 `retry.count` +1；`retry.count+1 > retry.max` → `RETRY_EXHAUSTED`(exit 5)。用尽则转交/缩小/上报。 |

## 4. 步骤

### 步骤 1 — 确认执行权并进入执行态

```bash
python scripts/claim_task.py status --task T-101 --json
python scripts/claim_task.py claim --task T-101 --lease 1800 --json
python scripts/claim_task.py start --task T-101 --reason "begin implementation" --json
```

执行流程固定为 **claim → start → progress → submit**：
- `claim` 只拿到执行权，任务停在 `claimed`；
- `start` 是 holder-only 的 `claimed → in_progress` 入口（`validate_task.py transition` 不允许做此
  转换），claim/fencing 不变，emit `task.updated`；
- 之后按检查点发 `task.progress`，交付走 `validate_delivery.py submit`。

记住 `fencing_token`；之后每一步写操作前确认租约仍有效。v1.13.8「租约跟随活性」：任何一次
board 命令都会自动续租剩余 < `claim_renew_seconds` 的**活**租约（信封 `data.auto_renewed`），
所以正常干活租约不会过期；`start` 不刷新租约，长时间只跑一条外部命令（渲染/长思考）前后各
跑一次任意 board 命令保活。需要大幅拉长租约时显式：

```bash
python scripts/claim_task.py renew --task T-101 --lease 1800 --json
```

### 步骤 2 — 固定修改范围（代码类任务）

1. 从 `outputs` 推导文件白名单；写入前检查每个路径都在白名单内。
2. 使用 Git 分支或独立工作树隔离（CONTRACT §0.4：Git 推荐但非必需；无 Git 时用独立目录并在
   `notes` 记录路径）。分支名 `task/<task_id>-<slug>`。
3. 开工先记录基线（便于验证者比较）：

```bash
git status --short > artifacts/T-101-baseline-status.txt 2>&1
git rev-parse HEAD >> artifacts/T-101-baseline-status.txt
```

4. 提交前用差异自查范围：

```bash
git diff --stat > artifacts/T-101-diffstat.txt
git status --short > artifacts/T-101-status.txt
```

`artifacts/` 里是真实产物与证据；**不要把代码或文档写进 `board/`**。

### 步骤 3 — 研究类任务的结构化报告

若任务实际是调研（`type: "research"` 或 objective 要求证据），按
[research.md](research.md) 输出 `research/<task_id>-<slug>.md`，不要在实现任务里夹带未结构化的
调研结论。实现的方案依据必须指向已发布的 `research.published` 报告。

### 步骤 4 — 小步执行并同步状态

- 每完成一个可验证的检查点，更新 `task.progress`（不要写流水账；30–60 分钟最多一条）：
  ```bash
  python scripts/publish_event.py emit --type task.progress --task T-101 \
    --summary "protocol draft done: 7/11 sections; claim flow verified by hand" \
    --details '{"done":7,"total":11,"next":"verification section"}' --json
  ```
- 重要方案变化先用 `update` 改任务并 emit `task.updated`，再继续执行。
- 事件速率受 `max_events_per_minute`(40) 限制，超限返回 `BUDGET_EXCEEDED`(exit 5)。

### 步骤 5 — 阻塞处理

阻塞不是失败，是"缺输入"：

```bash
python scripts/validate_task.py transition --task T-101 --to blocked \
  --reason "awaiting P-agent-swarm-3f9a2c decision D-002 on state format" --json
python scripts/publish_event.py emit --type task.blocked --task T-101 \
  --summary "blocked: D-002 undecided; need decision or default to JSON" \
  --evidence research/T-101-state-format.md --json
```

解除时 `transition --to ready`（依赖满足）或继续执行并 emit `task.unblocked`。阻塞期间要
`renew` 或 `release`，不能让租约空占。

### 步骤 6 — 交接（换人或换会话时强制）

```bash
python scripts/publish_event.py handoff --file /tmp/H-T-101.json --json
```

交接文件从 `<project>/templates/HANDOFF_TEMPLATE.json` 复制（skill 源
`../templates/project/handoffs/HANDOFF_TEMPLATE.json`；A11：模板只放 `<project>/templates/`）。
必含字段（`../schemas/handoff.schema.json`）：

| 字段 | 内容要求 |
|---|---|
| `completed_work` | 已完成项，逐条带路径；不写"做了一半"。 |
| `artifact_paths` | 真实存在的产物路径（与 `artifacts` 一致）。 |
| `verification` | `{status: passed|partial|failed, notes}`，说明验了什么、怎么验。 |
| `open_issues` | 未解决问题 + 复现线索。 |
| `risks` | 下一位执行者可能踩的坑。 |
| `recommended_next_steps` | 下一步动作及验收提示。 |
| `unverified_assumptions` | 对方**不得**直接假设成立的事项。 |
| `claim_fencing_token` | 当前 claim 的 fencing token。 |
| `to_agent` | 指定接收者或 `null`（广播给接管者）。 |

`publish_event.py handoff` 要求 `from_agent` 持有 live claim 且 fencing 匹配；交接后通常
`release --reason "handoff"`，让任务回到 `ready` 由下一位认领。编号口径（A7）：
`handoffs/<task_id>.<handoff_seq>.json` 的 `handoff_seq` 是**每任务**递增（从 1 开始），
`handoff_id`（`H-###`）是**项目级**单调计数，两者都在 `project` 锁内分配、文件 `O_EXCL` 创建。

### 步骤 7 — 提交真实交付

1. 计算产物 `sha256` 与字节数，写入交付 JSON（从 `<project>/templates/DELIVERY_TEMPLATE.json`
   复制，skill 源 `../templates/delivery/DELIVERY_TEMPLATE.json`；A11）：

```bash
python -c "import hashlib,sys;d=open(sys.argv[1],'rb').read();print(hashlib.sha256(d).hexdigest(),len(d))" artifacts/T-101-protocol.md
```

2. `tests[]` 记录实际执行的命令与退出码；测试输出落到 `tests/<task_id>-*.out` 并在
   `result_path` 引用。`implementation|testing|integration` 类型必须有 `exit_code == 0` 的测试条目。
3. 先静态检查再提交：

```bash
python scripts/validate_delivery.py check --file /tmp/DL-T-101.json --json
python scripts/validate_delivery.py submit --task T-101 --file /tmp/DL-T-101.json --json
```

`check` 任何 `checks.*` 为 false 都不算通过（`artifacts_exist`/`hashes_match`/`tests_passed`/
`acceptance_complete`）。`submit` 要求 `status` 为 `claimed|in_progress` 且 live claim 属于你。

**v1.11 交棒规则（强制）**：`submit` 成功即自动释放 claim（任务进 `review`、无 holder、容量槽释放），
验收者不必等你的租约。提交后立刻回任务市场领下一单；**不要原地轮询等待验收**。被拒后任务回
`ready`、无 holder，作者可重新 claim 返工，别人也可直接接手（旧版"被拒后仍占 30 分钟租约"会让
其他客户端一直等）。

### 步骤 8 — 幂等与外副作用

1. **写文件幂等**：重试前检查目标文件是否已存在且 hash 与预期一致；一致则跳过写入，仍要补事件。
2. **外部副作用**（部署、发消息、付款、删除数据、发布）：先检查 `policy.high_impact_actions`
   与 `approval.required`；执行前记录幂等键 `<task_id>:<action>:<target>` 到事件 `details`，并读
   历史事件确认未执行过。命中 `high_impact_actions` 的操作必须 `risk_level: "high"` 且已审批。
3. **接管后重试**：先读 `handoffs/` 与 `delivery/`，不重复已完成步骤；见 [recovery.md](recovery.md)。
4. 失败后重试必须有界：`failed → ready` 自动把 `retry.count` +1，`retry.count+1 > retry.max` 返回
   `RETRY_EXHAUSTED`(exit 5)；也可用 `update --file` 手工修正 `retry`（`0 <= count <= max`，
   `max >= 1`）。用尽 → `task.failed` + 拆任务/转交/上报。

### 步骤 9 — 本轮收尾

1. 产物落 `artifacts/`、测试证据落 `tests/`、交付落 `delivery/`。
2. 任务状态经 `submit` 进入 `review`（**claim 已自动释放**，见步骤 7；不得手改为 `completed`，
   见 [verification.md](verification.md)）。
3. `task.progress` 收尾事件写明剩余工作与风险。
4. 交付被 `verify` 置为 `verified` 后，按 [openviking-swarm.md](openviking-swarm.md) 步骤 4 写
   `experience/<task_id>-<slug>.md` 并更新 `research-index.md`——只写已验证的做法与证据路径，
   未通过验证的经验不写。
5. **Worker 向 coordinator 报告**（A18）：报告字段 = `agent_id/client/parent_agent`、实际
   `task_id`/`delivery_id`、`artifacts`(path+sha256+bytes)、`tests`(command+exit_code+result_path)、
   `acceptance` 证据、`known_limits`/`follow_ups`、`stop_reason`（assigned 模式另含
   `requested_task_id`/`task_assignment`）。coordinator 负责聚合并写 run summary；
   完整字段与聚合格式见 [worker-fanout.md](worker-fanout.md) 第 9 节。
6. 刷新任务市场，进入下一轮（见 [task-market.md](task-market.md) 第 4 步）。

## 5. 产物

| 产物 | 路径 | 要求 |
|---|---|---|
| 真实交付物 | `artifacts/**` | 相对项目路径、`/` 分隔、不得越出项目、不得含 `..` |
| 测试与证据 | `tests/**`、`artifacts/*-trace.txt` | 命令、退出码、原始输出可复现 |
| 交付记录 | `delivery/DL-###.json` | `../schemas/delivery.schema.json` 全字段 + `checks` |
| 交接记录 | `handoffs/<task_id>.<handoff_seq>.json` | `../schemas/handoff.schema.json` 全字段 |
| 任务结果 | `board/tasks/<task_id>.json:result` | 验收通过后由 verify 填充（`summary/artifacts/evidence/tests/known_limits/follow_ups/delivery_id/verified_by/verified_at`） |

**禁止**把交付物写进 `board/tasks/`、`board/events/`、`board/claims/`；board 只放状态。

## 6. 事件

| 事件 | 触发点 | `summary` 要点 |
|---|---|---|
| `task.claimed` | claim 成功 | task_id、lease、fencing |
| `task.updated` | `claim_task.py start`（`claimed → in_progress`）或范围/方案变化 | 状态迁移（from/to/reason）或字段变更 + 原因 |
| `task.progress` | 检查点 | 完成/剩余/风险，≤400 字符 |
| `task.blocked` / `task.unblocked` | 阻塞与解除 | 缺什么、谁提供、何时可继续 |
| `handoff.created` | 交接 | 已完成、未解决、推荐下一步 |
| `delivery.submitted` | 提交交付 | delivery_id、artifacts 数量、测试结果 |
| `task.failed` | 有界重试用尽/不可恢复 | 失败原因、已尝试、建议动作 |
| `error.reported` | 引擎/环境异常 | 错误码、命令、退出码、影响 |
| `budget.warning` / `budget.exceeded` | 成本失控 | 当前消耗、阈值、建议 |

## 7. 失败与阻塞处理

| 情况 | 动作 |
|---|---|
| `VERSION_CONFLICT`(3) | 重读任务/交付，重算补丁或 hash，重试；不要覆盖。 |
| `LEASE_LOST`(3) / `LEASE_EXPIRED`(3) | 立即停止写入；重新 `claim --takeover` 或写交接。 |
| `BUDGET_EXCEEDED`(5) | 并发满 → 释放一个任务；事件超限 → 降频；预算满 → 停止新增并上报（`create --force` 只能突破预算门）。 |
| `RETRY_EXHAUSTED`(5) | `failed → ready` 会把 `retry.count` +1，超过 `retry.max` 即耗尽 → 停止重试，拆小/转交/上报。 |
| `PERMISSION_DENIED`(5) | 高风险未审批 → `needs_approval` 流程；不要 `--allow-self-verify` 绕过验证门。 |
| 依赖产物有缺陷 | `task.blocked` + 证据；不要在自己的产物里绕过缺陷（会掩盖问题）。 |
| 测试失败无法快速修复 | 记录失败输出；`task.failed`（若重试预算用尽）或缩小子任务范围重交。 |
| 发现范围外必须改的文件 | `update` 扩 `outputs`（记录原因）或新建任务；绝不静默改共享文件。 |
| 客户端即将退出 | 写交接 + `release`；不要留下 live claim 空占租约。 |

## 8. 反模式

1. **未认领先开工**：直接改文件，与真正 claim 的 Agent 冲突。
2. **越界写 `outputs` 之外的文件**：悄悄改公共文件（`PROJECT.json`、别人的产物）。
3. **把产物写进 `board/`**：状态目录被污染，`lint` 报 artifact missing。
4. **只发进度事件不交产物**：口头完成，`delivery` 里没有真实 hash。
5. **无测试的 `implementation` 交付**：验证脚本直接判 `ACCEPTANCE_UNMET`。
6. **失败后无限重试**：不检查 `retry.count`，同一错误循环消耗预算。
7. **重复执行外部副作用**：接管后重新部署/重复付款，无可逆方案。
8. **交接写"差不多了"**：下一位执行者必须重新推理全部上下文。
9. **改验收条件来适配实现**：放松 `acceptance_criteria` 让验证通过。
10. **长租约占位**：客户端离线后任务被锁，其他人无法接手。

## 9. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；用同一条 `enter` 进入项目，未向用户索取项目名/路径/执行者。
- [ ] 开工前读了共享 OV `<goal_key>/experience/` 的同类经验（或记录降级），跨机复用则读共享盘 `research/`/`decisions/`。
- [ ] 已 `claim` 并记录 `fencing_token`，开工前用 `claim_task.py start` 进入 `in_progress`，租约按 `claim_renew_seconds` 续租（慢盘按 verify-share 推荐值）。
- [ ] 已读完任务契约、依赖交付、相关决策与研究结论。
- [ ] 写入路径全部在 `outputs` 白名单内；产物与测试证据都落在共享盘，其他机器可验证。
- [ ] 代码任务有分支/独立工作树与基线记录；关键检查点 emit `task.progress`，阻塞 emit `task.blocked`。
- [ ] 有交接时按 9 个必含字段写 `handoff.created`，fencing 匹配。
- [ ] `validate_delivery.py check` 全部 `checks` 为 true 后才 `submit`；交付 JSON 的 `sha256`/`bytes` 为重算值。
- [ ] 验证通过后按 [openviking-swarm.md](openviking-swarm.md) 写共享 OV experience（跨客户端可见；仍以共享盘证据为准）。
- [ ] 未手改任务状态为 `completed`；外部副作用有审批与幂等键。
- [ ] Worker 身份（`metadata.role=worker/parent_agent`）未被冒用；交付后已向 coordinator 报告，未自验、未规划。
