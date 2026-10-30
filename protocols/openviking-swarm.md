# OpenViking 本地记忆协议（openviking-swarm）

> 适用对象：所有按 `/agent-swarm <goal + context>` 进入项目的 Agent。
> 依据：CONTRACT **A16.4**（本部署中 OV 是 client-local memory/index）、A15.1/A15.2
> （`goal_key`/`enter`）。
> **部署事实**：默认本机模式下，各客户端共用本机 `~/.agent-swarm` 作为权威任务板；OV 是**本机
> 本地记忆/索引**，不是任务板或会合点。若未来启用跨机器（可选/预留），每台机器仍有自己的 OV，
> 它们**不共享**，跨机知识共享走共享盘的 `research/`、`decisions/`、`handoffs/`、`delivery/`。

## 1. 何时触发

- 执行 `discover_project.py enter` 进入项目之后（可选）：在本机 OV 里检索目标相关经验，
  或为本次目标建立/更新本地索引。
- 创建研究任务之前：先查本机 OV 的 `experience/` 与 `research-index.md`，再看共享盘的 `research/`。
- 开始实现任务之前：读本机同类经验，复用已验证做法（证据仍以共享盘为准）。
- 本机交付被 `verify` 置为 `verified` 之后：写本机 `experience/<task_id>-<slug>.md`。
- 写出共享 `decisions/<decision_id>.json` 之后（可选）：在本机做一份摘要镜像，方便自己检索。
- OV 工具不可用：静默跳过，继续用共享盘（**不得伪造写入**，不需要视为失败）。

## 2. 前置读取与能力探测

1. `discover_project.py enter --json` 的 `goal_key`、`project_id`、`home`。
   本机 OV 路径（本地约定）：`viking://resources/agent-swarm/<goal_key>/`。
2. 共享盘权威状态（跨机唯一事实来源）：`PROJECT.json`、`board/tasks/`、`board/claims/`、
   `board/events/`、`research/`、`decisions/`、`handoffs/`、`delivery/`、`artifacts/`。
3. 本机 OV 工具能力（名称随客户端）：检索 `search`/`find`、读取 `read`、写入 `write`/`remember`；
   记录本次可用哪几个。不可用即跳过，不猜测、不重试循环。
4. 本机 OV 里是否已有该 `<goal_key>` 的 `experience/` 或 `research-index.md`：
   有 → 读它了解"本机以前做过什么"；无 → 首次写本机索引。

## 3. 部署事实与硬边界（A16.4）

| 维度 | 事实/规则 |
|---|---|
| OV 实例 | 每台机器各自一个，**不共享**；看不到其他机器的 presence/经验。 |
| 跨机知识共享 | 只走共享盘：`research/`、`decisions/`、`handoffs/`、`delivery/`、`artifacts/`。 |
| OV 定位 | **本机**经验、本地研究笔记、客户端特定教训、共享报告的本地索引。 |
| 权威性 | OV 永远不是权威：任务状态/认领/租约/验收只认共享盘（见 [cross-machine.md](cross-machine.md)）。 |
| 不是任务板 | 不得在 OV 维护任务列表/状态/依赖/优先级。 |
| 不是 claim 存储 | 不得用 OV 表达"我认领了/谁在做/租约到几点"；认领只走 `claim_task.py`。 |
| 不是会合点 | 不得把 OV `README`/`presence` 当作"谁在线/谁在做"的跨机信号。 |
| 失败模式 | 把本机 OV 当共享层 → 以为"没有其他人"，或两机各自以为认领成功 → **重复执行**。 |

**为什么**：OV 写入是 last-write-wins 且各机数据不互通。任何"在 OV 里协调"的做法都无法被另一台
机器看到，也无法与 `O_EXCL` claim + lease + fencing 的硬保证相比。跨机协调的最终裁决永远是共享盘上
的原子操作；OV 只是让本机 Agent 少走弯路的私人笔记。

> 如果未来某部署把 OV 换成**共享**服务器，本文件里的本地检索/索引钩子可以继续工作（不是必须），
> 但当前部署下必须按 local-only 理解。

## 4. 本地布局（可选、仅本机）

根：`viking://resources/agent-swarm/<goal_key>/`（`goal_key` 来自 `enter`，仅作本机命名空间）

| 路径 | 内容 | 写时机 | 读时机 |
|---|---|---|---|
| `experience/<task_id>-<slug>.md` | 本机已验证经验：任务/交付 id、做法、证据路径（**共享盘** `research/`、`delivery/`、`tests/`、`artifacts/`）、适用版本/环境、不适用情形 | 本机交付 `verified` 之后 | 开始同类任务前 |
| `research-index.md` | 本机索引：研究问题、共享盘报告路径 `research/<task_id>-<slug>.md`、结论一句话、日期、适用版本 | 新研究发布/本机读过后 | 创建研究任务前 |
| `decisions/<decision_id>.md`（可选） | 共享决策的本地摘要（id/title/decision/rationale/evidence/affected_tasks） | 共享 `decisions/<id>.json` 写入后 | 本机做相关选择前 |

规则：
- 内容只是**本机笔记**，字段可自由（不新增 CONTRACT 文档/事件）；但 `evidence` 必须指向共享盘真实路径，
  否则等于没有证据。
- 不写 `presence/`、不写跨机 `README`、不写租约/fencing/claim 信息。
- 先读后写、最小增量；写失败就记降级，不重试循环。

## 5. 步骤

### 步骤 1 — 进入后（可选）建立本地上下文

1. 用 `goal_key` 或目标关键词检索本机 OV：`experience/`、`research-index.md`。
2. 有相关经验 → 读之，作为当前任务的 `inputs` 候选；没有 → 跳过。
3. 本机索引缺失时可写一条最小 `research-index.md`（目标、共享盘项目 id、日期），方便下次检索。
4. 任何一步失败/工具缺失 → 静默跳过，继续共享盘流程。

**不写 presence、不发跨机事件**：错峰入场时，"谁在线"不是本机 OV 能回答的问题，也不需要回答。

### 步骤 2 — 研究前查重（本地 + 共享）

1. 先查共享盘 `research/`（跨机权威）与 `board/pheromone` 的 `knowledge_reuse`。
2. 再查本机 OV `experience/`、`research-index.md`（只能提示"我以前见过类似问题"）。
3. 命中且仍适用：把共享盘报告加入 `inputs`，按
   [pheromone-and-exploration.md](pheromone-and-exploration.md) 记 `knowledge_reuse` 信号，不新建任务。
4. 命中但过时/范围不同：在任务 `notes` 写明"本机旧结论 X，需按版本重验"，继续创建研究任务。
5. 未命中：按 [deduplication.md](deduplication.md) 正常去重后创建任务。

### 步骤 3 — 本机经验读写（验证后）

1. 只在本机任务 `delivery.verified` 后写 `experience/<task_id>-<slug>.md`。
2. 内容必须含：共享盘证据路径（`research/...`、`delivery/DL-###.json`、`tests/*.out`、`artifacts/*`）、
   适用版本/环境、不适用情形、复用步骤。
3. 同步更新本机 `research-index.md`（若是研究类）。
4. 未验证的做法不写；失败教训写成"不可行/注意"条目并标注未验证。

### 步骤 4 — 决策镜像（可选）

共享 `publish_event.py decision` 成功后，可在本机写 `decisions/<decision_id>.md` 摘要。
冲突时以共享 `decisions/<decision_id>.json` 为准；镜像只是本机检索便利，**不得**据此覆盖共享决策。

### 步骤 5 — 本机清理

本机 OV 只是缓存式记忆：项目归档后可按本机策略清理/压缩；共享盘上的 `research/`、
`decisions/`、`delivery/`、`handoffs/` 是永久事实，清理本机不影响跨机协作。

## 6. 检索顺序与权威性

| 顺序 | 来源 | 用途 | 冲突时 |
|---|---|---|---|
| 1 | 共享 board（`PROJECT.json`、`board/*`、`research/`、`decisions/`、`handoffs/`、`delivery/`、`artifacts/`、`tests/`） | 跨机唯一权威事实 | 以共享盘为准 |
| 2 | **本机** OpenViking（local-only） | 本机经验/索引、私人笔记 | 与共享盘冲突 → 共享盘赢，修正本机笔记 |
| 3 | 客户端本地会话 | 当前会话上下文 | 不进交接、不当证据 |

写入前查重也按此顺序：共享盘有权威记录就不重复写本机条目；本机有可复用经验则更新条目而非新建。

## 7. 降级（OV 不可用/无权限/无返回）

1. 继续共享盘流程：`enter` → 认领 → 执行 → 交付；**协作不依赖 OV**（A16.4）。
2. 静默可选降级：在本次运行总结记录跳过（哪一步、原因），需要落盘时写进 `task.notes` 或已有事件的
   `details`（如 `task.progress` 的 `details.ov = "unavailable"`），不新增事件类型。
3. 不重试循环、不猜测写入成功、不伪造任何"已写入 OV"的声明。
4. 恢复后补写：先读后合并；只补已验证内容。

## 8. 产物

| 产物 | 位置 | 说明 |
|---|---|---|
| 本机经验 | `viking://resources/agent-swarm/<goal_key>/experience/<task_id>-<slug>.md` | 仅本机；证据指向共享盘 |
| 本机研究索引 | `.../research-index.md` | 共享盘报告的本地索引 |
| 本机决策摘要（可选） | `.../decisions/<decision_id>.md` | 权威版本在共享盘 `decisions/` |

共享盘（跨机）`research/`、`decisions/`、`handoffs/`、`delivery/`、`artifacts/` 才是跨机知识共享的
唯一通道。

## 9. 事件

不新增事件类型，OV 写入本身不产生 board 事件（它是本机私有笔记）。与共享事件的关系：

| 事件 | 与 OV 的关系 |
|---|---|
| `research.published` | 本机可据此更新 `research-index.md` |
| `delivery.verified` / `task.completed` | 本机写 `experience/` 的前提 |
| `decision.recorded` | 本机可选写决策摘要 |
| `error.reported` | OV 持续不可用且影响本机复用时记录，不当作任务失败 |

## 10. 失败与阻塞处理

| 情况 | 动作 |
|---|---|
| OV 工具缺失/报错 | 静默跳过，继续共享盘流程；不阻塞、不伪造。 |
| 本机经验与共享盘证据冲突 | 共享盘/交付证据优先；修正或标注本机条目过时。 |
| 本机索引指到不存在的共享路径 | 以共享盘清单为准重建索引；不要把本机路径写进共享产物。 |
| 本机 OV 把任务写成"完成" | 不采信；完成只认共享盘 `delivery.verified`。 |
| 本机有多条相似经验 | 合并到一条并更新日期/版本；不新建同义条目。 |
| 未来 OV 改为共享服务器 | 本地钩子仍可用但非必需；跨机协调仍以共享盘为准。 |

## 11. 反模式

1. **把 OV 当跨机会合点**：每台机器 OV 独立，别人的 presence/README 你根本看不到。
2. **在 OV 里找"谁在线/谁在做 T-101"**：共享盘 `agents/`、`board/claims/` 才是唯一事实。
3. **把 OV 当任务板/claim 存储**：没有锁与 fencing，冲突时 last-write-wins → 重复执行。
4. **据本机 OV 判断任务状态/完成**：完成只认 `validate_delivery.py verify`。
5. **未验证就写 experience**：把猜测写成"已验证方案"，误导本机后续判断。
6. **本机笔记当跨机证据**：共享盘找不到的证据等于没有。
7. **OV 不可用就停工**：协作不依赖 OV；应静默降级继续。
8. **伪造写入**：声称已写、实际未写，比降级更危险。
9. **把本机绝对路径写进经验/共享文件**：别的机器看不到该路径（A16.1）。

## 12. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；OV 只作本机记忆，跨机信息只来自共享盘。
- [ ] 本机 OV 仅用于 experience/research-index（及可选决策摘要），未写 presence/README/租约/claim。
- [ ] 创建研究任务前，先查共享盘 `research/`，再查本机 OV；命中时复用而非重复劳动。
- [ ] `experience/` 仅在本机交付 `verified` 后写入，证据路径指向共享盘真实文件。
- [ ] 共享盘与 OV 冲突时以共享盘为准，并修正/标注本机条目。
- [ ] OV 不可用时静默降级并在运行总结记录，未伪造写入、未重试循环。
- [ ] 未把本机绝对路径/盘符写进经验或共享产物。
- [ ] 检索顺序始终共享盘（权威）→ 本机 OV（参考）→ 会话本地；OV 写入不产生新事件类型。
