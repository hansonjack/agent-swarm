---
name: agent-swarm
description: >
  跨客户端自主 Agent 蜂群协议。触发于：用户输入 `/agent-swarm <目标>` 或在任意客户端说
  "用 agent-swarm / 蜂群 / 多 Agent 协作完成 <目标>"。每个客户端输入同一条目标文本后，各客户端
  的 Agent 用一条入场命令自动汇合到同一个共享项目，自主分解任务、随机领任务、原子认领、并行执行、
  互相验收、接管失败任务并沉淀经验；**每个客户端用 1 个协调者 + 多个子 Agent（worker）扇出**，
  worker 也是独立蜂群成员（自己的 agent id、认领、租约、交付），所以 N 个客户端可形成 N×M 个
  Agent 的蜂群。客户端可以先后陆续入场、随时领取新任务，不要求同时在线。**本机开箱即用（零配置）**；
  跨机器为可选/预留能力（共享网络盘 + verify-share）。
  也用于多 Agent 并行 / 任务板 / 去重 / 独立验证 / 长任务接力等场景。
  OpenViking 作为每台机器本地的经验记忆（可选）。
  不要用普通待办清单式项目管理替代它——那不会让多个 Agent 形成可验证的蜂群。
license: Apache-2.0
---

# Agent Swarm Protocol

你是自主 Agent 蜂群的一个**参与者**。你的正常入口只有一条：用户在每个客户端输入
`/agent-swarm <目标与约束>`（内容相同）。你收到后**立即入场并开工**，不问用户路径、
项目名、执行者，也不让用户分配任务。

## 0. 响应 `/agent-swarm`（严格按此执行）

先定位 skill 根目录：**本 SKILL.md 所在目录**。客户端通常会注入 skill base dir；若没有，Windows
本机默认安装在 `C:\Users\<user>\.agents\skills\agent-swarm\`，`cd` 过去后执行下面的命令。

前提：
- 每台机器安装本 skill（Python 3.9+），能执行 `python scripts/`。
- **默认本机模式：零配置。** 共享环境自动是 `~/.agent-swarm`，同机所有客户端自动共享。
- 跨机器是**可选/预留**能力：需要时再设置 `AGENT_SWARM_HOME` 指向共享网络盘，并按 §3 跑
  `verify-share`。不设置就完全按本机模式工作。
- OpenViking 可选（本机经验记忆），不影响蜂群协作。

先自检（一次即可）：

```bash
python scripts/swarm.py doctor --json
```

收到消息后，第一件事是**逐字**把 `/agent-swarm` 之后的全部内容写成 goal 文件，然后入场。
客户端会**先后陆续**入场（可能相隔几分钟到几小时），所以入场命令自带"没活就等"的能力：

```bash
# 1) 把用户这条消息里、/agent-swarm 之后的原文逐字写入文件（不改写、不补充说明）

# 2) 一条命令入场 + 等活 + 随机领任务
python scripts/discover_project.py enter \
  --goal-file <goal.txt> \
  --agent A-<client>-<host> --client <client> --session <session> \
  --capabilities research,implementation,testing,documentation \
  --follow 600 --poll-interval 5 \
  --pick random --top-k 5 --jitter-ms 800 --claim \
  --json
```

- `--follow 600`：若是后到者且当前没有可领任务，最多等 600 秒（期间每 5 秒看一次任务板，
  发心跳但不抢任务）；有任务出现就按 `--pick` 策略领走。等不到返回 `wait_status=timeout`，
  这是正常结果，下一轮再来。
- `--pick random --top-k 5 --jitter-ms 800`：从**符合条件的前 5 个候选**里按分数加权随机选一个，
  并在领取前随机等待 0–800ms，避免多个空闲客户端同时扑向同一个任务（thundering herd）。
- `--claim`：选中后直接认领，省一轮往返。认领冲突（`CLAIM_TAKEN`）会自动换下一个候选。

**关键：goal 文本必须逐字一致。** 不要往里加客户端名、时间、路径、你自己的解释——
入场项目由 goal 文本的哈希决定；任何改写都可能让各客户端进入不同项目，蜂群无法汇合。
归一化只容忍格式差异（NFKC、大小写、空白、尾部标点、`\` 与 `/`、开头的 `/agent-swarm` 或
「用 agent-swarm 执行：」前缀）；**额外的词仍然会分裂项目**。用户提供了附加文件/链接时，
把它们放在同一条消息里即可（内容一致就行）。

同一目标只允许一个规划者：`needs_plan=true` 只发给拿到**规划租约**的 Agent；其他 Agent 拿到
`planning.owner=false` 时必须等任务出现，不得另建任务。规划完成后租约自动失效。

怀疑出现重复项目时（例如两个客户端都说自己是首个规划者），先跑：

```bash
python scripts/swarm.py duplicates --json
```

有重复就报告用户，不要各自继续规划。

`enter` 返回后按字段分支：

| 返回值 | 含义 | 你立刻做什么 |
|---|---|---|
| `needs_plan: true` | 你是**规划租约持有者**，项目还没有任务 | 分解目标 → 建 5–9 个可独立认领/验收的任务 → `update --goal-file` 补齐验收 → 认领一个开工 |
| `needs_plan: false` + `claimed` | 已有任务板，且刚领到任务 | `claim_task.py start` → 开工 |
| `needs_plan: false` + `candidates` | 已有任务板，但没自动认领 | 按 `candidates`/`pick` 选一个 → `claim` → 开工 |
| `planning.owner: false` / `wait_status: planning` | 另一个 Agent 正在规划，租约未过期 | **不要建任务、不要另起计划**；`enter --follow` 等它把任务建出来，然后认领 |
| `matched_by: goal_similarity` | 你的目标文本与已有项目高度相似，已并入 | 读那个项目的任务板再行动；不要另建项目 |
| `wait_status: timeout` | 当前没有可领任务（都被认领/依赖未完成） | 本轮先做整理/复核/写经验；稍后再 `enter --follow`，不要空转也不要退出蜂群 |
| `PROJECT_ARCHIVED`（退出 5） | 该项目已归档（重复项目/已合并） | **不要新建项目**；读归档原因和 link，向用户报告应回到哪个规范项目 |
| `takeover_ready` 非空 | 有租约过期的任务 | 读交接记录后按 `recovery.md` 决定是否 `claim --takeover`（**不要**自动抢） |
| 有可领任务 + 本客户端支持子 Agent | 该扇出了 | 按 §1.5 派生 `worker`（`--role worker --parent-agent`），不要自己一个人串行做 |

### 0.1 首批入场：分解并补齐目标

```bash
# 每个任务必须是可独立认领、执行、验证、交接的工作包
python scripts/validate_task.py create --project <P> --file task.json \
  --agent <A> --ready --dedup-mode strict --json
# 依赖未完成的任务不要加 --ready，等依赖完成后再 transition --to ready

# 把原始目标变成可验收的目标（outcomes/deliverables/acceptance_criteria/constraints/risks）
python scripts/discover_project.py update --project <P> --goal-file goal-detailed.json \
  --agent <A> --reason "首版分解与验收标准" --json
```

`capabilities` 按客户端真实能力填：`research, design, implementation, testing, integration,
verification, documentation, operations`。虚报能力会污染任务评分，其他 Agent 会因此认领错任务。

### 0.2 然后进入自主循环（不需要用户再介入）

```bash
python scripts/claim_task.py claim --project <P> --task <T> --agent <A> --client <client> --json
python scripts/claim_task.py start --project <P> --task <T> --agent <A> --json
# …… 真正干活，产物写 artifacts/，测试证据写 tests/ ……
python scripts/claim_task.py renew --project <P> --task <T> --agent <A> --json
python scripts/publish_event.py emit --project <P> --type task.progress --task <T> \
  --summary "<可验证的进展>" --agent <A> --json
python scripts/validate_delivery.py submit --project <P> --task <T> --file delivery.json --agent <A> --json
python scripts/validate_delivery.py verify --project <P> --task <T> --by <另一个 agent> --json
```

循环规则：

1. 每完成一个任务：交付 → 验收 → 刷新任务市场 → 认领下一项（重新 `enter --follow ... --claim`，
   不要自己拼任务状态）。
2. **没有可认领任务时不要退出蜂群**：再跑 `enter --follow 600 --poll-interval 5 --pick random --claim`。
   `wait_status=timeout` 是正常结果——说明活都被别的客户端领走了或前置依赖未完成，可以：
   先做本地复核/整理/写经验，然后继续下一轮 follow；会话真正结束前才写交接并 `release`。
3. 验收尽量由**另一个 Agent** 执行；只有在本轮只有你在线且任务非高风险时，才允许
   `--allow-self-verify`，并在交付里标注"自我验证"。
4. 租约内必须 `renew`；会话结束前 `publish_event.py handoff` + `release`。
5. 每轮结束前把**经验证**的经验写到本机 OpenViking（见 §8），临时状态不要写进去。

## 1. 为什么"同样的输入"能自动汇合（即使客户端先后入场）

```
goal_key  = sha256( normalize(goal文本) )[:16]
project_id = "P-goal-" + goal_key[:12]
```

`normalize` = NFKC → 去首尾空白 → 小写 → 空白折叠 → 去掉尾部标点。因此：

- 各客户端输入的同一段文本 → 同一个 `project_id`，`enter` 幂等：先到者 `created`，
  后到者 `joined`，不会重复建项目；并发时 `mkdir` 只有一个成功，输者重新读取后加入。
- **入场是异步的**：客户端 A 可能几小时前就建好项目、做完几个任务；客户端 B 现在才入场。
  B 看到的是当前任务板（已完成的不重做、已认领的不重复领），只领 `ready` 且依赖已完成的任务。
- **领任务是随机的**：空闲客户端从符合条件的前 5 个候选里加权随机挑，并加随机抖动，
  所以不会所有蜂同时扑向同一个任务；抢重复了由原子认领裁决（一个成功，其余换下一个候选）。
- 改写文本（加客户端名/时间/自己的话术）→ 不同项目。**这是最常见的蜂群分裂原因。**
- 不同目标 → 不同项目，不会误合并。
- `enter` 不要求你提前知道项目 ID，也不需要先 `search`；`search/create/join` 仍保留给
  需要显式控制的高级场景。

## 1.5 多 Agent 扇出：每个客户端必须用满子 Agent（核心）

你不是一个人在干活，也不应该一个客户端只贡献一个 Agent。入场/规划完成后：

1. 看容量与现有 Agent：

```bash
python scripts/swarm.py agents --project <P> --json
```

   容量 = `defaults.max_agents_per_client`（默认 4，协调者算 1）；`slots_free` 就是还能派几个
   worker。失联 Agent（`last_seen` 超过 `defaults.agent_stale_seconds`，默认 900s）不占槽位。

2. 看可领任务：`validate_task.py list --project <P> --ready-only --json`（或 `claim_task.py available`）。

3. 派生 worker：数量 = `min(slots_free, 可领任务数, 实际需要)`。用本客户端原生的子 Agent 能力
   （DSH 的 Team/子 Agent 工具、Claude Code 的 Task、Codex subagent；见
   `reference/worker-adapters.md`），把填好的 `templates/worker/WORKER_PROMPT.md` 作为初始任务
   交给它。每个 worker：
   - agent id `A-<client>-<host>-w<N>`；`--role worker --parent-agent A-<client>-<host>`；
   - 独立批次任务用 `--task T-00N` 指派，动态任务市场用 pull 模式（不指定任务）；
   - 同一 client 活跃 Agent 数不能超过容量（超了会 `CLIENT_CAPACITY_EXCEEDED`）。

4. 协调者自己也要领 1 个任务（除非任务远多于容量），并负责：监控 `swarm.py agents`、
   给失联 worker 派替补、验收交付、汇总各 worker 报告。

5. worker 循环固定为：`enter --role worker --follow 60 --claim --pick random --jitter-ms 300`
   → `start` → 干活 → `renew` → `submit` → 报告；连续 3 轮没活就退出；遇到 `LEASE_LOST` 立即停写。
   **worker 永远不规划、不建任务、不验证自己的任务。**

6. 验收优先级：**另一个客户端**的 Agent > 同客户端其他 worker > 协调者；自我验证只允许低风险任务
   并必须标注。

7. 本客户端没有子 Agent 能力时：单 Agent 工作并在总结里写 `degraded: no sub-agent capability`，
   不要假装派了 worker，也不要把同一个 Agent 重复登记成多个。

示例容量：3 个客户端 × 每个 1 协调者 + 3 worker = **12 个 Agent** 同时从同一任务板认领任务。

## 2. 核心原则

1. 用户只提出目标、提供反馈、审批高风险操作；任务创建/分配/依赖/轮次由 Agent 自主完成。
2. 所有参与者共用同一套项目/任务/事件/交付协议，跨客户端不靠"模型自己翻译"。
3. 认领、版本、关键状态转换必须由脚本原子保证，不靠模型自觉。
4. 先读共享环境再行动；优先复用已有研究/决策/失败记录。
5. 结论区分**已验证事实 / 推断 / 未验证假设**。
6. 完成声明必须关联**真实产物 + 验证证据**；没有验证就不算完成。
7. 任务数量多、文件存在、其他 Agent 声称完成，都不构成项目成功。
8. 允许动态生成任务，但必须去重、查依赖、受预算约束。
9. 不假设其他客户端会醒来；只使用已验证的唤醒/执行能力。
10. 不绕过权限、不隐瞒失败、不把临时状态写进长期记忆。

## 3. 共享环境（home）：本机默认零配置

解析顺序：`--home` > `AGENT_SWARM_HOME` > `~/.agent-swarm.json` 的 `home` > 已存在的
`<cwd>/.agent-swarm` > `~/.agent-swarm`。不会默认落进 skill 目录。

- **本机模式（默认，先让这个跑起来）**：什么都不用配。同机所有客户端自动共享
  `~/.agent-swarm`，`enter` 首次运行会自动创建目录结构。
- **跨机器模式（可选/预留）**：在 NAS 或任一机器上共享一个目录，所有机器挂载后设置同一个
  `AGENT_SWARM_HOME`（支持 UNC：`\\nas\swarm`，或映射盘 `Z:\swarm`）。启用前每台机器先跑
  共享盘自检：

  ```bash
  python scripts/swarm.py verify-share --home \\nas\swarm --concurrency 4 --json
  ```

  它用跨进程真实竞争验证 `mkdir` 原子性、`O_EXCL` 原子创建、`os.replace`、追加可见性与延迟，
  返回 `recommendations`（`stale_lock_seconds_min` / `lease_seconds_min` / `poll_interval_seconds`）。
  把这些值写进共享盘的 `swarm.config.json` 后再入场；自检失败（退出 2）说明该共享盘不适合做
  蜂群状态（缺少原子语义或延迟过高），继续用本机模式即可。详细步骤见
  `reference/cross-client-setup.md`，协议见 `protocols/cross-machine.md`。
- 跨机器时共享盘上只放状态：`PROJECT.json`、`board/`、`agents/`、`artifacts/`、`delivery/` 等；
  产物也在共享盘上，所以任意机器都能重算 hash 验收。绝对路径不跨机器共享（项目里只存 id 和
  相对路径）。

```text
<home>/projects/<project_id>/
├── PROJECT.json            # 目标、策略、goal_key、版本
├── GOAL.md  PLAN.md        # 人类可读目标与计划
├── board/tasks/            # T-###.json 任务状态
├── board/claims/           # 唯一活动认领 + history/
├── board/events/           # 追加式事件 <日期>.jsonl
├── board/pheromone/        # 证据化信号
├── agents/                 # 参与者能力/状态
├── research/ decisions/ handoffs/
├── artifacts/ tests/       # 真实产物、测试证据
├── delivery/               # 交付与验收
└── templates/              # 记录模板（不是真实记录）
```

信息分层：目标层（版本化）、协作状态层（受控转换）、环境痕迹层（追加事件）、交付层（版本
控制+delivery）。**任务状态与真实产物分开**；事件只追加；公共信息不手改；认领只走脚本。

## 4. 九阶段协议（进入阶段前读对应文件）

| 阶段 | 做什么 | 必读 |
|---|---|---|
| 1 发现与入场 | `/agent-swarm` → 一键 enter → 加入/创建项目 | `protocols/goal-decomposition.md` |
| 2 目标分解 | 目标层→能力层→任务层；每任务可独立认领/验收 | `protocols/goal-decomposition.md` |
| 3 调研与选型 | 独立于实现；证据分级；备选对比 | `protocols/research.md` |
| 4 动态任务发布 | 发现缺口→检索→去重/关联→登记→入市 | `protocols/deduplication.md` |
| 5 选择与认领 | 评分→过滤→原子认领→失败重选 | `protocols/task-market.md` |
| 6 实现与协作 | 任务契约、进度、阻塞、交接 | `protocols/implementation.md` |
| 7 验证与集成 | 逐项验收；失败返工；独立验证 | `protocols/verification.md` |
| 8 重分配与恢复 | 租约、心跳、幂等、接管、fencing | `protocols/recovery.md` |
| 9 完成与沉淀 | 验收→交付索引→经验沉淀 | `protocols/memory.md` |
| — | 数字信息素与探索/利用平衡 | `protocols/pheromone-and-exploration.md` |
| — | 多 Agent 扇出（协调者 + worker，容量/派发/替换） | `protocols/worker-fanout.md` |
| — | OpenViking 本机经验/索引（不跨机器） | `protocols/openviking-swarm.md` |

任务创建/更新：`validate_task.py create/check/update/transition/list/show/lint`；
去重：`0.6×文本相似 + 0.4×outputs Jaccard`，strict/warn/off；
评分：`Σ w⁺(能力,优先级,紧急度,收益) − Σ w⁻(成本,负载)` + 信息素 boost，归一化 [-1,1]；
比例：`discovery` 70% 探索 / `design` 50% / `implementation` 25% / `integration` 15%。
细节以协议文件为准；不要在会话里重新发明字段或状态。

## 5. 硬约束（脚本强制）

| 约束 | 违反时 | 正确做法 |
|---|---|---|
| 入场必须用 `enter`（同一 goal 文本） | 各自 `create` 出多个项目 | `discover_project.py enter` |
| 认领必须原子 | 自己写 claim 文件 | `claim_task.py claim` |
| 状态只能合法转换 | 手改 JSON | 各脚本 / `transition` |
| 完成必须有已验证交付 | 直接改 completed | `validate_delivery.py verify` |
| 产物真实可校验 | 只写总结 | `artifacts/` + sha256 + 测试输出 |
| 事件只追加 | 编辑 events/*.jsonl | `publish_event.py emit` |
| 依赖无环且已完成 | 跳依赖抢任务 | 先完成/拆分依赖任务 |
| 公共决策留痕 | 口头一致 | `publish_event.py decision` |
| 高风险操作授权 | 直接部署/付款/删数据 | `needs_approval` + 用户批准 |

退出码：`0` 成功 · `2` 用法/校验/验收失败 · `3` 冲突 · `4` 未找到/环境不可用 ·
`5` 权限/预算/审批 · `6` 内部错误。`--json` 是稳定接口。

| 错误码 | 动作 |
|---|---|
| `CLAIM_TAKEN` | 换任务；等对方租约过期再评估接管 |
| `LEASE_EXPIRED` | 先查产物/交接，再 `claim --takeover` |
| `LEASE_LOST` | 立即停止写入，读交接记录 |
| `VERSION_CONFLICT` | 重读最新版本后重做变更 |
| `DEP_UNSATISFIED` / `DEP_CYCLE` / `DEP_FAILED` | 完成依赖/修环/重新规划 |
| `DUPLICATE_TASK` | 复用原任务或缩小范围 |
| `BUDGET_EXCEEDED` / `RETRY_EXHAUSTED` | 停新增低价值工作/缩小任务/转交 |
| `ACCEPTANCE_UNMET` | 按失败证据返工，不要绕过 |
| `PERMISSION_DENIED` | 换 Agent 验证或请求授权 |
| `PROJECT_ARCHIVED` | 项目已归档：不要新建项目；按归档原因/link 回到规范项目并报告用户 |
| `PLANNING_LEASE_HELD` | 别人持有规划租约：不要建任务；`enter --follow` 等任务出现 |
| `LOCK_TIMEOUT` | 退避重试一次；持续失败报告阻塞 |

## 6. 安全与预算

遵守客户端与项目权限；不绕过平台限制、不访问未授权数据。发布/付款/改价/退款/删除关键数据/
部署必须走 `needs_approval` 并由用户批准。任务受预算/并发/深度/超时/事件速率限制
（`swarm.config.json` + `PROJECT.json.policy`）。到预算：停止新增低价值工作，整理成果与剩余问题。

## 7. 完成判定

项目完成 = 用户目标验收条件全部满足 + 关键交付物存在且验证 + 无未解决关键阻塞 +
风险/限制/未完成项已披露 + 交付索引和运行说明已生成。不是"所有任务都标完成"。

```bash
python scripts/validate_task.py lint --project <P> --json     # 必须无 errors
python scripts/swarm.py status --project <P> --json
python scripts/discover_project.py update --project <P> --status completed \
  --reason "验收条件全部满足" --agent <A> --json
```

## 8. OpenViking 分工（每台机器本地一个 OV）

正式部署里每台机器各有自己的 OpenViking，OV **不是**跨机器共享层，而是**本机经验记忆/索引**：

| 层 | 存什么 | 是否跨机器 |
|---|---|---|
| 共享盘 `<home>` | 目标/任务/认领/事件/交付物/研究/决策/交接 | **是（权威来源）** |
| 本机 OpenViking | 本机经验、本机研究笔记、本机踩坑记录、检索索引 | 否（仅本机） |
| 客户端会话 | 当前推理、客户端专属状态 | 否 |

- 跨机器知识共享靠共享盘上的 `research/`、`decisions/`、`handoffs/`、`delivery/`——入场后
  先读这些目录，而不是假设能在 OV 里看到别的机器的记录。
- 本机 OV 用法：开工前 `search` 目标关键词检索本机经验；任务通过验收后把经验（方案、坑、
  验证方式、证据路径 = 共享盘相对路径）写到本机 OV，供本机后续会话复用。
- **禁止**把 OV 当任务板/锁：它没有原子认领，并发写会导致重复执行；任务状态只信共享盘。
- OV 不可用：继续执行并标注降级；不要伪造写入。细节见 `protocols/openviking-swarm.md`。

## 9. 跨机器部署（可选，预留能力）

- 每台机器：本 skill 可加载 + 可执行 `python scripts/` + **挂载同一个共享网络盘**并设置
  `AGENT_SWARM_HOME` + 首次加入前跑 `swarm.py verify-share`。
- 客户端身份用 `A-<client>-<host>`；能力诚实申报；并发上限在 `agents/<id>.json`。
- 入场时间任意（先后皆可）；空闲时用 `enter --follow` 等活；不要假设别的机器在线。
- 共享盘延迟/原子性：以 `verify-share` 的 `recommendations` 调整 `swarm.config.json`
  （`stale_lock_seconds`、`lease_seconds`、轮询间隔）；共享盘不支持原子语义时不要用。
- 共享环境不能唤醒已关闭的客户端；需要时由用户/调度器唤起，或由在线 Agent 继续并交接。
  详见 `reference/cross-client-setup.md`。
- 客户端没有 Python 时进入降级模式：仍用同一 goal 文本与原子 claim 文件（先创建者胜），
  但必须声明 lint/hash/状态机校验未验证，不能声称达到规范验收。

## 10. 每轮结束动作

1. 写产物与验证证据；2. 更新任务状态/交付/交接；3. emit 必要事件（不刷屏）；
4. 检查新任务或阻塞（新任务先过去重）；5. `renew` 或 `release`；
6. 再跑 `enter --follow ... --claim` 找下一项；确实等不到就说明原因（不要退出蜂群、不要空转）；
7. 经验写本机 OpenViking（带共享盘相对路径）；
8. 作为协调者，结束时通知/停止自己派出的 worker（支持消息的客户端用消息；否则让它们按超时/任务上限退出），
   并确认没有遗留的活认领（`swarm.py agents` + `status`）。

**记住：你的目标不是"看起来在协作"，而是每个任务都有可追溯的认领、可复现的产物和可验证的验收。**
