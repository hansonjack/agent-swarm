# 验证与验收协议（verification）

> 适用对象：提交交付的执行者 + 任何承担验证职责的 Agent（含独立验证者）。
> 完成定义来自 CONTRACT §5/§7.7；任务市场与租约见 [task-market.md](task-market.md)；
> 跨机验证（共享盘 hash）见 [cross-machine.md](cross-machine.md)。

## 1. 何时触发

- 通过 `/agent-swarm <goal>` 的 `discover_project.py enter` 进入同一项目后，收到 `delivery.submitted`
  事件（验证者也走同一条入口，不另建项目）。**错峰入场是常态**：验证者可能数小时后才来，
  直接读共享盘上的交付记录即可。
- 收到 `delivery.submitted` 事件，任务进入 `review`。
- 作为独立验证者被指派 `type: "verification"` 任务。
- `risk_level: "high"` 或涉及 `policy.high_impact_actions` 的交付（必须非自我验证）。
- 项目准备宣布完成前，逐条核对 `goal.acceptance_criteria`。
- `validate_task.py lint` 报 `completed-without-verified-delivery` 时。

## 2. 前置读取

1. `board/tasks/<task_id>.json`：`acceptance_criteria`、`outputs`、`type`、`risk_level`、`status`、
   `claim`。
2. `delivery/<delivery_id>.json`：`artifacts`、`tests`、`acceptance`、`checks`、`known_limits`、
   `follow_ups`、`verified_by`。
3. `artifacts/**` 与 `tests/**`：真实文件、输出、退出码。
4. `PROJECT.json:policy`：`require_verification`、`require_independent_verification_for_high_risk`、
   `high_impact_actions`。
5. `PROJECT.json:goal.acceptance_criteria`（项目级验收，用于最终完成判定）。
6. `research/` 与 `decisions/`：交付声称的依据是否已发布、是否与决策一致。
7. `agents/<agent_id>.json`：验证者身份与能力。

## 3. 六个必过检查（全部通过才算验证成功）

CONTRACT §7.7 定义前五项，第六项来自 Agensh `board-service/verifier.py` 的证据质量门
（v1.1 起由 `validate_delivery.py check/submit/verify` 强制执行）：

| # | 检查 | 失败含义 |
|---|---|---|
| 1 | schema 合法；交付 `task_id`/`project_id` 与任务一致；`status: "submitted"` | 交付文档本身坏或张冠李戴 |
| 2 | `len(artifacts) >= 1`；每个路径是项目内真实文件、不越界、`sha256`+`bytes` 重算一致 | 产物不存在 / hash 对不上 = 伪造或已过期 |
| 3 | 任务 `type` ∈ `implementation|testing|integration` 时，`tests[]` 至少一条 `exit_code == 0` | 没有可复现的测试证据 |
| 4 | `acceptance[].criterion` 集合等于任务 `acceptance_criteria` 集合，且每条 `passed == true` | 验收覆盖不全或自我判定通过 |
| 5 | 高风险自验证门：`risk_level == "high"` 且 `verified_by == delivery.agent_id` 且 policy 要求独立验证 → 拒绝，除非 `--allow-self-verify` | 自己验自己 |
| 6 | **证据质量门**：每条 `acceptance[].evidence` 非空、不是占位词、不含模糊措辞，且带具体锚点（路径 / `#L` 行锚 / `::` 符号 / `sha256` / `exit_code` / 测试命令 / 带扩展名文件） | 证据是"TBD/未验证/应该可以"，无法复核 |

证据质量门的判定（`EVIDENCE_INVALID`，退出 2，**不写盘**）：

- 空证据，或精确占位词：`tbd/tba/todo/pending/n/a/na/none/null/nil/-/…/?/无/暂无/待补/待定`；
- 弱前缀（按词边界，`pendingness` 不算 `pending`）：`to be verified / will verify / not verified /
  unverified / should work / should pass / looks right / looks correct / seems to work` 等；
- 任意位置出现的模糊措辞：`应该可以 / 看起来 / 似乎 / 理论上 / 未验证 / 待验证`；
- 没有具体锚点（例如只写"我已经跑过测试，全部通过"）。

补充口径：
- `checks` 是**诊断字段**，false 永远不是通过；不得手工把 `checks` 改 true。
- `acceptance[].criterion` 必须与任务验收条件**逐字相同**，不是同义改写。
- `evidence` 指向真实可查位置（`artifacts/xxx.md#L10`、`tests/xxx.out`、
  `sha256:…`、`python -m unittest … (exit 0)`）。
- `known_limits`、`follow_ups` 为空也要显式写数组，不能省略。
- 证据门只校验**文本形态**，不替你跑命令；真实可复现仍以 `tests[]` 的 `exit_code` 与产物 hash 为准。

## 3.5 项目完成门（v1.2）

任务全部完成 ≠ 项目完成。置 `PROJECT.json.status=completed` 必须过脚本门（`discover_project.py
update --status completed`）：

1. **无未完成任务**：`proposed/ready/claimed/in_progress/review/blocked/failed/needs_approval`
   都算 open；要么完成，要么显式 `cancelled`/`superseded`。
2. **无活认领**：任何未过期且任务未终态的 claim 都会阻塞（先 `submit` 或 `release`）。
3. **无待验交付**：`status=submitted` 的交付必须先被 `verify` 或 `reject`。
4. 任一不满足 → `PROJECT_NOT_COMPLETE`（退出 2），`details.blockers/categories/counts` 列出所有阻塞；
   只有**用户明确要求提前收尾**时才允许 `--force --reason`（`project.completed` 事件记录 forced 与
   被跳过的 blockers）。
5. 通过后项目**只读**：任何客户端的 `claim/start/renew/takeover`、`task create/update/transition`、
   `delivery submit/verify/reject` 都返回 `PROJECT_COMPLETED`（退出 4）；`release/handoff/只读`仍可用。
6. 需要继续时由用户确认后 `update --status active --reason "..."` 重开（事件留痕）。

结束会话前先跑 `swarm.py session-guard --assert`：只有项目 completed/archived 才 `may_end=true`；
否则按 `next_actions` 继续（有活认领先收尾、有可领任务继续 follow、项目停滞则接管/上报）。

## 4. 步骤

### 步骤 1 — 提交者自检（提交前）

```bash
python scripts/validate_delivery.py check --file /tmp/DL-T-101.json --json
```

`check` 只做静态检查、不写状态；任何 false 都先修，不要带着 false 去 `submit`。
重算 hash：

```bash
python -c "import hashlib,sys;d=open(sys.argv[1],'rb').read();print(hashlib.sha256(d).hexdigest(),len(d))" artifacts/T-101-protocol.md
```

### 步骤 2 — 提交（执行者，持有 live claim）

```bash
python scripts/validate_delivery.py submit --task T-101 --file /tmp/DL-T-101.json --json
```

- 前提：`status` 为 `claimed|in_progress`（正常流程已由 `claim_task.py start` 置 `in_progress`），
  且 live claim 属于你（fencing 匹配）。
- 结果：分配 `DL-###`、填 `checks`、写 `delivery/<delivery_id>.json`、任务 → `review`、
  emit `delivery.submitted`。**v1.11 起同时自动释放你的 claim（handoff）**：任务进入无人持有的
  review，验收者/其他客户端可以立即 `verify`，不再等你 30 分钟的租约；你的容量槽同时释放。
- 提交后立刻去领下一个任务（见 [task-market.md](task-market.md)），**不要原地等验收**。
- **证据快照（策略 C）**：submit 会把产物字节冻结成不可变的内容寻址快照
  `artifacts/.blobs/<sha256>`，并在交付 artifact 里记录 `blob` 路径。验收对**快照**校验，
  免疫提交后其他 agent 的并行写入/竞争版本——不再需要时间戳取证分辨「哪个是权威版」。
  要改交付物就重新 claim、重新提交**新交付**；不要改已冻结的快照，也不要删别人的活文件。

### 步骤 3 — 验证者预演（干跑）

```bash
python scripts/validate_delivery.py verify --delivery DL-001 --by A-dsh-host02 --dry-run --json
```

`--dry-run` 执行同样检查但不写状态：全部通过 exit 0，否则 exit 2。先干跑，能在不动状态的情况下
暴露失败项。

验证身份口径（A5）：`--by AGENT` 是**验证责任身份**（写入 delivery 与 task result 的
`verified_by`）；省略 `--by` 时回退到 `--agent`（此时 `--agent` 必须提供）。`--agent` 只是本次
CLI 调用的执行身份，`--by` 才是"谁承担验证责任"——两者不要混用。

### 步骤 4 — 正式验证

```bash
python scripts/validate_delivery.py verify --delivery DL-001 --by A-dsh-host02 --json
```

**核对内容/行号时读 `blob` 快照**：交付 artifact 若带 `blob` 字段，验收者核对验收声明
（如「04:54=C-01」这类行号锚点）必须读 `blob` 指向的不可变快照，**不要读活路径**——活路径
可能已被并行 agent 写成竞争版本，读它会误判。哈希/字节校验已由脚本对快照自动完成。

通过时：交付 `status: "verified"` + `verified_at`/`verified_by`（取 `--by`，未给则取 `--agent`），
任务 → `completed`，`result` 填充（`summary/artifacts/evidence/tests/known_limits/follow_ups/
delivery_id/verified_by/verified_at`），emit `delivery.verified` + `task.completed`。

失败时：exit 2 `ACCEPTANCE_UNMET`，任务 → **`ready`（无 holder）**，旧 claim 归档、容量槽释放，
emit `delivery.rejected` + `task.released`。**v1.11 起被拒交付不保留原认领**：作者若还活跃可立即
重新 claim 返工，其他人也可以直接认领——不再出现「作者沉默、30 分钟租约卡住其他客户端」。
失败项必须写清是哪一条检查、哪个文件、期望 vs 实际；不要只说"验收不通过"。

### 步骤 5 — 显式拒绝（不进入自动 verify 时）

```bash
python scripts/validate_delivery.py reject --task T-101 --reason "artifact hash mismatch on protocols/task-market.md" --json
```

交付 → `rejected`，任务 → **`ready`（无 holder）**，emit `delivery.rejected`（必要时 `task.released`）。
拒绝理由必须可执行（指出要改什么）。

### 步骤 6 — 失败后决策：返工 / 拆分 / 改方案

按失败类型选择（必须留证据）：

| 失败类型 | 决策 |
|---|---|
| 产物缺文件/hash 不符 | 返工：修正产物 → 重新 `check` + `submit` 新交付。 |
| 验收条件本身不可判定 | 用 `update` 修正 `acceptance_criteria` 并 emit `task.updated`（需说明原因），再重验。 |
| 交付范围过大导致多次失败 | 拆任务：新建子任务，原任务缩为集成/汇总，`dependencies` 指向子任务。 |
| 方案不成立 | 记录失败证据，开新研究/决策；原任务 `failed` 或 `superseded`。 |
| 依赖产物问题 | `task.blocked` 指向依赖任务，不要在自身交付里绕过。 |

**禁止**通过把任务状态直接改成 `completed` 绕过验收：状态机只允许 `review -> completed`
经 `verify` 路径；`validate_task.py lint` 会报 `completed-without-verified-delivery`，
且 `completed` 必须有 `result.verified_by` 与 `status: "verified"` 的交付。

### 步骤 7 — 高风险任务的审批与独立验证

1. `risk_level: "high"` 且 `policy.require_verification`：任务必须先经 `needs_approval`，
   审批后由 `validate_task.py transition --task T-110 --to ready --approve --approved-by "user:alice" --json`
   记录 `approval.approved_by/approved_at`，emit `task.approved`。
2. 验证必须由**非交付者**执行（`--by` 填另一个 agent_id，省略时回退 `--agent`；自验证门比较的是
   `verified_by` 与 `delivery.agent_id`（提交者），不是 `--agent`）。`policy.require_independent_verification_for_high_risk`
   为 true 时自验证直接 `PERMISSION_DENIED`(exit 5)。
3. `--allow-self-verify` 只用于明确记录过的例外（例如唯一可用验证者且用户已批准），并在
   `delivery.notes` 与事件里写明依据；否则不得使用。
4. 独立验证任务的 `dedup.relation` 为 `independent_verification`，证据路径必须独立
   （见 [deduplication.md](deduplication.md) 第 5 节）。

### 步骤 7b — Worker 交付的验证者优先级（A18）

worker 的交付（`agents/<agent_id>.json` 的 `metadata.role=worker`）按以下顺序选验证者：

1. **其他客户端的 agent**（独立性最好）；
2. **同客户端的另一个 worker**（不同 agent、独立上下文）；
3. **coordinator**（最后选择；coordinator 自己的交付则优先用 1/2）。

Worker **永不自验**自己的任务；`risk_level: "high"` 时仍按步骤 7 的审批与独立验证门执行。
`verified_by` 必须是实际承担验证责任的 agent（不是被验 worker）；完整编排见
[worker-fanout.md](worker-fanout.md) 第 8 节。

### 步骤 8 — 项目级完成判定

项目完成 ≠ 所有任务 `completed`。逐条核对 `GOAL.md`：

1. `goal.acceptance_criteria` 每条都有通过验证的证据（指向 `delivery/<id>.json` 或产物）。
2. 关键交付物存在且 `delivery.status == "verified"`。
3. 无未解决的关键阻塞（`task.blocked` 只剩可选/低优先级任务）。
4. 风险、限制、未完成事项已写入 `known_limits`/`follow_ups`/决策。
5. 交付索引与运行说明已生成（`README.md` / `artifacts/` 索引）。

全部满足后才把项目置完成（`discover_project.py update --status completed` 会 emit
`project.completed`）：

```bash
python scripts/discover_project.py update --project P-agent-swarm-3f9a2c \
  --status completed --expect-version 7 --reason "all goal acceptance criteria verified" --json
```

否则继续执行合适的任务并说明阻塞。完成判定同时落一份 `decisions/D-###.json`（引用的验收证据
清单），避免"口头宣布完成"；`--expect-version` 不匹配 → `VERSION_CONFLICT`(exit 3)，重读后重试。

## 5. 产物

| 产物 | 路径 | 必含 |
|---|---|---|
| 交付记录 | `delivery/<delivery_id>.json` | `artifacts`（path/sha256/bytes）、`tests`、`acceptance`、`checks`、`known_limits`、`follow_ups`、`verified_at`、`verified_by` |
| 任务结果 | `board/tasks/<task_id>.json:result` | 由 `verify` 填充；含 `delivery_id`、`verified_by`、`verified_at`、真实 artifacts |
| 项目完成证据 | `decisions/D-###.json` + `artifacts/` | 验收条件 → 证据的映射清单 |
| 事件 | `board/events/<日期>.jsonl` | `delivery.*`、`task.completed`、`task.approved` |

结构对齐 `../schemas/delivery.schema.json`、`../schemas/task.schema.json`。

## 6. 事件

| 事件 | 触发点 | `summary` 要点 |
|---|---|---|
| `delivery.submitted` | `submit` | delivery_id、artifacts 数、测试命令与结果 |
| `delivery.verified` | `verify` 通过 | 验证者、检查项、产物 hash 一致 |
| `delivery.rejected` | verify 失败 / `reject` | 失败检查项、具体文件、期望 vs 实际 |
| `task.completed` | verify 通过 | task_id、delivery_id、验收条件覆盖数 |
| `task.failed` | 返工不可行 | 失败原因、已尝试、建议拆分/转交 |
| `task.approved` / `task.rejected` | 高风险审批 | 审批人、依据、影响任务 |
| `project.completed` | `discover_project.py update --status completed` | 通过的项目级验收条件与证据索引 |

## 7. 失败与阻塞处理

| 情况 | 动作 |
|---|---|
| `ACCEPTANCE_UNMET`(2) | 逐项定位失败检查；返工后重交新交付，旧交付保留为 `rejected`。 |
| `VERIFY_ROUNDS_EXHAUSTED`(5) | 该任务被拒交付已达 `defaults.max_verify_rounds`（默认 3）轮：**不要再交下一次**。升级人工：`validate_task.py transition --to needs_approval --reason "verify rounds exhausted"` → `approval.py ask`；或确认无需处理用 `claim_task.py drop`、无法挽回用 `transition --to cancelled`。最后一轮 submit 时蜂群会收到 `budget.warning`（kind=verify_rounds）。 |
| `PERMISSION_DENIED`(5) | 高风险自验证被拒 → 找独立验证者；未审批 → 走 `--approve --approved-by` 流程。 |
| artifact 越界/绝对路径/`..` | 移到项目内相对路径重提；不得放宽校验。 |
| 交付 `task_id` 不匹配 | 用正确任务重写交付 JSON；不要改任务去迎合交付。 |
| `VERSION_CONFLICT`(3) | 重读任务与交付后重试；期间任务状态可能已被他人改变。 |
| `checks` 一直 false 但看不出原因 | 用 `--dry-run` + 失败事件定位；必要时 `error.reported` 附完整命令与 stdout。 |
| 验证者与交付者对证据理解不一致 | 比较证据等级与可复现性；仍不收敛则写决策提案 + 独立复核任务。 |

## 8. 反模式

1. **手工把任务状态改成 `completed`**：绕过状态机与验收，`lint` 必报。
2. **`checks` 手填 true**：诊断字段造假，验证脚本会重算并覆盖/判失败。
3. **同义改写验收条件**：`acceptance[].criterion` 与任务条件不一致，检查 4 直接失败。
4. **提交后修改产物**：hash 失配，交付永久失效。
5. **自验高风险任务**：自己写自己验，`PERMISSION_DENIED`，且实际风险未降。
6. **无测试的 `implementation` 交付**：检查 3 不通过。
7. **验收失败只说"不通过"**：没有指向文件与检查项的失败证据，返工无法进行。
8. **在交付里隐藏已知限制**：`known_limits` 空着，后续 Agent 踩坑。
9. **通过 `--allow-self-verify` 常态化绕过**：独立验证门形同虚设。

## 9. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；用同一条 `enter` 进入同一项目（`goal_key` 一致），验证对象来自共享盘 board。
- [ ] 交付前已 `check`，四项 `checks` 全为 true，`sha256`/`bytes` 是从共享盘产物重算的值。
- [ ] `acceptance` 与任务 `acceptance_criteria` 逐字一致且全部 `passed: true`。
- [ ] `implementation|testing|integration` 交付含 `exit_code == 0` 的测试条目与可复现命令。
- [ ] 验证由非交付者执行（`verified_by` 取 `--by`，回退 `--agent`，与 `delivery.agent_id` 区分）；高风险任务已审批且未自验（或例外有书面依据）。
- [ ] Worker 交付按"其他 client 的 agent → 同 client 其他 worker → coordinator"顺序选验证者；worker 未自验（A18）。
- [ ] 先用 `--dry-run` 预演，再正式 `verify`；失败项记录了文件与期望/实际。
- [ ] 失败后已选择返工/拆分/改方案，留证据，未直接改状态绕过。
- [ ] 任务 `completed` 由 `verify` 产生，`result.verified_by` 与 verified delivery 同时存在。
- [ ] 项目完成判定逐条核对 `goal.acceptance_criteria` 并落决策记录。
