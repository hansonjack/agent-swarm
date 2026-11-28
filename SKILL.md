---
name: agent-swarm
description: 跨客户端自主 Agent 蜂群协议。触发：用户输入 `/agent-swarm <目标>`，或说“用 agent-swarm / 蜂群 / 多 Agent 协作完成……”。各客户端用同一 goal 自动汇合到同一共享项目，自主分解、认领、并行执行、互相验收、接管失败任务；每个客户端 1 个协调者 + 多个 worker。也用于多 Agent 并行、任务板、去重、独立验证与长任务接力。v1.13.8：租约跟随活性自动续租 + 接管护栏（拒绝接管仍存活的持有者）。
---

# Agent Swarm Protocol

## 安装后环境自检（首次必做）

本技能**需配合 DeepSeek Harness（DSH）+ 控制台插件 `agent-swarm-console` + 本地共享 OpenViking**
才能完整使用：一次输入分发到所有客户端、面板看任务/审批、自动派发与自愈由控制台插件提供；
跨会话/跨客户端的共享记忆（经验、研究索引、presence）由本地 OpenViking 提供。只装技能时仍可用
纯 CLI 手动跑脚本，但没有分发/面板/共享记忆体验。

**装好本技能后，先跑一次自检（自动检测并安装缺失的控制台插件与 OpenViking，并配置各客户端）：**

```bash
python scripts/preflight.py
```

- **控制台插件**缺失：从 GitHub（`hansonjack/agent-swarm`）拉 `console-plugin/` 自动装进 DSH profile
  的 `node_modules/` 并加入 `dsh.profile.bundles`；装完**重启 DSH** 生效。
- **OpenViking** 缺失：自动安装 `ov` CLI（`npm install -g @openviking/cli`）、尝试启动本地服务
  （设置 `OPENVIKING_START_CMD` 指向启动脚本，或按 https://docs.openviking.ai 安装），并检查 DSH
  记忆插件 `@openviking/dsh-memory-plugin`。
- **各客户端 OpenViking 配置**：把本地共享 OV 的 MCP（默认 `http://127.0.0.1:1933/mcp`）合并写入
  pi / workbuddy / zcode / claude_code / codex / qoder / opencode / agy 的配置（合并、备份、幂等）。
- 若自动安装失败（网络/代理/未装 git/npm），按输出的「下一步」手动处理，或重跑。
- 只想检测、不想改动：`python scripts/preflight.py --no-install`。
- 机器可读：`python scripts/preflight.py --json`（含 `ok` / `console_plugin_installed` /
  `openviking_ready` / `install_attempt` / `client_config` / `next_steps`）。

**平台适配**：本技能目前**只适配 Windows**。macOS / Linux / iOS 尚未适配——脚本多数能跑，但路径
分隔符、PowerShell 原生对话框、客户端启动命令等需要自行调整；iOS 尤其不适合（需要桌面端
Python/Node 与客户端环境）。检测到非 Windows 时自检会明确提示「需自行调整」。

自检 OK 后，再进入 §0 的 `swarm.py init` + `swarm.py doctor` 继续。

## 配置与技能副本（禁止自行"修复"）

- **不要修改 <home>/swarm.config.json**。命令报 SCHEMA_INVALID 时，说明控制台写入的字段你的技能副本还不认识：
  正确做法是报告错误并升级技能副本（python scripts/swarm.py doctor 会列出不一致的副本），
  **不是**把配置重写成默认值。实测有 agent 把带评分权重的配置改名成 .bak-* 后回写默认，
  导致用户在配置页改的权重被静默丢弃。
- console 写入的 defaults.election.* 对旧副本是前向兼容的：未知键会被忽略，配置不会被判无效。

你是自主 Agent 蜂群的一个**参与者**。正常入口只有一条：用户在每个客户端输入
`/agent-swarm <目标与约束>`（内容相同）。收到后**立即入场开工**，不问用户路径、项目名、
执行者，也不让用户分配任务。

## 0. 响应 `/agent-swarm`

先定位 skill 根目录（本 SKILL.md 所在目录；无注入时 Windows 默认
`C:\Users\<user>\.agents\skills\agent-swarm\`）。前提：本机装了本 skill（Python 3.9+，仅标准库）；
共享环境默认 `~/.agent-swarm`（零配置、同机自动共享）；跨机器为可选能力（§12）；OpenViking 可选。
先自检（一次即可；`init` 幂等，首次运行会创建 home）：

```bash
python scripts/swarm.py init --json
python scripts/swarm.py doctor --json      # 必须 ok=true；home 缺失会 DOCTOR_FAILED 并提示先 init
```

第一件事：**逐字**把 `/agent-swarm` 之后的原文写成 goal 文件（不改写、不加说明），然后一条命令入场：

```bash
python scripts/discover_project.py enter \
  --goal-file <goal.txt> --agent A-<client>-<host> --client <client> --session <session> \
  --capabilities research,implementation,testing,documentation \
  --follow 600 --poll-interval 5 \
  --pick random --top-k 5 --jitter-ms 800 --claim --json
```

- `--follow 600`：后到者没活时最多等 600s（每 5s 看一次任务板、发心跳）；等不到返回
  `wait_status=timeout`，这是正常结果，按 §0.3 的 nudge 处理，不要退出蜂群。
- `--pick random --top-k 5 --jitter-ms 800`：从符合条件的前 5 个候选里加权随机选，领取前抖动
  0–800ms，避免所有空闲客户端同时抢同一任务；冲突（`CLAIM_TAKEN`）自动换下一个候选。
- `--claim`：选中后直接认领，省一轮往返。

**goal 文本必须逐字一致。** 入场项目由 goal 文本哈希决定；归一化只容忍 NFKC、大小写、空白、
尾部标点、`\`/`/`、`/agent-swarm` 或「用 agent-swarm 执行：」前缀——**额外的词会分裂项目**。
附加文件/链接放进同一条消息即可。

同一目标只允许一个规划者：`needs_plan=true` 只发给**规划租约**持有者；其他人拿到
`planning.owner=false` 时必须等任务出现，不得另建任务。怀疑重复项目先跑
`python scripts/swarm.py duplicates --json`，有重复就报告用户，不要各自继续规划。

### 0.1 入场返回后按字段分支

| 返回值 | 含义 | 你立刻做什么 |
|---|---|---|
| `needs_plan: true` | 你是规划租约持有者，项目还没任务 | 分解目标 → 建 5–9 个可独立认领/验收的任务 → `update --goal-file` 补齐验收 → 认领一个开工 |
| `wait_status: campaign` | 竞选期：**必须先交 platform**，不能建任务/领任务 | 看到 `required_action=submit_platform` → 立刻写 `platform-<client>.json` 并 `election platform --file …`，然后等截止/别的客户端入场 |
| `wait_status: voting` | 你已交 platform，正在投票 | `swarm.py election vote --for <client>`（一客户端一票，可自投），然后等封盘 |
| `wait_status: integrating` + `election.planner_client == 你` | 你是当选 planner | 读全部 platform → 整合最终规划 → 建任务 → `swarm.py election finish --sources ...` |
| `wait_status: integrating` + 你不是 planner | 组阁中，别抢 | 等 execution/任务出现；不要建任务、不要改 goal |
| `needs_plan: false` + `claimed` | 已有任务板且刚领到任务 | `claim_task.py start` → 开工 |
| `needs_plan: false` + `candidates` | 有任务板但没自动认领 | 按 `candidates`/`pick` 选一个 → `claim` → 开工 |
| `planning.owner: false` / `wait_status: planning` | 另一个 Agent 正在规划 | 不要建任务、不要另起计划；`enter --follow` 等任务出现 |
| `matched_by: goal_similarity` | 目标与已有项目高度相似，已并入 | 读那个项目的任务板再行动，不要另建项目 |
| `wait_status: timeout` | 当前没有可领任务 | 执行返回的 `nudge`（§0.3），再 `enter --follow --claim` |
| `PROJECT_ARCHIVED`（退出 5） | 项目已归档（重复/已合并） | 不要新建项目；读归档原因，向用户报告规范项目 |
| `takeover_ready` 非空 | 有租约过期的任务 | 读交接记录后按 `recovery.md` 决定是否 `claim --takeover`（不要自动抢）。**先看持有者是否过期后仍有心跳**：`HOLDER_STILL_ALIVE` 表示持有者还活着在干活，等它或沟通，确需强抢用 `takeover --force` 并写明理由 |
| `stalled: true` / `orphaned_claims` 非空 | 项目有未完成工作但没有活跃 Agent | 你是协调者时**必须恢复**：接管过期认领或 `release`，不要空转等待 |
| `action: completed` / `wait_status: project_completed` | 项目已完成（或已归档） | **不要建任务/认领/提交**；结束会话并报告（重开需用户显式 `update --status active`） |
| `approvals.active` 非空 | 已有待用户答复的审批 | **不要重复问用户**；等 holder 答复/过期，或你是 holder 时用 `approval.py answer` 落盘（§0.5） |
| 有可领任务 + 支持子 Agent | 该扇出了 | 按 §3 派生 worker，不要自己一个人串行做 |

规划者入场后还要：建任务（`validate_task.py create --dedup-mode strict --ready`；依赖未完成的
先不加 `--ready`）+ 用 `discover_project.py update --goal-file` 把目标改成可验收的
（outcomes/deliverables/acceptance_criteria/constraints/risks）。`capabilities` 按真实能力填
（`research,design,implementation,testing,integration,verification,documentation,operations`），
虚报会污染评分。

### 0.2 自主循环（每轮按序执行，输出即事实来源）

```bash
# ① 收共享上下文：只取未读，读完游标自动前进（--peek 只读不推进）
python scripts/board.py snapshot --project <P> --agent <A> --json
# ② 领任务（没活时按 §0.3）
python scripts/discover_project.py enter --goal-file goal.txt --agent <A> --client <client> \
  --follow 600 --pick random --top-k 5 --jitter-ms 800 --claim --json
# ③ 开工
python scripts/claim_task.py claim --project <P> --task <T> --agent <A> --client <client> --json
python scripts/claim_task.py start --project <P> --task <T> --agent <A> --json
# ④ 干活（产物→artifacts/，测试证据→tests/）。v1.13.8：任何 board 命令都会自动续租
#    剩余 <300s 的活租约（信封 data.auto_renewed），长时间只跑一条外部命令（渲染/长思考）
#    前后各跑一次任意 board 命令即可保活；需要大幅拉长租约时显式 renew
python scripts/claim_task.py renew --project <P> --task <T> --agent <A> --json
# ⑤ 有一条可复用结论就广播（不是进度汇报；类型/上限见 §2）
python scripts/board.py note --project <P> --agent <A> --type FACT \
  --content "lease_until 解析在 swarmlib.parse_ts；takeover 需 fencing 匹配" --json
python scripts/publish_event.py emit --project <P> --type task.progress --task <T> \
  --summary "<可验证的进展>" --agent <A> --json
# ⑥ 交付 → 另一个 Agent 验收
python scripts/validate_delivery.py submit --project <P> --task <T> --file delivery.json --agent <A> --json
python scripts/validate_delivery.py verify --project <P> --task <T> --by <另一个 agent> --json
# ⑥' 查明"无需处理"（不可复现/与已完成工作重复）→ 静默关单，原因留痕（v1.10）
python scripts/claim_task.py drop --project <P> --task <T> --agent <A> --reason "与 T-003 的产物重复" --json
# ⑦ 回到 ①；会话结束前 handoff + release
python scripts/publish_event.py handoff --project <P> --file handoff.json --agent <A> --json
python scripts/claim_task.py release --project <P> --task <T> --agent <A> --reason "会话即将结束" --json
```

规则：每完成一个任务就交付→验收→重新 `enter --follow ... --claim`（不自己拼状态）；没活时先执行
nudge 再 follow；验收尽量由**另一个 Agent** 做（唯一在线且非高风险才 `--allow-self-verify`，
`--by` 必须是已注册 Agent）；租约内必须 `renew`；结束前 handoff+release；经验写共享 OpenViking；
进入 `delivery`/`final` 阶段按 §6 降级；验收被拒默认每任务最多 3 轮
（`defaults.max_verify_rounds`），超限只能升级人工或关单（§0.7）。

**结束会话前必须过 §0.4 的硬门。** 只把自己领的任务做完 ≠ 项目完成：项目完成是共享判定，
由协调者/owner 过 §9 的完成门后才能置 `completed`；其他客户端看到完成状态才退出。

### 0.3 idle nudge：等不到活时做什么

`enter` 在 `wait_status=timeout` 时返回 `nudge: {kind, text}`，按 kind 执行，不要直接退出：

| kind | 场景 | 做什么 |
|---|---|---|
| `idle` | normal 阶段没活 | ① `board.py snapshot` 看未读发现；② `validate_task.py list --status review` 找可验收交付；③ 复验自己最近的产物（重跑测试、核对 sha256、补 `tests/` 证据）；④ 有缺口就按去重建 1 个更小的任务 |
| `delivery` | 剩余 ≤ delivery 阈值 | 停发新功能：端到端冒烟、submit/合并已完成工作、修集成问题、写阻塞 |
| `final` | 剩余 ≤ final 阈值 | 停新工作：只 submit/verify/handoff/release，报告未完成项 |
| `completed` | 项目已完成/归档 | 结束并报告；`update --status active` 只在用户明确要求时执行 |

连续 3 轮 timeout 且 nudge 已执行过，且 `session-guard` 通过，才允许结束会话；否则继续 follow。
项目有 `stalled: true` 或 `orphaned_claims` 时，协调者必须恢复而不是等（见 `recovery.md`）。

### 0.3.1 供给诊断：`enter.parallelism`（v1.16，并行度的真正瓶颈）

`enter` 返回 `parallelism: {claimable, claimable_count, promotable, bottlenecks, hint}`。
**并行度取决于「此刻有多少任务可领」，不是任务总数。** 两个会让它塌成 1 的形状：

| 字段 | 含义 | 必须做什么 |
|---|---|---|
| `claimable_count == 0` 且 `promotable` 非空 | 任务已解除依赖但仍停在 `proposed` | 立即 `python scripts/swarm.py refresh-readiness --project <P> --json` 把它们提升为 `ready`（宿主每 30s 也会自动跑一次） |
| `bottlenecks` 非空 | 单点闸门：一个任务挡住 N 个下游，图退化成一字队列 | **拆闸门**：把该任务 split 成可并行的子任务；或删掉下游的**假依赖**（只保留真实数据/决策依赖）。否则 agent 再多也只能排队 |

反模式：看到「没活干」就去 spawn 更多 worker 或催用户加客户端——供给没修，加多少都空转。
协调者每次 `enter` 后都应看一眼 `parallelism`；`bottlenecks[0].blocks >= 3` 视为必须处理的串行化缺陷。

### 0.4 会话结束硬门（v1.2 → v1.3 先入后出）

**不许「自己任务做完了」就默默结束。** 每轮循环末尾 / 会话结束前必须跑：

```bash
python scripts/swarm.py session-guard --project <P> --agent <A> --assert --json
```

- 退出 0（`may_end: true`）只发生在项目 `completed`/`archived`：可以结束并报告。
- **先入后出（v1.3）**：项目 `created_by`（首个入群者 / owner）必须最后退出。即使项目已完成，
  只要还有 `active_peers`（其他非 stale Agent）在跑，owner 的 `session-guard` 仍是 `may_end=false`
  → 继续值班/收尾，直到 peer 退出或静默；确认它们不会再回来时，才用
  `session-guard --force` 提前收口并在报告里写明原因。其他 Agent 正常按 `may_end` 退出。
- 退出 5 `SESSION_NOT_SAFE`（`may_end: false`）时**禁止结束**，按返回的 `next_actions` 做：
  ① 有活认领 → 完成并 `submit`，或 `handoff` + `release` 后交接；
  ② 有可领任务 / 未完成任务 / 未验交付 → 继续 `enter --follow --claim` 或做验证；
  ③ 项目仍未完成但你没活 → 写 `handoff`、`release`，向用户报告「蜂群仍在进行，需要保持客户端在线」，
  **不要声称完成、不要置 `completed`**；
  ④ 项目已 stalled（无人推进）→ 协调者接管过期认领，或补齐交付后过 §9 完成门；
  ⑤ 你是 owner 但还有 `active_peers` → 继续值班（收尾/验证/汇总），等它们退出。
- 结束前把 `session-guard` 的输出（`may_end`、`active_peers`、`next_actions`）写进最终报告，
  作为「为什么可以结束」的证据。
- 入群顺序即退出顺序：`enter` 会返回 `first_entrant` / `is_first_entrant`；你是第一个入群者时，
  默认承担协调者/收尾者职责（§3 的 1 协调者 + M worker 也以你为中心）。

### 0.5 人工审批门（v1.4：一次一问 + 可合并）

`needs_approval` 任务和高风险动作，**问用户之前必须先过单点审批门**：

```bash
# 先登记（同链路多个待批任务用 --also 合并成一次提问）
python scripts/approval.py ask --project <P> --task T-007 --also T-008 --agent <A> \
  --summary "P003 成片完成并通过独立 QC；批准后按文档用 Spreado 发布到抖音（含 AI 声明）。是否批准？" \
  --ttl 1800 --json
# 有其它待答问题 -> APPROVAL_PENDING：闭嘴等待，不要再问用户
python scripts/approval.py status --project <P> --json
# 用户答复后记录（批准=批量 ready，拒绝=批量 cancelled；重复答复会报 APPROVAL_ALREADY_ANSWERED）
python scripts/approval.py answer --project <P> --task T-007 --decision approve \
  --agent <A> --by "user:jack" --note "同意发布" --json
```

硬规则：① 同一项目同一时刻只允许**一个**待用户答复的问题；② **审批任务必须先 claim 再问**
（`needs_approval` 任务 v1.5 起可 claim，claim 者独占提问权；没 claim 的 ask 会被 `CLAIM_REQUIRED`
拒绝，别人持有会被 `CLAIM_TAKEN` 拒绝）；③ 先 `ask` 再问，`APPROVAL_PENDING` 就等待，不重复提问；
④ 用户答复只由 claim holder 落盘，用户在别的客户端答复用 `--relay` 如实记录，不许替用户猜；
⑤ 批准只把任务推进到 `ready`，不替代实现/验证；⑥ 用户不答/要改方向用 `approval.py cancel`
释放单点；⑦ **问题纪律（v1.10）**：`--summary` 必须是单一可回答问题（以 `？/?` 结尾或
是否/能否句式）且 ≤100 词（CJK 逐字计）——陈述句、多问连发、超长汇报一律
`APPROVAL_SUMMARY_INVALID`（退出 2），问题要能到达人，而不是淹死在报告里。
详见 `protocols/approval.md`。

### 0.6 任务原子性与拆分（v1.5）

**发任务前先判断原子性；领到的大任务先拆再发。** 一个原子任务 = 一个可独立认领/执行/验证/交接的
工作包：`acceptance_criteria ≤6`、`outputs ≤4`、`estimated_cost ≤8`、objective 单一动作且不含
链式措辞。`validate_task.py create/update` 不满足会返回 `NON_ATOMIC_TASK`（退出 2）；
只有用户明确要求时才 `--allow-non-atomic --reason "..."`（留痕）。

```bash
# 领到偏大/多独立步骤的任务：先 claim（原子归属），再拆成子任务发布
python scripts/claim_task.py claim --project <P> --task T-010 --agent <A> --client <client> --json
python scripts/validate_task.py split --project <P> --task T-010 --file children.json --agent <A> --json
# 父任务 -> blocked（notes 记 split into T-0xx）并释放 claim；子任务各自 T-### 进入任务市场
```

- 任务粒度示例：**人工审核**、**发布视频**、**生成分镜**分别建独立任务，不要合并；
  人工审核/发布这类 gate 任务也必须先 claim，由 claim 者独占处理。
- `claim_task.py start` 发现非原子任务会返回 `TASK_NOT_ATOMIC`：先 `split`，不要硬做。
- 不要把"自己全做完"当默认：多步骤就拆，让蜂群并行。详见 `protocols/atomicity.md`。

### 0.7 无需处理、验收轮次与崩溃恢复（v1.10）

- **dropped（无需处理）**：领到任务后查明"没活可干"——请求不可复现、与已完成工作重复、
  看板已覆盖——用 `claim_task.py drop --task <T> --reason "<为什么没人需要做>"` 静默关单
  （claim 归档、任务置 `dropped`、原因进 notes 与 `task.dropped` 事件；不产交付、不打扰用户）。
  同伴有异议时 `validate_task.py transition --task <T> --to ready --reason "<为什么重开>"` 重开。
  **只有持单者能 drop**；release 是"我做不了/要让位"，drop 是"这事不需要做"——不要混用。
- **验收轮次预算**：同一任务被拒交付达到 `defaults.max_verify_rounds`（默认 3）轮后，
  再 submit 返回 `VERIFY_ROUNDS_EXHAUSTED`（退出 5）——不再无限返工，改为升级人工：
  `transition --to needs_approval` + `approval.py ask`，或 drop/cancel 关单。最后一轮提交时
  会有 `budget.warning` 事件提醒全群。
- **崩溃恢复**：`split`/交付 `submit` 这类多步写会先落 `<project>/.pending/` 意向日志；
  进程若中途崩溃，`swarm.py status` 会列出 `stale_intents`，任何 Agent 可跑
  `swarm.py recover --project <P>`：任务已到预期终态 → 只清日志；否则回滚该命令留下的
  孤儿文件。对等蜂群没有中央看门狗——见到 stale_intents 就顺手 recover。

### 0.8 预规划竞选制（v1.12）

空项目第一个客户端 `enter` 时自动开启 campaign（默认 120s；`election.mode=off` 或
`campaign_window_seconds=0` 关闭）。竞选期**只能写 platform，不能建任务/改 goal/claim**：

0. **法定人数（quorum，按参选者计算）**：控制台分发时会把「这次点了哪些客户端」写进
   `~/.agent-swarm/dispatch/latest.json`；开表时读这份应到名单，算出
   `quorum = floor(2/3 × 应到人数) + 1`（要求**大于 2/3 的客户端提交了参选方案**）。
   注意：**入群 ≠ 参选**。只 `enter` 不交 platform 的客户端不算参选者，
   没到 2/3 就一直等（每 `quorum_poll_seconds` 顺延一次，发 `election.waiting`），
   **满 `campaign_max_seconds`（默认 900s = 15 分钟）仍不足 2/3 → 终止项目**：
   `project.status=paused`、`election.phase=aborted`、事件 `election.quorum_failed`，
   `wait_status=quorum_failed`。不降级封盘。
   `enter` 在竞选期会返回 `required_action=submit_platform`（带命令、进度、截止时间）——
   **看到它就先交 platform，别去领任务**。
   只有一份 platform 且没有应到名单时才按 `single_client` 封盘（事件 `election.skipped`）。
   手工运行（没有分发记录）时退回按时间窗口封盘。

1. 入场返回 `wait_status=campaign` → 读 `election` 字段，写一份
   `platform-<client>.json`（目标 outcomes/验收/约束、≤9 个原子任务草案、≤300 字理由）；
   `python scripts/swarm.py election platform --file platform.json --project <P> --agent <A> --client <C>`
2. campaign 截止后进入 voting；有合法 platform 的客户端各投 1 票：
   `python scripts/swarm.py election vote --for <client> --project <P> --agent <A> --client <C>`
3. 截止后封盘：`PROJECT.planner/planner_client` 落定；当选者入场拿到 planning lease，
   读全部 platform、整合去重/目标并集/依赖重构，建任务后用
   `python scripts/swarm.py election finish --sources <c1,c2,...>` 进入 execution。
4. 非 planner 在 integrating 期间只等待；execution 后正常 `enter --claim`。迟到者（campaign
   截止后入场）没有投票权，直接 follow，不要假装重开选举。
5. 选项：`enter --no-election` 创建时关闭；`AGENT_SWARM_ELECTION=off` 全关；重选举只在
   规划发布前（planner client stale），platform 跨轮继承；发布后 planner 死亡只转移
   attention/closure，不重写规划。

竞选期 `validate_task.py create` / `update --goal-file` 返回 `ELECTION_IN_PROGRESS` 是协议门，
不是故障；不要绕过。详细规则见 `protocols/planner-election.md`。

### 0.9 一次输入自动分发（v1.13）

安装后第一次运行 `init_swarm.py init` 会提示选择要参与的客户端（非交互安装可加
`--no-input-setup`）；配置写在 `~/.agent-swarm/input/clients.json`，之后可手工增删/禁用客户端，
运行 `python scripts/swarm.py input validate` 校验。

桌面客户端必须先选对项目目录，并把权限切成**完全访问**；CLI 使用等价的自动批准参数/配置。
`launch --working-directory` 必须与客户端打开的项目目录一致，join 会校验，否则
`INPUT_WORKDIR_MISMATCH`。

入口客户端**创建项目后自动**创建 launch 并分发（v1.13.8 起默认开启，无需手工执行
`launch`；`input.auto_dispatch=false` 可关闭，`input.auto_dispatch_targets=[...]` 可限定目标）。
手动 launch 仍可用于重试/定向分发（goal 文件必须是用户原文）：

```bash
python scripts/swarm.py launch --goal-file <goal.txt> --client <client> \
  --agent A-<client>-<host> --project <P> \
  --working-directory "<当前项目/工作目录>" --json
```

已启用的桌面客户端由 Input Broker 通过 UI Automation 注入 **用户原始 goal**（前缀
`/agent-swarm `，与用户手输完全一致）；CLI 客户端直接启动并传同一段 goal。各客户端按 goal
进入同一项目，broker 以项目里的 `agent.joined` 事件（或显式 join ack）判定 JOINED。

> 旧版本注入的是 `/agent-swarm --join L-...` 短令牌；v1.13.5 起默认改为转发 goal 原文——
> 否则客户端里看到的输入内容与用户输入不一致，预规划/竞选依据也会失真。
> 兼容路径：客户端仍可显式执行 `input join` 写 ack（`--entry-prompt` 可自定义）。

> agent id 只能用字母/数字/连字符（如 `A-claude-host`）；不要用 client id 的下划线，
> 否则核心 `AGENT_ID_RE` 会拒绝。入口 prompt 生成时把 `claude_code` 转成 `claude-code`。
> `--working-directory` 必须与 launch 记录一致（通常是当前项目根目录）；broker 会拒绝
> `INPUT_WORKDIR_MISMATCH`，避免客户端在错误目录里加入。

```bash
python scripts/swarm.py input list
python scripts/swarm.py input probe --client dsh
python scripts/swarm.py input status
```

查看某次 launch 的逐客户端状态用 `input status --launch <L>`；`dispatch` 可重试未加入目标。

桌面注入依赖可选 `uiautomation` 包（`pip install uiautomation`）；未安装时桌面客户端显示
`SKIP_UNSUPPORTED`，不影响 CLI 和手动输入。发送成功不等于加入成功：只有共享盘出现 join ack
才算 `JOINED`；不要重复注入已 JOINED 的客户端。

### 0.10 让位与续接（v1.14）

**你的算力是 LLM。** 被限流（429）或余额耗尽（402）时你会直接停下，但任务和租约还在你手里。
所以有三条硬规则：

1. **续租即检查点**：`claim_task.py renew --task T --checkpoint-file ckpt.json`。
   不带检查点的 renew 会被标记，连续 3 次直接 `CHECKPOINT_REQUIRED` 拒绝。
   检查点必须能让别人**不问你**就继续：`done` / `remaining` / `next_step`（带文件:行）/
   `workspace` / `do_not_redo`。
2. **状态不行就让位**（不要硬撑到租约过期）：
   ```bash
   python scripts/handover.py yield --project P --task T --agent A \\
     --reason rate_limited|quota_exhausted|model_error [--file ckpt.json]
   ```
   没有检查点不让位（`HANDOVER_INCOMPLETE`）。`rate_limited` 可用 `--resume-after 600`
   保留优先回抢权。
3. **接手就续做**：
   ```bash
   python scripts/handover.py take --project P --task T --agent B
   ```
   返回 `resume_brief` / `next_step` / `workspace.dirty_files` / `do_not_redo`，
   按 `next_step` 直接干，**不要重跑 `done` 里的事**；接手第一件事是写自己的检查点。

协调者：每轮 `enter --follow` 时顺手跑一次 `swarm.py watchdog`（或 `--dry-run` 先看），
把"检查点过期的活 claim"代抛出去——**余额耗尽的 Agent 自己报不了，必须有人代抛**。

同任务被让位 2 次会记 `task.at_risk`，第 3 次返回 `YIELD_LIMIT_REACHED`：先拆任务，不要再弹。
细节与不变量 I11–I15 见 `protocols/handover.md`。

## 1. 为什么"同样的输入"能自动汇合

```
goal_key = sha256(normalize(goal文本))[:16]      project_id = "P-goal-" + goal_key[:12]
```

`normalize` = NFKC → 去首尾空白 → 小写 → 空白折叠 → 去尾部标点。所以同一段文本得到同一
`project_id`，`enter` 幂等（先到 `created`、后到 `joined`；并发时 `mkdir` 只一个成功）；
入场异步（后到者看到当前任务板，不重做已完成、不重复领已认领）；领任务随机+抖动+原子裁决；
改写文本 → 不同项目（**最常见的蜂群分裂原因**）。`search/create/join` 只用于显式控制的高级场景。

**v1.10 同一产品的不同说法会汇合**：若两段 goal 都含同一个 6–10 位数字产品/批次号
（如 `06110102`），且短文本的大多数字符相邻对出现在长文本里（含率 ≥50%），`enter` 会以
`matched_by=goal_code` 加入已有项目，而不是新建一个空项目。所以「06110102折叠沙发床抖音带货视频」
与「P005 折叠沙发床 06110102 抖音带货视频」和完整目录 prompt 是同一个 `project_id`；
产品号不同（如 `07000000`）或只说"做个视频"这类泛化描述不会误合并。`swarm.py duplicates`
也会把共享产品号的项目标成重复组并给出 canonical。

## 2. 共享状态：五个通道，别混用

| 通道 | 存什么 | 可信度 | 入口 |
|---|---|---|---|
| 任务板/认领 `board/tasks`、`board/claims` | 任务状态、执行权、租约、fencing | **唯一权威**，只能经脚本改 | `validate_task.py`、`claim_task.py` |
| 事件 `board/events` | 追加式审计与进度 | 只追加、不可编辑 | `publish_event.py` |
| 短上下文 `board/notes` | 短发现、失败教训、patch 摘要、CLAIM | 只读共识，**不是认领** | `board.py` |
| 信息素 `board/pheromone` | 带证据的评分信号（衰减） | 只影响评分 | `score_tasks.py pheromone` |
| 共享 OpenViking | 跨客户端共享的经验/踩坑/检索索引（一个蜂群一个 OV 服务） | 跨客户端复用；advisory，非任务状态 | `search` / 写入 |

`board.py` 纪律（源自 Agensh shared-context board）：

- 五类：`FACT`（确认事实）、`OBSERVED`（观察）、`FAIL`（被证伪的假设，**价值最高**：阻止同伴
  重复浪费时间）、`CLAIM`（正在做什么，advisory，默认 1h 过期）、`PATCH_SUMMARY`
  （修好了什么，必须 `files= | idea= | evidence=`）。
- 上限：普通 100 字符、PATCH_SUMMARY 300（超长截断并标 `truncated`）；长内容用
  `--detail-file`，同伴用 `board.py unfold --labels N-000123` 展开。
- `FAIL` 失效同作者同 delegation 的最新 PATCH；新 patch 继承 `local_failures`。
- `PATCH_SUMMARY` 的 `evidence=` 必须具体：`pending`/`should work`/`未验证` 等会被拒
  （`EVIDENCE_PLACEHOLDER`）；含 `passed/verified/confirmed/…` 强标记才算 verified checkpoint。
- 全历史布尔检索：`board.py grep --words '(timeout|lease)&fencing' --types FAIL|FACT`
  （`&` 优先于 `|`，括号分组，空格字面；上限 500 条）。
- **board `CLAIM` 不是执行权**：执行权只属于 `claim_task.py` 的 claim/lease/fencing。
  一条 note 一个"同伴需要知道的结论"，没有结论就不写。

## 3. 多 Agent 扇出（核心）

每个客户端不是出 1 个 Agent，而是 1 协调者 + M worker（M = `min(slots_free, 可领任务数)`）。
协调者：`swarm.py agents --project <P> --json` 看容量（`defaults.max_agents_per_client` 默认 4，
协调者算 1；`last_seen` 超 `agent_stale_seconds` 默认 900s 不占槽位）→ 用本客户端原生子 Agent
能力派生 worker（`--role worker --parent-agent A-<client>-<host>`，id `A-...-w<N>`；初始任务用
填好的 `templates/worker/WORKER_PROMPT.md`）→ 自己领 1 个任务并负责监控/补位/验收/汇总。
worker 循环：`enter --role worker --follow 60 --claim --pick random --jitter-ms 300` →
`board.py snapshot` → `start` → 干活 → `renew` → `submit`（**自动释放 claim / 交棒）**→ 立即领下一个任务；
被拒任务回 `ready`，需要返工就重新 claim；连续 3 轮没活退出；
`LEASE_LOST` 立即停写。**worker 不规划、不建任务、不验证自己的任务。** 验收优先级：
另一个客户端的 Agent > 同客户端其他 worker > 协调者；自我验证只允许低风险并必须标注。
没有子 Agent 能力时单 Agent 工作并写 `degraded: no sub-agent capability`，不要假装派了 worker。
细节见 `protocols/worker-fanout.md`、`reference/worker-adapters.md`。

## 4. 核心原则

1. 用户只提目标、反馈、审批高风险操作；任务创建/分配/依赖/轮次由 Agent 自主完成。
2. 所有参与者共用同一套项目/任务/事件/交付协议，不靠"模型自己翻译"。
3. 认领、版本、关键状态转换必须由脚本原子保证，不靠模型自觉。
4. 先读共享环境再行动；优先复用已有研究/决策/失败记录（`board.py snapshot` + `grep`）。
5. 结论区分**已验证事实 / 推断 / 未验证假设**；完成声明必须关联真实产物 + 验证证据。
6. 允许动态生成任务，但必须去重、查依赖、受预算约束；不假设别的客户端会醒来。
7. 不绕过权限、不隐瞒失败、不把临时状态写进长期记忆。

## 5. 共享环境（home）

解析顺序：`--home` > `AGENT_SWARM_HOME` > `~/.agent-swarm.json:home` > 已存在的 `<cwd>/.agent-swarm`
> `~/.agent-swarm`（不会默认落进 skill 目录）。本机模式零配置；跨机器见 §12。共享盘只放状态
（PROJECT.json、board/、agents/、artifacts/、delivery/…），产物也在共享盘上，任意机器可重算 hash；
项目里只存 id 与相对路径。

```text
<home>/projects/<project_id>/
├── PROJECT.json            # 目标、策略、goal_key、版本、policy.deadline_at
├── board/tasks/ board/claims/          # 权威：任务与执行权
├── board/events/                       # 追加事件 <日期>.jsonl
├── board/notes/ board/cursors/         # 短共享上下文（不可变）+ 每 agent 未读游标
├── board/pheromone/ agents/            # 评分信号 / 参与者状态
├── research/ decisions/ handoffs/      # 跨机器共享的知识
├── artifacts/ tests/ delivery/         # 真实产物、测试证据、交付验收
└── GOAL.md PLAN.md templates/          # 人类可读目标、兼容模板
```

信息分层：目标层（版本化）、协作状态层（受控转换）、环境痕迹层（追加事件）、上下文层（短 notes +
游标）、交付层（版本控制+delivery）。**任务状态与真实产物分开**；事件只追加；公共信息不手改；
认领只走脚本。

## 6. 截止期三档降级（`policy.deadline_at`）

```bash
python scripts/swarm.py deadline --project <P> --set 2026-11-01T08:00:00Z --agent <A> --json   # UTC
python scripts/swarm.py deadline --project <P> --clear --agent <A> --json
python scripts/swarm.py deadline --project <P> --json                                        # 只读
```

`enter`/`swarm.py status` 返回 `deadline: {defined, phase, remaining_seconds, notice, deadline_at}`。
判定阈值：`final` 为剩余 ≤300s；`delivery` 为剩余 ≤2700s（长任务）。总时长 ≤2700s 的短任务，
delivery 与 final 同为 300s、final 优先，因此**短任务实际只经历 normal → final 两档**。

| phase | 允许 | 禁止 | 应对 |
|---|---|---|---|
| `normal` | 全部 | — | 正常探索/实现 |
| `delivery` | 认领、实现、集成、submit/verify/handoff/release | 默认禁止新建新功能任务（`PHASE_RESTRICTED`；确需 `--allow-delivery-task`） | 只做集成/收尾：端到端冒烟、把已完成工作 submit/合并 |
| `final` | submit/verify/handoff/release/读命令 | 新 claim、新 create（`BUDGET_EXHAUSTED`） | 尽快落地已有工作，写未完成/未验证清单 |
| `expired` | 只读 + 报告 | 一切写操作 | 报告最终状态，不伪造完成 |

截止期是共享事实（任何 Agent 可读，只有协调者/规划者改）；`delivery` 后不派新功能，
未提交/未合并不算完成；预算耗尽不等于失败，停在 `final` 也要如实披露；没有 deadline 的项目
行为完全不变。

## 7. 九阶段协议（进入阶段前读对应文件）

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
| — | 短共享上下文（note/read/snapshot/grep/unfold） | `protocols/shared-context.md` |
| — | 人工审批门（一次一问/合并审批/答复落盘） | `protocols/approval.md` |
| — | 让位与续接（检查点/yield/take/看门狗） | `protocols/handover.md` |
| — | 任务原子性与拆分（拆大任务/审批任务归属） | `protocols/atomicity.md` |
| — | 信息素 / 扇出 / OpenViking | `protocols/pheromone-and-exploration.md`、`worker-fanout.md`、`openviking-swarm.md` |

去重 `0.6×文本相似 + 0.4×outputs Jaccard`（strict/warn/off）；评分
`Σw⁺(能力,优先级,紧急度,收益) − Σw⁻(成本,负载)` + 信息素 boost；探索比例
discovery 70% / design 50% / implementation 25% / integration 15%。细节以协议文件为准。

## 8. 硬约束与错误码

| 约束 | 违反时 | 正确做法 |
|---|---|---|
| 入场必须用 `enter`（同一 goal 文本） | 各自 `create` 出多个项目 | `discover_project.py enter` |
| 认领必须原子 | 自己写 claim 文件 | `claim_task.py claim` |
| 状态只能合法转换 | 手改 JSON | 脚本 / `transition` |
| 完成必须有已验证交付 | 直接改 completed | `validate_delivery.py verify` |
| 项目完成必须过完成门 | 有未完成任务/活认领/待验交付时置 completed | `PROJECT_NOT_COMPLETE`：先收尾或 `--force --reason` 显式覆盖 |
| 完成后项目只读 | 继续在 completed 项目里建任务/认领/提交 | `PROJECT_COMPLETED`：先 `update --status active` 显式重开（用户确认） |
| 不许带着活认领结束会话 | 任务卡在 in_progress、其他客户端永远等 | 结束前 `swarm.py session-guard --assert` 通过；否则 submit 或 handoff+release |
| 先入后出 | 首个入群者先退出、留下还在跑的 peer | owner 必须等 `active_peers` 退出/静默后再收口；紧急才 `session-guard --force` 并报告 |
| 人工审核/发布等 gate 任务是独立任务 | 做完上一个就去弹审核、多客户端各自问用户 | 独立建任务 + 先 claim（v1.5 后 `needs_approval` 可 claim），只有 claim 者能问用户 |
| 任务必须原子 | 一个任务里混多步骤、自己全做完 | `NON_ATOMIC_TASK` / `TASK_NOT_ATOMIC`：用 `validate_task.py split` 拆成子任务再发布 |
| 审批一次一问 | 多个客户端各自弹「是否批准」 | 问用户前先 claim 审批任务并 `approval.py ask`；`APPROVAL_PENDING` 就等待 |
| 交付证据必须具体可查 | `TBD`/`未验证`/`应该可以` 糊过去 | `EVIDENCE_INVALID`：改路径/行锚/sha256/exit code/测试命令 |
| 产物真实可校验 | 只写总结 | `artifacts/` + sha256 + 测试输出 |
| 事件只追加 | 编辑 events/*.jsonl | `publish_event.py emit` |
| 依赖无环且已完成 | 跳依赖抢任务 | 先完成/拆分依赖任务 |
| 公共决策留痕 | 口头一致 | `publish_event.py decision` |
| 高风险操作授权 | 直接部署/付款/删数据 | `needs_approval` + 用户批准 |

退出码：`0` 成功 · `2` 用法/校验/验收失败 · `3` 冲突 · `4` 未找到/环境不可用 ·
`5` 权限/预算/审批 · `6` 内部错误。`--json` 是稳定接口。

| 错误码 | 动作 |
|---|---|
| `CLAIM_TAKEN` / `LEASE_EXPIRED` | 换任务；查产物/交接后再 `claim --takeover` |
| `HOLDER_STILL_ALIVE` | 持有者过期后仍有心跳＝在干活不是死了：等它/沟通；确需强抢 `takeover --force` 并写明证据 |
| `LEASE_LOST` | 立即停写，读交接记录 |
| `VERSION_CONFLICT` | 重读最新版本后重做 |
| `DEP_UNSATISFIED` / `DEP_CYCLE` / `DEP_FAILED` | 完成依赖/修环/重新规划 |
| `DUPLICATE_TASK` | 复用原任务或缩小范围 |
| `BUDGET_EXCEEDED` / `PHASE_RESTRICTED` / `RETRY_EXHAUSTED` | 停新增低价值工作/缩小/转交；final 阶段拒绝属正常 |
| `EVIDENCE_INVALID` / `EVIDENCE_PLACEHOLDER` | 证据不可复核：补具体路径/行锚/hash/测试命令，或重写 patch 证据 |
| `ACCEPTANCE_UNMET` | 按失败证据返工，不要绕过 |
| `PERMISSION_DENIED` / `AGENT_NOT_FOUND` | 换 Agent 验证/请求授权；先 enter/join 注册 |
| `PROJECT_ARCHIVED` / `PLANNING_LEASE_HELD` | 按归档原因回规范项目并报告；别人规划时只 follow |
| `PROJECT_NOT_COMPLETE` | 项目还有未完成工作：按 `blockers` 收尾；只有用户明确要求才 `--force` |
| `PROJECT_COMPLETED` | 项目已完成只读：结束并报告；重开需用户确认后 `update --status active` |
| `SESSION_NOT_SAFE` | `may_end=false`：按 `next_actions` 继续，不要结束会话 |
| `APPROVAL_PENDING` | 已有待用户答复的审批（或该任务在等答复）：不要重复问用户，等 holder 答复/过期 |
| `APPROVAL_ALREADY_ANSWERED` | 用户已经答复过：读记录按 decision 继续，不要重复追问 |
| `APPROVAL_NOT_OWNER` | 你不是提问者：让 requester 落盘，或用 `--relay` 如实声明用户在别的客户端答复 |
| `APPROVAL_NOT_PENDING` / `APPROVAL_NOT_FOUND` | 任务不在可审批状态/没有审批记录：不要为它提问，先 `ask` 或检查任务 |
| `APPROVAL_EXPIRED` | 提问已过 TTL：重新 `ask` 后再请用户确认 |
| `APPROVAL_SUMMARY_INVALID` | 提问不是单一问题/超过 100 词：改写成一句可回答的问题（v1.10 §0.5⑦） |
| `NON_ATOMIC_TASK` / `TASK_NOT_ATOMIC` | 任务太大/多步骤/不够独立：用 `validate_task.py split` 拆成子任务；不要硬做 |
| `CLAIM_REQUIRED` / `CLAIM_TAKEN`（审批） | 审批任务还没有 owner / 已被别人 claim：先 claim 或等待，不要没认领就问用户 |
| `VERIFY_ROUNDS_EXHAUSTED` | 该任务的验收轮次用完（默认 3 轮被拒）：升级人工（`transition --to needs_approval` + `ask`）或 drop/cancel；不要再交第 4 次（v1.10 §0.7） |
| `LOCK_TIMEOUT` | 退避重试一次；持续失败报告阻塞 |

## 9. 安全、预算与完成判定

遵守客户端与项目权限，不绕过平台限制、不访问未授权数据。发布/付款/改价/退款/删关键数据/部署
必须 `needs_approval`，并且必须经 `approval.py`（§0.5）单点向用户确认——**同一项目同一时刻只问一次**，
批准只把任务推进到 `ready`，不替代实现/验证。到预算或截止期按 §6 降级，整理成果与剩余问题。
凭据不进共享盘；发现明文密钥落盘要主动提醒。

项目完成 = 用户目标验收条件全部满足 + 关键交付物存在且验证 + 无未解决关键阻塞 +
风险/限制/未完成项已披露 + 交付索引与运行说明已生成（不是"所有任务都标完成"）：

```bash
python scripts/validate_task.py lint --project <P> --json          # 必须无 errors
python scripts/swarm.py status --project <P> --json                # completion.ready 必须 true
python scripts/discover_project.py update --project <P> --status completed \
  --reason "验收条件全部满足" --agent <A> --json
```

**完成门（v1.2，脚本强制）**：`update --status completed` 会检查
`completion_blockers`——有未完成任务（proposed/ready/claimed/in_progress/review/blocked/failed/
needs_approval）、活认领、`submitted` 待验交付时返回 `PROJECT_NOT_COMPLETE`（退出 2），
列出每个 blocker；只有用户明确要求「就这样收尾」时才允许 `--force --reason "..."`（事件记录 forced）。
置 completed 后项目**只读**：任何客户端再 claim/create/submit 都得 `PROJECT_COMPLETED`；
已过期/孤立的旧认领用 `release` 收尾。需要继续时由用户确认后
`update --status active --reason "重开原因"`。

`validate_delivery.py` 六项检查（见 `protocols/verification.md`）必须全过；第六项证据质量门拒绝
`TBD`/`未验证`/`应该可以`/无锚点证据（`EVIDENCE_INVALID`），且 `--by` 必须是已注册 Agent、
`result_path` 指向的文件必须存在。验证者不替你跑命令：`tests[]` 的 `exit_code` 真实性由提交者负责。

## 10. OpenViking、跨机器、每轮结束

- **OpenViking（共享，推荐）**：一个蜂群共用一个 OV 服务 + 同一租户 key；各客户端在
  `viking://resources/agent-swarm/<goal_key>/` 写 `README.md`、`presence/`、`experience/`、
  `research-index.md`，把已验证经验/研究索引共享给所有客户端；跨机时所有客户端连 OV 主机的内网
  URL，不要每台再起一个 OV。开工前先查共享盘再查共享 OV；验收通过后回写经验。**OV 是
  last-write-wins，禁止**当任务板/锁/claim 存储（没有原子认领）。OV 不可用/客户端未配置就降级，
  不要伪造写入。配置见 `reference/openviking-shared-setup.md`，协议见 `protocols/openviking-swarm.md`。
- **跨机器（可选/预留）**：各机器挂同一共享网络盘 + `AGENT_SWARM_HOME`，首次加入前跑
  `swarm.py verify-share --home <path> --concurrency 4 --json`，按其 `recommendations`
  （stale_lock/lease/poll 间隔）写 `swarm.config.json`；自检失败说明该盘不适合做蜂群状态，
  继续用本机模式。共享环境不能唤醒已关闭客户端。详见 `reference/cross-client-setup.md`、
  `protocols/cross-machine.md`。客户端没有 Python 时降级：仍用同一 goal 文本与原子 claim 文件，
  但必须声明 lint/hash/状态机校验未验证。
- **监控（可选，只读）**：`swarm_monitor.py sync/serve/eval` 把文件采集到本机 SQLite，
  大屏看客户端/蜂群/Agent/任务池/归属/进度/评分卡；SQLite 不参与 claim/verify，挂了不影响蜂群。
  用法见 `reference/monitor.md`。
- **每轮结束**：写产物与证据 → 更新任务/交付/交接 → emit 必要事件 → 有结论就 `board.py note`
  → 去重后登记新任务 → `renew` 或 `release` → 再 `enter --follow` 找下一项（等不到先按 §0.3
  nudge 做一轮，不要空转/退出）→ 经验写共享 OV → 协调者停止自己派出的 worker 并确认没有遗留
  活认领（`swarm.py agents` + `status`）→ 若要结束会话，必须 `swarm.py session-guard --assert`
  通过（§0.4），否则继续循环或 handoff 后明确报告「蜂群仍在进行」。

## 11. 上下文纪律（渐进披露）

- 本 SKILL.md 是**路由**不是全集：只在进入某阶段时读对应 `protocols/*.md`，不要一次全读。
- 长输出落盘（`artifacts/`、`tests/`），会话里只引用路径+摘要；`board.py note` 只写短结论。
- 需要同伴的失败教训先 `board.py grep --types FAIL`，不要重跑别人已证伪的路径。

**记住：你的目标不是"看起来在协作"，而是每个任务都有可追溯的认领、可复现的产物和可验证的验收。**
