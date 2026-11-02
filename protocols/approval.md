# 人工审批门协议（approval）

> 适用：所有高风险动作（发布/付款/改价/退款/删除关键数据/部署）与 `risk_level: "high"` 任务。
> 核心：**同一项目同一时刻只允许一个"待用户答复"的问题**；同一链路的多个审批**合并成一次提问**；
> 提问、答复、取消都必须落盘且幂等。命令从 skill 根目录执行：`python scripts/approval.py ...`。

## 1. 为什么需要它（真实事故）

项目里 `T-007`（人工检查门）和 `T-008`（Spreado 发布审批）都是 `needs_approval`。ZCode CLI、
DSH Web、WorkBuddy 三个客户端各自把"是否批准发布"抛给用户 → 用户看到同一件事被重复询问。
根因：`needs_approval` 只是任务状态，没有"谁在问、问的是哪些任务、用户答过没有"的共享记录，
任何 Agent 都可以各自开一个用户对话。

## 2. 数据

```text
<home>/projects/<P>/approvals/T-007.json    # 文件名=主任务；approval_id = AP-T-007
```

字段（`schemas/approval.schema.json`）：

| 字段 | 含义 |
|---|---|
| `approval_id` | `AP-<主 task_id>` |
| `tasks` | 本次问题覆盖的任务列表（主任务在前；用 `--also` 合并） |
| `requester_agent` / `client` | 谁在问用户（单点持有者） |
| `asked_at` / `expires_at` | 提问时间与过期时间（默认 TTL 1800s） |
| `status` | `asked` / `approved` / `rejected` / `cancelled` / `expired` |
| `summary` | 给用户看的问题摘要（一段话，包含要看什么、批准后会发生什么） |
| `decision` / `answered_by` / `answered_by_agent` / `answered_at` / `note` | 用户答复与记录 |

## 3. 命令

> v1.5：审批任务（`needs_approval`）本身是可 claim 的独立任务。**先 claim，再 ask**；
> claim 者独占提问权，其他客户端只等待。没 claim 的 ask → `CLAIM_REQUIRED`；别人持有 →
> `CLAIM_TAKEN`。这样人工审核/发布永远只有一个 owner。

```bash
# ⓪ 先原子领取审批任务（人工审核、发布各是独立任务）
python scripts/claim_task.py claim --project <P> --task T-007 --agent <A> --client <client> --json

# ① 提问登记（同链路多个待批任务用 --also 合并；必须持有 batch 内每个任务的 claim）
python scripts/approval.py ask --project <P> --task T-007 --also T-008 \
  --agent <A> --summary "P003 成片完成并通过独立 QC；批准后按文档用 Spreado 发布到抖音（含 AI 声明）。是否批准？" \
  --ttl 1800 --json

# ② 看当前审批状态（任何 Agent 都可读；pending 里带 claimed_by/claim_live）
python scripts/approval.py status --project <P> --json

# ③ 用户答复后记录（approve=批量 ready，reject=批量 cancelled；answer 要求仍是 claim holder）
python scripts/approval.py answer --project <P> --task T-007 \
  --decision approve --agent <A> --by "user:jack" --note "同意发布" --json

# ④ 用户不答/要改方向：撤回问题（释放单点，别的任务才能提问）
python scripts/approval.py cancel --project <P> --task T-007 --agent <A> --reason "用户要求先改片" --json
```

语义：

- `ask`：主任务与 `--also` 任务都必须是 `needs_approval`，且调用者必须持有 **每个任务** 的
  live claim（审批任务 owner）；缺 claim → exit 3 `CLAIM_REQUIRED`，被别人持有 → exit 3
  `CLAIM_TAKEN`。同一任务已有未过期 `asked` → **幂等**返回同一记录（`deduplicated: true`，
  `must_prompt_user: false`）；项目已有**别的**未过期 `asked` → exit 3 `APPROVAL_PENDING`
  （details 给 holder），**此时绝对不要再问用户**，等它被答复/过期。
- `answer`：requester 落盘；用户在其他客户端答复时用 `--relay`（记录 `answered_by_agent` 与
  `answered_by`）。非 `--relay` 且调用者已失去 claim（过期/释放/被接管）→ exit 3 `LEASE_LOST`，
  先 reclaim 再答。重复答复 → exit 3 `APPROVAL_ALREADY_ANSWERED`。
  `approve` 会给 `tasks` 里每个任务写 `approval.approved_by/approved_at` 并推进 `ready`；
  `reject` 把任务置 `cancelled`。事件：`task.approved` / `task.rejected`。
- `cancel`：仅 requester，把 `asked` 置 `cancelled`（任务仍 `needs_approval`）。
- 过期：`asked` 且 `expires_at` 已过视为 expired，其他任务可以重新 `ask`（不要用过期记录冒充待答）；
  对已过期的记录再 `answer` → `APPROVAL_EXPIRED`（exit 3），需要重新 `ask`。
- 找不到记录：对从未 `ask` 的任务 `answer` → `APPROVAL_NOT_FOUND`（exit 4）；`ask` 不存在的任务 →
  `TASK_NOT_FOUND`（exit 4）。
- `validate_task.py transition --to ready --approve --approved-by` 旧路径仍兼容；但若该任务存在
  **未答复的 asked approval**，会被 `APPROVAL_PENDING` 拦住——必须先走 `approval.py answer`。

## 4. Agent 纪律（硬规则）

1. **先 ask 再问用户**：任何 Agent 在把审批问题抛给用户之前，必须先 `approval.py ask`；
   失败（APPROVAL_PENDING）就**闭嘴等待**，不重复提问。
2. **一次一问**：同一项目只能有一个待答问题。你手上的多个待批任务用 `--also` 合并进同一条问题；
   不要为每个任务分别问用户。
3. **用户答复只由 requester 落盘**：如果用户在别的客户端回答，用 `--relay` 并如实记录；
   其他 Agent 不得替用户"猜"答复。
4. **答复后立刻推进**：`answer --decision approve` 会自动把任务置 ready（不会替你完成工作）；
   接下来按正常循环认领/执行，高风险动作仍按 `needs_approval` + policy 执行。
5. **不要把审批问题当作普通聊天**：问题里写清「看什么、批准后发生什么、拒绝会怎样」三件事。
6. **问题纪律（v1.10）**：`--summary` 必须是**单一可回答问题**（以 `？/?` 收尾或"是否/能否/
   approve?"句式）且 ≤100 词（CJK 逐字计数，`swarmlib.word_count`）。陈述句、一句多问、
   超长汇报一律 `APPROVAL_SUMMARY_INVALID`(2)——问题要能到达人，而不是淹没在报告里。
   来源：dsh-superagent「一次一个具体问题 + 回复词数硬上限」，见
   [../reference/dsh-superagent-mapping.md](../reference/dsh-superagent-mapping.md)。

## 5. 与其它机制的关系

| 机制 | 关系 |
|---|---|
| `board/tasks` 的 `status=needs_approval` | 任务状态；approval 记录是"用户答复"的凭证 |
| `approval.py` | **唯一**的用户审批单点与凭证（exit 0/2/3/4：2 用法/状态不符，3 冲突/已答/过期，4 未找到） |
| `swarm.py session-guard` | 输出 `pending_approvals` 与"不要重复问/该由谁问"的 next_actions |
| `discover_project.py enter` | 返回 `approvals.active/pending`；有 active 时 nudge 提示不要重复问 |
| `validate_delivery.py` | 高风险任务仍要求独立验证；approval 不替代验证 |

## 6. 检查清单

- [ ] 问用户之前跑过 `approval.py ask`（合并了同链路的所有待批任务）。
- [ ] 返回 `APPROVAL_PENDING` 时没有继续追问用户，而是等待/交给 holder。
- [ ] 用户答复后 `answer` 一次成功；重复调用幂等报错，不改状态。
- [ ] 批准后任务变成 `ready`，再按任务市场正常认领；不跳过验收/高风险独立验证。
- [ ] 拒绝/取消后，记录 `cancelled`，并把"用户要求改什么"写进任务 notes 或事件。
