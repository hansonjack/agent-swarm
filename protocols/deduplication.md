# 去重协议（deduplication）

> 适用对象：创建任务、认领任务、拆分计划、把研究结论转成实现任务的 Agent。
> 目标：既不重复劳动，也不把有价值的并行工作（尤其独立验证）错误合并。
> OV 侧研究索引/经验作为**本机**额外线索（local-only），见 [openviking-swarm.md](openviking-swarm.md)；
> 跨机重复以共享盘 `board/tasks/`、`research/`、`delivery/` 为准。
> 项目级重复（同一目标被建成两个项目）见 A17.2/A17.5 与 [cross-machine.md](cross-machine.md)。

## 1. 何时触发

- 通过 `/agent-swarm <goal>` 的 `discover_project.py enter` 进入项目后，准备创建或认领任务时。
- `enter` 返回 `matched_by=goal_similarity`（说明目标被相似匹配到既有项目）或看到多个相似项目时。
- 调用 `validate_task.py create` 之前（**强制**）。
- 认领任务之前：确认没有另一个任务/Agent 已在做同一件事（**强制**）。
- 收到 `task.created` 事件，内容是相似工作时。
- 研究结论要转成实现任务时（避免同一实现被两个任务各写一遍）。
- 两个项目/两个 Agent 的研究结论冲突，准备新建复核任务时。

## 2. 前置读取

1. `board/tasks/*.json`：全部任务（重点：`status` 不在 `completed|cancelled|superseded` 的任务，
   以及已完成任务的 `outputs` 与 `result.artifacts`）。
2. `PROJECT.json:goal`、`GOAL.md`：判断"目标范围"是否一致，而不只是文字相似。
3. `research/`、`decisions/`、`delivery/` 目录：已有证据与验收成果。
4. 本机 OpenViking `<goal_key>/research-index.md` 与 `experience/`（A16.4 local-only）：同一问题
   本机是否已有结论/经验；命中且仍适用 → 优先复用（见 [openviking-swarm.md](openviking-swarm.md) 步骤 2）。
   它只是本机线索，跨机重复仍以共享盘任务/报告为准。
5. `board/events/<日期>.jsonl`：`task.created`/`task.superseded`/`task.completed` 历史。
6. `board/pheromone/*.json`：`knowledge_reuse` 表示已有可复用成果。
7. `swarm.config.json:defaults.dedup_similarity_threshold`（默认 `0.6`）、
   `defaults.goal_similarity_threshold`（默认 `0.92`）、`defaults.plan_lease_seconds`（默认 900）。

> **A17 两级重复**：
> 1. 项目级：先看 `enter` 的 `matched_by`（`deterministic|goal_similarity`）；`goal_similarity`
>    表示已 join 既有项目，**不得另建**。怀疑重复时跑 `swarm.py duplicates --json`
>    看 `groups`/`suggested_canonical`（只读建议）。
> 2. 任务级：本文件的三步法。
> 相似目标保护不等于规划租约：即使 A17.2 把两个人 join 到同一项目，空项目仍只有一个
> `planning.owner`（A17.3）；非 owner 不得建首任务。

## 3. 步骤：三步法

### 第一步 — 候选检索

从三个维度找候选：目标语义、输入、输出/交付物。

```bash
python scripts/validate_task.py list --json
python scripts/validate_task.py list --ready-only --json
python scripts/validate_task.py show --task T-097 --json
```

判定候选集：状态不在 `completed|cancelled|superseded` 的任务 ∪ 已验收交付涉及的产物路径 ∪
本机 OV `research-index.md`/`experience/` 中同问题的条目（只作本机线索，不是 board 任务）。
优先比较 `objective`、`inputs`、`outputs`、`acceptance_criteria` 四个字段，而不是 `title`。

### 第二步 — 比较实际工作范围

对每个候选，逐项回答"是否相同"：

| 维度 | 相同判据 |
|---|---|
| 目标 | `objective` 描述同一个可观察结果（不是同主题） |
| 输入 | `inputs` 指向同一批证据/文件/接口 |
| 输出 | `outputs` 交集非空，或交付物是同一产物的不同版本 |
| 验收 | `acceptance_criteria` 可互相替换（满足一方即满足另一方） |

语义相似但交付物不同 → 不要合并（例如"调研 X"与"实现 X 客户端"）。

客观相似度（脚本口径，CONTRACT §7.4）：

```text
similarity = 0.6 * SequenceMatcher(normalized(title + " | " + objective)) + 0.4 * jaccard(outputs)
cap 1.0
```

- `>= dedup_similarity_threshold`(0.6) → 进入第三步处理。
- `< 阈值` → 仍要人工看一眼 `outputs` 是否冲突；相似度只是触发器，不是裁决。

### 第三步 — 明确处理动作

| 关系 `relation` | 判定 | 动作 |
|---|---|---|
| `duplicate_of` | 同一目标 + 同一输出 | 复用已有任务：直接认领/补充它，**不创建**新任务；若新提案已创建，`transition --to cancelled` 或 `superseded`。 |
| `partial_overlap` | 同一目标、不同输出（范围重叠） | 缩小新任务范围，改 `outputs`/`acceptance_criteria`；或把它并入原任务 `notes`。 |
| `related` | 标题/主题相近、工作范围不同 | 允许创建，`dedup.relation: "related"` + `related_tasks` 记录关系。 |
| `independent_verification` | 明确要独立复核已有结论 | 允许创建，`type: "verification"`，必须声明独立目的与不同证据路径。 |
| `none` | 无候选达到阈值 | 正常创建，`dedup` 可省略或写 `similarity` 记录。 |

`dedup` 对象（`../schemas/task.schema.json` 内定义）：

```json
{
  "relation": "partial_overlap",
  "related_tasks": ["T-097"],
  "similarity": 0.72,
  "checked_at": "2026-10-30T03:00:00Z"
}
```

`relation` 枚举固定为 `none|duplicate_of|partial_overlap|related|independent_verification`，
不得自造。

## 4. 三种去重模式

`validate_task.py create --dedup-mode`：

| 模式 | 行为 | 适用 |
|---|---|---|
| `strict`（推荐默认） | 命中重复 → `DUPLICATE_TASK`（exit 3），`details` 带候选任务 | 常规计划、实现任务、文档任务 |
| `warn` | 允许创建，写入 `dedup` 对象并告警 | 范围确实不同但相似度高；需要保留提案 |
| `off` | 完全跳过去重 | 独立验证、灾后重建、明确要求不复用（须在 `notes` 写理由） |

```bash
python scripts/validate_task.py create --file /tmp/T-110.json --dedup-mode strict --json
```

`create` 之后若发现判断错误：不要直接删任务文件；用
`python scripts/validate_task.py transition --task T-110 --to superseded --reason "duplicate of T-097" --json`
保留可追溯记录。

## 5. 独立验证任务（唯一允许的高相似度任务）

允许两个任务高度相似，前提是**新任务承担验证目的且证据路径不同**：

1. `type` 必须是 `verification`（或 `research` 且 objective 明写复核）。
2. `dedup.relation` 必须是 `independent_verification`，`related_tasks` 指向被验证任务。
3. `acceptance_criteria` 必须包含"独立取得证据，不得仅复述原结论"这类可判定条目。
4. Wording 含 `verify|independent|复核|独立验证` 时脚本会判为独立验证而非重复（CONTRACT §7.4），
   但不能只靠关键词：objective 要写清独立路径（官方文档 / 源码 / 最小可复现测试）。
5. 不得复用原任务的产物作为自身证据；可以引用它作对照，但必须有自己的原始输出。

## 6. 创建与认领都要去重

- **创建时**：上面的三步法 + `--dedup-mode strict`。
- **认领时**：
  1. `claim_task.py status --task T-XXX` 看是否已有 live claim；
  2. `validate_task.py list` 看是否已有另一个任务在做同一工作（尤其 `claimed|in_progress`）；
  3. 读目标任务的 `dedup` 字段：若它是 `duplicate_of` 且原任务仍活跃，放弃认领；
  4. 认领后立刻在执行范围内确认 `outputs` 未被其他 live claim 覆盖；冲突则 `release` 并上报。

理由：任务创建后可能被修改、拆分或新增依赖，创建时的去重结论会过期。**认领是最后一道闸**。

## 7. 产物

| 产物 | 位置 | 必含 |
|---|---|---|
| 任务 `dedup` 字段 | `board/tasks/<task_id>.json` | `relation`、`related_tasks`、`similarity`、`checked_at` |
| 任务说明 | 同一文件 `notes` | 为何不复用、缩小了哪些范围、为何开独立验证 |
| 决策记录 | `decisions/D-###.json` | 合并/拆分/取代有争议时的证据与受影响任务 |
| 事件 | `board/events/<日期>.jsonl` | `task.created`（含 dedup 结论）、`task.superseded`、`task.cancelled` |

`decisions` 用 `<project>/templates/DECISION_TEMPLATE.json`（skill 源
`../templates/project/decisions/DECISION_TEMPLATE.json`；A11）：
`options` ≥1，`evidence` 指向 `research/` 或任务 JSON，`affected_tasks` 列全。

## 8. 事件

| 事件 | 触发点 | `summary` 要点 |
|---|---|---|
| `task.created` | 创建 | task_id、relation、related_tasks、similarity |
| `task.updated` | 因去重改范围 | 改了哪些 `outputs`/`acceptance_criteria`、原因 |
| `task.superseded` | 新任务取代旧任务 | 新/旧 task_id、取代理由、未完成工作去向 |
| `task.cancelled` | 关闭重复提案 | duplicate_of 指向、已投入成本 |
| `decision.recorded` | 合并/拆分裁决 | decision_id、结论、受影响任务 |
| `pheromone.adjusted` | 沉淀知识复用 | `knowledge_reuse` + 证据 |

## 9. 失败与阻塞处理

| 情况 | 动作 |
|---|---|
| `DUPLICATE_TASK`(exit 3) | 读 `details.candidates`：能并入原任务就认领原任务；不能则改范围后 `--dedup-mode warn` 重试并写 `notes`。 |
| 无法判断是否重复 | 先保留 `proposed` 提案，**不认领、不派发高成本执行**；把判断依据写进 `notes`，等证据/决策。 |
| 两个任务已经开始重复工作 | 叫停成本更低的那个：`release` + 交接记录；不要删已完成产物。 |
| 合并后发现原任务验收条件不覆盖新需求 | 用 `update` 扩原任务 `acceptance_criteria` 并 emit `task.updated`，不要偷偷放宽。 |
| 原任务被 `cancelled|superseded` | 其 `outputs` 不再是重复源；可重新创建，但要在 `dedup` 里注明关系。 |
| `VERSION_CONFLICT` | 重新检索最新版本后再判断，旧结论作废。 |

## 10. 反模式

1. **只比标题**：两个叫"实现任务市场"的任务，一个写协议一个写脚本，被错误合并。
2. **凭关键词判独立验证**：objective 写"验证"但没有独立证据路径，实际是重复劳动。
3. **创建时去重、认领时不去重**：两个 Agent 认领两个近乎相同的任务。
4. **把相似任务强行合并**：合并后验收条件互相矛盾，谁都不通过。
5. **直接删除重复任务文件**：丢失历史，事件与依赖链断裂。
6. **用 `--dedup-mode off` 图省事**：连续创建重复任务，预算被快速消耗。
7. **忽略 `completed` 任务的产物**：重复产出已有交付物。
8. **用 `similarity` 当唯一证据**：不看 `outputs`/验收条件就下结论。
9. **独立验证复用原任务的证据**：复核变成复述，等于没验证。

## 11. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；用同一条 `enter` 进入项目，未另建项目或询问用户项目名。
- [ ] 已检查 `matched_by`（`goal_similarity` 时只 join 既有项目）；怀疑项目重复时已跑 `swarm.py duplicates --json`。
- [ ] 空项目里非规划 owner 未创建首任务（未触发 `PLANNING_LEASE_HELD`）；similarity 保护没有替代规划租约。
- [ ] 创建前已跑 `validate_task.py list` 并逐项比较 objective/inputs/outputs/acceptance_criteria。
- [ ] 本机 OV `research-index.md`/`experience/` 已作为线索检索；跨机重复以共享盘 `research/`/`decisions/` 为准。
- [ ] 相似度 ≥ `dedup_similarity_threshold` 的候选都已给出 `relation` 判定。
- [ ] 任务 JSON 的 `dedup` 对象字段完整（relation/related_tasks/similarity/checked_at）。
- [ ] `duplicate_of` 场景没有新建任务，或已用 `superseded`/`cancelled` 保留记录。
- [ ] 独立验证任务满足四条要求，且有自己的原始证据。
- [ ] 认领前重新检查了 live claim 与相似活动任务。
- [ ] 合并/拆分争议已写 `decisions/` 决策并 emit `decision.recorded`。
- [ ] 没有删除任务文件，历史可通过事件与 `supersedes` 字段追溯。
