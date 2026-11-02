# 任务原子性与拆分协议（atomicity）

> 适用：规划者发任务、Agent 领取任务、拆分任务。核心三句话：
> **任务必须是原子的**；**原子任务必须由唯一 Agent 原子领取**；**大任务先拆再发，不要自己全做完**。
> 命令从 skill 根目录执行：`python scripts/validate_task.py ...`、`python scripts/claim_task.py ...`。

## 1. 为什么（真实事故）

P003 视频项目里，规划者把「人工检查门」「Spreado 发布」都建成 `needs_approval` 任务，但它们
**不可被 claim**（`open_claims=0`），于是 ZCode / DSH / WorkBuddy 三个客户端都能各自把「是否批准
发布」抛给用户——用户被同一件事重复询问。根因不是消息没串行，而是：

1. 任务原子性没有被判定：一个任务里混了「检查 + 发布」这类多步骤工作；
2. 人工审核/发布这类**独立任务没有单一 owner**：谁都能碰，谁都不负责；
3. 领任务的人倾向于自己把大任务全做完，而不是拆成更小的可领取任务。

## 2. 什么算原子任务

一个原子任务 = **一个可独立认领、执行、验证、交接的工作包**，满足：

| 维度 | 要求 |
|---|---|
| 目标 | 单一动作/单一产物（发布视频、人工检查、生成分镜……），不堆多阶段 |
| 验收 | `acceptance_criteria` ≤ 6 条，且每条可复核（不接受占位词） |
| 产物 | `outputs` ≤ 4 个 |
| 成本 | `estimated_cost` ≤ 8 |
| 描述 | `objective` ≤ 400 字，不含链式措辞（然后/并且/以及/同时/接着/再发布/and then/then ;） |

`validate_task.py create/update` 会跑 `task_atomicity_problems`，不满足 → `NON_ATOMIC_TASK`
（退出 2）。只有在**用户/协调者明确要求**且给出理由时才允许
`--allow-non-atomic --reason "..."`（写进 notes 与事件，审计可见）。`validate_task.py lint`
会对存量非原子任务给 warning。

## 3. 发任务与拆任务

- 规划者建任务时就按原子粒度建；不要把「检查 + 发布 + 归档」塞进一个任务。
- Agent 领到任务后发现它偏大/步骤独立：**先拆再干**：

```bash
# 调用者必须已 claim 父任务（原子归属）
python scripts/claim_task.py claim --project <P> --task T-010 --agent <A> --client <client> --json
python scripts/validate_task.py split --project <P> --task T-010 --file children.json --agent <A> --json
```

`children.json` 是任务草稿数组（每个子任务都过原子性/ schema/去重校验）；`split` 会：
创建子任务（`parent_task_id=T-010`、继承父依赖、各自 `T-###`）、把父任务置 `blocked`
（notes 记录 split into T-0xx）、释放父 claim、发 `task.created` 事件。之后按正常流程领取子任务。

- 子任务要尽量可并行：没有真实先后依赖就不要互相加依赖。
- 拆完后告诉协调者/其他客户端（`publish_event.py emit --type task.progress` 或 board note）。

## 4. 原子领取与人工审核/发布任务

- **任何任务都必须先 claim 再动手**；claim 是唯一执行权（lease + fencing）。
- v1.5 起 `needs_approval` 任务也可以被 claim（状态保持 `needs_approval`）：**人工审核、发布审批
  这类 gate 任务由 claim 者独占负责**——只有 claim holder 能向用户提问、记录答复、推进任务。
- 流程（以人工检查 + 发布为例，两个独立任务）：

```text
T-007 人工检查门（needs_approval，独立任务）
  claim(T-007) -> approval.py ask（可 --also 合并 T-008）-> 用户答复 -> answer
  -> T-007 变 ready -> 继续做检查/记录证据 -> submit/verify -> completed
T-008 发布（needs_approval，依赖 T-007）
  T-008 同样先 claim；被 --also 合并批准过则直接 ready；执行发布 -> submit/verify
```

- 没 claim 就 `approval.py ask` → `CLAIM_REQUIRED`；任务已被别人 claim → `CLAIM_TAKEN`。
  于是同一时刻只有一个 Agent 能问用户，其他客户端看到 `approvals.active` / `pending_approvals`
  里的 `claimed_by` 就知道等待。

## 5. 硬规则

1. 发任务前先问：这是**一个**可独立验收的工作包吗？不是就拆。
2. 领任务后先看原子性；`claim_task.py start` 对非原子任务返回 `TASK_NOT_ATOMIC`，先 `split`。
3. 人工审核、发布、部署、付款等 gate 动作各自是独立任务，必须 claim 后独占处理。
4. 不要"自己全做完"：发现多步骤就 `split` 后发布子任务，让蜂群并行。
5. 不要把 `--allow-non-atomic` 当默认：它是用户明确要求的例外，必须写 reason。

## 6. 检查清单

- [ ] 每个任务的 acceptance_criteria ≤6、outputs ≤4、cost ≤8、objective 单动作。
- [ ] 人工审核/发布是独立任务，且已被某个 Agent claim（`claim_task.py status`）。
- [ ] 领到的大任务已 split；父任务 `blocked` 且 claim 已释放。
- [ ] 非原子覆盖有 `--reason`，能在 notes/事件里查到。
- [ ] 问用户前确认自己是该审批任务的 claim holder（`approval.py ask` 会校验）。
