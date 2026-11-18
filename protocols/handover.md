# 让位与续接（handover / checkpoint）

> 目的：Agent 的算力是 LLM。被限流（429）或余额耗尽（402）时，**这个 Agent 会直接死掉**，
> 但它手里还攥着 `in_progress` 的任务和租约。没有进度记录，接手的人只能从零开始；
> 没有让位协议，任务就被死人的租约占着。
>
> 这一层保证两件事：**抛得出**（任务回到池子）和 **接得上**（接手者从 `next_step` 继续）。

## 1. 续租即检查点

- `claim_task.py renew --checkpoint-file <ckpt.json>`：一次 renew 同时延长租约 + 记录进度。
- 不带检查点的 renew **仍然成功**，但返回 `checkpoint_missing: true` 并累计计数：
  - 第 1、2 次：`task.progress` 事件带 `checkpoint_missing`；
  - 第 3 次（`max_checkpoint_misses`，默认 3）：`CHECKPOINT_REQUIRED`（退出 5），必须先补检查点。
- 项目开关：`policy.require_checkpoint`（新项目默认 true）。
- 节奏：`checkpoint.interval_seconds`（默认 600s）≤ 租约的 1/3，保证"人死了 10 分钟内被发现"。

## 2. 检查点（`board/checkpoints/<task_id>/<seq>.json`）

最小必填（缺一即 `CHECKPOINT_INCOMPLETE`）：

```
task_id  agent_id  seq  ts  done[]  remaining[]  next_step  workspace{path}
```

推荐字段（决定接手质量，不是决定合法性）：

| 字段 | 为什么 |
|---|---|
| `next_step` | 带文件:行，接手者第一件事就是从这里开始 |
| `do_not_redo` | 防止重复劳动（"repository 层已完整，不要重写"） |
| `workspace.branch` / `dirty_files` | 接手者必须先确认看到的是同一份工作区 |
| `files_touched[].sha256` | 可对账：文件没被我改过 |
| `context_handles.notes` | 指向含 `FAIL` 的 board note，避免重复踩坑 |
| `open_questions` | 需要人拍板的事，不要让它消失 |
| `attempt` | 第几次接手（由让位次数自动推导） |

`seq` 由脚本分配、严格递增；`sha256` 由写者负责填写，验证者可用它核对。

## 3. 让位（yield）

```bash
python scripts/handover.py yield --project P --task T --agent A \
  --reason rate_limited|quota_exhausted|model_error|inferred_stale|other \
  [--file ckpt.json] [--resume-after 600] [--force]
```

一次完成：写最终检查点（可选）→ 生成接手包 → `archive_claim(status=yielded)` →
任务 `ready`、`claim=null` → `task.yielded` 事件 →（看门狗时）`agent.fatigued`。

约束：

- **没有检查点不让位**（`HANDOVER_INCOMPLETE`）——"抛任务"不能等于"丢上下文"；
- 只有当前 holder 能让自己的任务让位（fencing 校验）；
- `yield` 只能从 `claimed`/`in_progress` 出发（`TASK_NOT_YIELDABLE`）。

## 4. 接手（take）

```bash
python scripts/handover.py take --project P --task T --agent B [--lease 1800]
```

- 任务在 `ready`（刚被让位）→ 走普通 `claim`；claim 仍被占（holder 死了）→ 走 `takeover`；
- 返回接手包：`resume_brief`（≤300 字）、`next_step`、`workspace`、`do_not_redo`、
  `open_questions`、`attempt`，并写 `task.resumed` 事件。

接手者契约：

1. 先看 `workspace.dirty_files`，确认自己看到的是同一份状态；
2. 从 `next_step` 开始，**不重跑** `done` 里已完成的事；
3. 领到任务后立刻写第一份检查点（`attempt = 前次 + 1`）；
4. `open_questions` 里的事若影响方向，先问，不要猜。

## 5. 看门狗（watchdog）

余额耗尽时 Agent 连脚本都跑不了，**必须由外部代抛**：

```bash
python scripts/swarm.py watchdog [--project P] [--dry-run] [--interval 60] [--once]
```

- 扫描所有活 claim，检查点年龄 > `checkpoint_stale_seconds`（默认 600s）→ 代其让位；
- 事件 `agent.fatigued`，`yielded_by=system:watchdog`，`reason=inferred_stale`；
- 安全条件：任务在 `claimed`/`in_progress`、无 `review`/待验交付、holder 未人为续租过。

协调者每轮 `enter --follow` 时也会做同样的检查，所以**不需要额外常驻进程**。

## 6. 防乒乓

| 情况 | 行为 |
|---|---|
| `rate_limited` + `--resume-after 600` | 记录 `resume_after`，原 Agent 窗口内可优先回抢（限流通常是暂时的） |
| `quota_exhausted` | 不给优先权（欠费不是几分钟能好） |
| 同一任务第 2 次让位 | `task.at_risk`，提示拆分或换环境 |
| 第 3 次让位 | `YIELD_LIMIT_REACHED`（退出 5）：先 `validate_task.py split` 或走审批 |
| 同一客户端 24h `fatigued` ≥3 | 面板标红 → 换模型 / 加配额 / 降并发 |

## 7. 不变量

| ID | 不变量 |
|---|---|
| I11 | 检查点单调：同任务 `seq` 严格递增，最新一份可解析 |
| I12 | 让位完整性：`task.yielded` ⇒ 接手包存在 ∧ 无 active claim ∧ 任务 `ready` |
| I13 | 接手可续：`task.resumed` ⇒ `attempt = 前次+1` ∧ `resume_brief` 非空 |
| I14 | 无人空等：曾让位的 `ready` 任务立即可见，不依赖原 agent 心跳 |
| I15 | 疲劳即清空：`agent.fatigued` 后该 agent 不持有任何 claim |

## 8. 配置

```json
"policy": {
  "require_checkpoint": true,
  "checkpoint_interval_seconds": 600,
  "checkpoint_stale_seconds": 600,
  "max_checkpoint_misses": 3,
  "max_yields_per_task": 2,
  "resume_brief_max_chars": 300
}
```

## 9. 不要做

- 不要用 `release` 代替 `yield`：release 是"我做不了/让位"，yield 是"我状态不行了但活要接着"，
  后者带接手包；
- 不要伪造 `attempt` 或跳过检查点换取"让位成功"；
- 不要在注入/交接文本里改 goal 文本（会让项目分裂）；
- 不要把检查点写成流水账：**下一个 Agent 只读一个文件就能开工**，这是唯一验收标准。
