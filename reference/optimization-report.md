# v1.1–v1.2 优化报告：参考 microsoft/Agensh 的蜂群机制改造 + 真实运行缺陷修复

> 目标：以 [microsoft/Agensh](https://github.com/microsoft/Agensh)（*A Decentralized, Scalable
> Multiagent Harness*，MIT）为参照，优化 agent-swarm skill。
> 方法：先把 Agensh 全部 107 个文本文件下载到 `D:\Agensh` 精读（3 份带 `file:line` 证据的研究
> 笔记：`.research/notes/agensh-board.md`、`agensh-agent.md`、`current-audit.md`），再对现有 skill
> 做只读审计，最后按「可移植性」逐条决定采纳/改造/拒绝并落地 + 测试。
> v1.2 追加：真实运行事故（DSH 提前结束、其他客户端继续）复盘与修复，见 §7。

## 0. 结论速览

| 类别 | 数量 | 说明 |
|---|---|---|
| 采纳/改造落地 | 14 项 | 短共享上下文、证据质量门、截止期三档、空闲 nudge、原子独占写、事件限速豁免、稳定 `DEP_CYCLE`、验收条件占位词拒绝、verify 身份注册、doctor 真实校验、v1.2 完成门/结束守卫、v1.3 先入后出、v1.4 审批门单点化、v1.5 任务原子性/拆任务/gate 任务原子归属 |
| 明确拒绝 | 6 项 | MySQL 事件队列/dispatcher、ACP mid-turn 注入、成员表/operator、secret-service、语义去重、notes 写限流（理由见 §3） |
| 测试 | **397 个（`Ran 431 tests / OK`）** | 基线 151；v1.1 +66；v1.2 +17；v1.3 +10；v1.4 +21；v1.5 +13；v1.6–v1.11 +132（评审修复/监控/goal identity/活动判定/交棒） |
| 代码量 | tracked +1135/−336（v1.1）+ v1.2 增量 | 新增 `scripts/board.py` 1,527 行；v1.2 集中在 swarmlib/discover/claim/validate/swarm + `tests/test_completion.py` |

## 1. Agensh 机制 → skill 落点

| # | Agensh 机制（证据） | 判定 | 落点 | 验证 |
|---|---|---|---|---|
| 1 | 共享上下文板：5 类型 gist、100/300 字符上限、claim TTL、patch 替换、FAIL 失效、detail/unfold、2000 窗口、布尔 grep、未读游标（`board-service/shared_lessons.py:14-17,76-79,109-144,147-154,403-434`；`gquery.py:36-117`；`main.py:497-509,652-684`；`unfold.py:20-42`） | **采纳/改造** | `scripts/board.py`（note/read/snapshot/ack/grep/unfold）+ `schemas/note.schema.json` + `protocols/shared-context.md`；用「每 agent 游标文件 + 锁」替代 `/pending` 租约与 `shown` 账本，游标推进到扫描到的最大 raw id（修掉 Agensh 过期 CLAIM 不推进的副作用） | `tests/test_board.py` 30 项（上限 99/100/101、299/300/301；patch 替换；FAIL 失效；TTL；2001 文件窗口；并发 snapshot；坏文件降级；grep 优先级/词项上限） |
| 2 | 证据门禁：verifier 拒绝占位证据、截断后再校验（`board-service/verifier.py:15-56`）与 weak/solid 标记（`shared_lessons.py:26-33,157-166`） | **采纳并统一** | `scripts/validate_delivery.py` 的 `EVIDENCE_INVALID`：acceptance evidence 非空、非占位、非模糊、带具体锚点；`board.py` 的 `PATCH_SUMMARY` 用同一套占位词表（`EVIDENCE_PLACEHOLDER`） | `tests/test_evidence_gate.py` 10 项（占位/模糊/无锚点/篡改后 verify/result_path/未注册 verifier）；`test_board.py` 中 patch 证据矩阵 |
| 3 | 截止期三档提示：45m/5m 广播、idle/idle_delivery 文案（`prompts/deadline_45m.txt`、`deadline_5m.txt`、`idle*.txt`；`pbench_run.sh:61-69`） | **采纳/改造** | `PROJECT.json.policy.deadline_at` + `swarmlib.deadline_state`（normal/delivery/final/expired）+ `swarm.py deadline --set/--clear`；final 阶段 claim/create 硬拒绝（`BUDGET_EXHAUSTED`），delivery 阶段新建新功能任务默认拒绝（`PHASE_RESTRICTED`，`--allow-delivery-task` 放行） | `tests/test_deadline.py` 21 项（三档边界、短预算、final/delivery 硬规则、非法 deadline、无 deadline 零回归） |
| 4 | 空闲 nudge + 交付阶段 idle 文案（`prompts/idle.txt:1`、`idle_delivery.txt:1-4`） | **采纳/改造** | `enter --follow` 超时返回 `nudge {kind,text}`；SKILL §0.3 规定三档动作 | `test_deadline.py` 中 nudge kinds；SKILL 文案 |
| 5 | 原子归档/配置快照纪律（`agent/archive.py:58-109`、`harness_config.py:138-140,276-287`） | **部分采纳** | 采纳「独占创建必须原子」：`swarmlib.create_json_exclusive` 改为 temp+fsync+`os.link`（崩溃不会留半截 claim/agent/lease 文件）；拒绝「profile 快照锁」（无服务端、收益低于复杂度） | `tests/test_hardening.py::test_exclusive_create_is_atomic_and_leaves_no_temp_files` |
| 6 | 事件批处理/完成后再 ack（`dispatcher.ts:47-74,125-203`） | **不采纳（载体）**，采纳其限流语义 | 现有 events 已是 append-only + 限速；修正限速计数不把豁免事件计入配额 | `test_hardening.py::test_exempt_events_do_not_consume_rate_budget` |
| 7 | mid-turn 注入（DM/board 追加进 MCP 结果，`mcp_notice_shim.cjs:1-5,202-214`；`agents.txt:58-60`） | **拒绝** | 跨客户端没有统一 tool-result 包装层；伪造「turn 中投递」只会引入常驻进程。替代：每轮 `board.py snapshot` 在 turn 起点收未读；DSH 等有消息能力的客户端可自行用 send_message，但不写进协议 | `protocols/shared-context.md` 明确边界 |
| 8 | MySQL 事件队列 / dispatcher / UEM / ACP（`mini-router/src/*`） | **拒绝** | 无服务端、无外部事件源；现有 `publish_event.py` 已满足追加+限速+枚举；引入会重复事件层并带来 Node 依赖 | — |
| 9 | 成员表 / operator / 自报身份 = 认证（`board-service/main.py:28-36,156-169`） | **拒绝（伪安全）** | 文件系统权限是唯一边界；改为「`--agent` 自报 + 注册存在性校验」并明确非认证 | `board.py` `AGENT_NOT_FOUND`；`test_board.py` 未注册 agent 用例 |
| 10 | FORCED-WRITE nudge：本轮没发 gist 就二次提示（`dispatcher.ts:151-159`） | **弱化采纳** | 无 ACP 二次 prompt；`snapshot` 返回 `board_hint`（最近无 note 时提示发布），只提示不代写 | `test_board.py` board_hint 用例 |

## 2. 审计驱动、Agensh 之外的修复

对现有 skill 的只读审计（干净 HEAD `f3753e7` 复跑）发现的问题，与 Agensh 无关但同属「把靠自觉的
环节变成脚本强制」，本轮一并修掉：

| 编号 | 问题 | 修复 |
|---|---|---|
| P0-1 | 验收证据可伪造：evidence 可为空/`TBD`、`--by` 可为未注册 agent、`result_path` 不存在也能过 | evidence gate + verifier 注册 + result_path 存在性；任务 `acceptance_criteria` 占位词在 create/update 拒绝 |
| P0-2 | 并发 claim 绕过 `max_concurrency`（双进程实测都成功） | 容量检查与 `current_tasks` 追加移入 project 锁内，失败回滚 claim/任务/占位 |
| P1-4 | `enter` 重入把 `max_concurrency` 静默降为 1 | `--max-concurrency` 默认 None，未显式提供不覆盖 |
| P1-5 | `--follow` 心跳不刷新 `last_seen`，活跃等待者被判 stale | 心跳刷新 `last_seen`（保留 60s 事件去重） |
| P1-7 | `create_json_exclusive` 原地写，崩溃留半截 JSON 锁死项目 | temp + fsync + hard link 原子发布（无硬链接文件系统回退） |
| P2-1 | 事件限流把豁免事件计入配额 | 计数排除 `EVENT_RATE_EXEMPT` |
| P2-2 | 文档承诺的 `DEP_CYCLE` 实际是 `SEMANTIC_INVALID` 里的字符串 | 环检测返回稳定 `DEP_CYCLE` 错误码 |
| P2-3 | `doctor` 两个恒真检查，home 缺失仍「全绿」 | home 缺失/不可写 → `ok=false` 退出 2；schema 清单补 `note`、模块清单补 `board` |
| P1-2/P1-3 | `_build/CONTRACT.md` 不存在仍被当权威；README 测试数 151/134 漂移 | cli-reference 改「schema 是唯一权威」；README 数字与示例重写；事故复盘更新 |
| P2-4 | SKILL.md ~7,050 tokens 可下沉 | 重写为更紧凑的路由文档：新增三块机制仍与旧版字符数持平（13,512 → ~14,000 chars），细节全部下沉到 protocols |

## 3. 明确未采纳 / 推迟

| 项 | 原因 | 若要做的最小前提 |
|---|---|---|
| mid-turn 通知注入 | 无统一 tool-result 钩子；跨客户端不可靠 | 客户端提供 pre-tool hook 或消息 API |
| 事件队列 + ack 游标（Agensh 收件箱） | 现有 `publish_event.py tail` + follow 已够；重复机制 | 真实出现「事件被漏读」事故后再加 `inbox --cursor` |
| 归档 seal / manifest（`archive.py`） | 完成判定已由 lint + delivery verify 覆盖；seal 属于额外完整性层 | 跨机信任域需要更强封存时再加 `swarm.py seal` |
| notes 写限流（40/min） | 与批量测试/回放冲突；上限 + 窗口已控制成本 | 观测到刷屏后再复用事件限流配置 |
| 语义去重（强代码锚点） | 中文散文上误合并风险 > 收益 | 先积累 note 数据再校准 |
| 成员表/operator/secret-service | 文件模型无 ACL，服务端机制无法成立 | 需要隔离时用 OS 账户/共享盘 ACL |
| 在 verify 时真实执行 `tests[].command` | 验证者不应变成构建执行器（Agensh 也只做文本检查）；已有 result_path 存在性 + 证据门 | 需要时加 `verify --execute-tests`（显式 opt-in） |

## 4. 验证证据（可复现）

```text
$ python scripts/swarm.py doctor --json
{"ok": true, "command": "swarm.doctor", ..., "data": {"ok": true, "checks": [
  {"name": "schemas", "ok": true, "detail": "11 schemas loaded"},
  {"name": "templates", "ok": true}, {"name": "scripts_import", "ok": true}]}}
EXITCODE=0

$ python scripts/swarm.py verify-share --home <temp> --concurrency 4 --json
{"ok": true, ..., "checks": [mkdir_race winners=1, o_excl_race winners=1 content_match=True,
 replace_atomic, append_visible, latency median=2.81ms p95=4.47ms, mtime sub-second],
 "recommendations": {"stale_lock_seconds_min": 120, "lease_seconds_min": 300, "poll_interval_seconds": 5}}
EXITCODE=0

$ python -m unittest discover -s tests
Ran 217 tests in 268s
OK
EXITCODE=0
```

端到端 smoke（临时 home，`board.py` + `swarm.py deadline`）：

```text
board.note FACT        -> N-000001 admitted
board.note PATCH_SUMMARY files=…|idea=…|evidence=python -m unittest, 30 passed
                       -> N-000002 verified_checkpoint=true, detail sha256=fdc60347…
board.snapshot         -> unread 2, cursor 0 -> 2, board_degraded=false
board.grep "(stdlib|index)&board" -> total=2 returned=2 truncated=false
board.note evidence=pending -> exit 2 EVIDENCE_PLACEHOLDER（未落盘）
swarm.deadline --set +90min  -> phase=normal remaining=5400
swarm.deadline --set +2min   -> phase=final remaining=120
swarm.status                 -> deadline.phase=final
```

## 5. 兼容性

- 没有 deadline / 没有 board notes 的旧项目：行为与 v1.0 完全一致（新增 21 个 deadline 测试中
  专门有「无 deadline 零回归」用例；board 是独立目录，不参与任务/认领）。
- 旧交付若 evidence 是「无锚点散文」会被新的 `EVIDENCE_INVALID` 拒绝——这是有意的破坏性修正，
  迁移方法见 README「交付被 EVIDENCE_INVALID 拒了怎么办」。
- `create_json_exclusive` 的 hard-link 路径在 NTFS/ext4 正常；FAT/SMB 无硬链接时回退到
  `O_CREAT|O_EXCL` 直接写（独占仍成立，崩溃原子性降级）。
- `schema` 唯一权威：旧的 `_build/CONTRACT.md` 引用已从 cli-reference 移除；schema 描述中的
  `CONTRACT §x` 仅作历史来源注释。

## 6. 复现与再研究

```bash
# 研究材料（本地，不随 skill 发布）
.research/notes/agensh-board.md     # 共享上下文板 + 事件路由精读（1118 行，file:line 证据）
.research/notes/agensh-agent.md     # agent 循环/预算/截止期精读（922 行）
.research/notes/current-audit.md    # 现有 skill 审计（572 行，P0/P1/P2 + 复现命令）
# Agensh 源码副本
D:\Agensh                            # 107 个文本文件（demo/ 与 PDF 未下载）

# 回归
python -m unittest discover -s tests -v
python scripts/swarm.py doctor --json
python scripts/swarm.py verify-share --home <temp> --concurrency 4 --json
```

## 7. v1.2：真实运行事故驱动的修复（2026-11-01）

### 7.1 现象

本机真实蜂群运行中，DSH 客户端先「结束」了它的任务/会话，其他客户端（claude/workbuddy/zcode）
仍在继续执行；另一项目里 DSH 领了 `T-005` 后直接停止，claim 未 release，项目卡死；所有客户端
最终失联后，项目仍 `active` 且无人提示「停滞」。

### 7.2 证据（真实 home 只读复制后实跑，未改动用户数据）

- `P-goal-3b8f680ba663`：仍有 `T-005 in_progress`（活认领）+ `T-006 proposed` + `T-007
  needs_approval` 时，`update --status completed` **exit 0**（无任何前置校验）。
- 完成后再 `validate_task.py create` **exit 0**，新建出 `T-009`。
- `enter` 一个 `completed` 项目返回 `action=joined, wait_status=blocked`，不会让客户端退出。
- `P-goal-dcf33a62559b`：DSH 最后事件是 `03:54:45Z claim T-005 -> in_progress`，之后无
  submit/handoff/release；`claim_status` 显示 `live=true, expired=true`，任务永远 `in_progress`。
- 两个项目所有 agent 都已 stale，但 `swarm.py status` 没有任何 stalled/orphaned 提示。

### 7.3 根因与修复

| 根因 | 修复 | 验证 |
|---|---|---|
| R1 完成无前置校验，任一客户端可单方面置 completed | `update --status completed` 先跑 `completion_blockers`（open task / live claim / pending delivery），有阻塞 → `PROJECT_NOT_COMPLETE` exit 2，列出 blockers；`--force --reason` 才能显式覆盖并记 forced 事件 | `tests/test_completion.py` 完成门 3 类阻塞 + force |
| R2 completed 项目仍可写，其他客户端「继续做」 | `ensure_project_writable`：completed 上 claim/start/renew/takeover、task create/update/transition、delivery submit/verify/reject → `PROJECT_COMPLETED` exit 4；release/handoff/读取放行 | 完成后写操作全拒、release/status 放行 |
| R3 客户端可带着活认领直接结束 | 新增 `swarm.py session-guard --assert`：只有项目 completed/archived 才 `may_end=true`；否则 exit 5 `SESSION_NOT_SAFE` + `next_actions`（收尾活认领/继续 follow/接管停滞/上报用户） | session-guard 三种断言；SKILL §0.4 + worker 模板停止条件 |
| R4 停滞不可见 | `status` 增加 `completion{ready,blockers}`、`stalled`、`orphaned_claims`、`stalled_projects`；`enter` 增加 `project_status`/`completion`/`stalled`/`orphaned_claims`，completed 项目短路返回 `action=completed`/`wait_status=project_completed` + nudge | `test_completion.py` stalled/orphaned 字段、enter 短路 |
| R5 完成是「本地自认」而非共享判定 | SKILL §0.2/§0.4/§9：自己任务做完 ≠ 项目完成；完成必须过门，其他客户端看到 completed 才退出；重开需用户确认 `update --status active` | 文档 + enter/守卫联动 |

### 7.4 事故后如何恢复历史停滞项目

1. 重新在任一客户端 `enter`：响应里 `stalled=true`、`orphaned_claims` 会列出过期认领；
2. 协调者按 `recovery.md` §10.1 对每个孤儿认领 `claim --takeover`（有进展证据）或 `release`（回 ready）；
3. 继续推进剩余任务；确认目标满足后先补齐已验证交付，再过完成门 `update --status completed`；
   若用户确认不再继续，用 `--force --reason` 收尾（会记录 forced 与被跳过的 blockers）；
4. 不要用 `rm` 或手改 JSON 清理——所有状态变化走脚本，保留审计。

v1.2 回归（时点）：`Ran 244 tests / OK`（exit 0）；`session-guard`/完成门/完成后只读的端到端 smoke 见
`.research/notes/incident-2026-11-01-early-exit.md` 与本报告 §7.3。

## 8. v1.3：先入后出（首个入群者最后退出）

### 8.1 用户要求

「谁最先入蜂群，就谁最后退出」：首个入群者（`PROJECT.created_by`，不可变）默认是协调者/收尾者，
即使项目已完成，也必须等其他活跃 Agent 退出/静默后才能结束会话；其他 Agent 正常完成交接后先退出。

### 8.2 实现

| 项 | 落点 |
|---|---|
| 首个入群者判定 | `swarmlib.first_entrant(project)` / `is_first_entrant(project, agent)`（用 `created_by`，不用可变的 `owner`；历史项目缺字段时规则自动不生效） |
| 活跃 peer | `swarmlib.active_peers(pdir, agent, config)`：排除自己、`status=active`、非 stale（复用 `agent_is_stale`，默认 900s） |
| 会话守卫 | `swarm.py session-guard` 新增 `first_entrant`/`is_first_entrant`/`active_peers`；`may_end = base(completed/archived) and not (is_first_entrant and active_peers and not --force)`；owner 被挡时 `next_actions` 列出待退出的 peer；`--force` 只解除等待（纯内存、不写盘），`notice` 强制留痕 |
| 入场可见 | `enter` 返回 `first_entrant`/`is_first_entrant`（含 completed 短路分支） |
| 状态可见 | `swarm.py status` 每项目输出 `first_entrant` |
| 文档 | SKILL §0.4、`protocols/recovery.md` §10.1、`protocols/worker-fanout.md`、worker 模板 |

### 8.3 验证

- `tests/test_first_entrant.py` 10 项：owner 有活跃 peer 时 exit 5；peer 正常退出 exit 0；peer 静默
  1h 后 owner exit 0；peer `status=left` 后 exit 0；owner `--force` exit 0 且 notice 记录强制；
  非 completed 项目 owner（含 --force）仍 exit 5；`status.first_entrant`；改写 `owner` 不影响
  `first_entrant`；`enter` 两分支字段；版本 1.3.0。
- 全量（v1.3 时点）：`Ran 244 tests / OK`（exit 0，约 6 分钟）。

### 8.4 权衡

- owner 可能要等 peer 静默最多 `agent_stale_seconds`（默认 900s）才能退出——这是刻意的「值班」语义，
  急用时 `--force` 并写进报告。
- 不追求物理阻止客户端结束（那由客户端决定）；目标是把「提前退出」变成**可检测、被拒绝、需留痕**的操作，
  并用「完成后只读 + 完成门」保证其他客户端不会在 owner 收口后继续干活。

## 9. v1.4：人工审批门单点化（一次一问 + 合并审批）

### 9.1 现象

项目 `P-goal-7666591eb6cf`（P003 视频）中，`T-007`（人工检查门）与 `T-008`（Spreado 发布审批）
都是 `needs_approval`。用户同时收到两路提问：ZCode CLI 问「P003 人工检查是否通过、可以发布到抖音?」，
DSH Web 问「视频已完成并通过独立质检（P0=0）。是否批准用 Spreado 发布到抖音?」；WorkBuddy 也在
`T-007` 上报「已呈递用户」。用户感知：两个客户端在重复处理同一件事。

### 9.2 根因

| # | 根因 | 后果 |
|---|---|---|
| A1 | `needs_approval` 只是任务状态，没有「谁在问、问哪些任务、用户答过没」的共享记录 | 每个客户端各自开用户对话，用户被重复询问 |
| A2 | 没有项目级单点约束 | `T-007` 与 `T-008` 两个待批任务可同时被不同客户端抛给用户 |
| A3 | 不能合并审批 | 同一条发布链路的「人工检查 + 发布」被拆成两次用户确认 |
| A4 | 答复没有幂等/审计 | 重复答复、跨客户端代答无记录可查 |

### 9.3 实现（`scripts/approval.py` + `schemas/approval.schema.json`）

| 能力 | 行为 |
|---|---|
| `ask` | 项目锁内扫描 `approvals/*.json`：同一任务已 asked → 幂等返回（`deduplicated=true`）；别的任务 asked → `APPROVAL_PENDING`(exit 3) 并给 holder；`--also T-008` 合并同链路任务；任务非 needs_approval → `APPROVAL_NOT_PENDING`(exit 2) |
| `answer` | 幂等落盘用户答复：approve 给 tasks 每个任务写 `approval.approved_by/approved_at` 并推进 `ready`，reject 置 `cancelled`；发 `task.approved`/`task.rejected`；重复答复 → `APPROVAL_ALREADY_ANSWERED`；非 requester 必须 `--relay`（跨客户端代答留痕） |
| `cancel` | requester 撤回问题 → `cancelled`，释放单点 |
| 可见性 | `enter` 返回 `approvals.active/pending`；`session-guard` 返回 `pending_approvals` + 「等 X 答复，不要重复问」；`status` 每项目 `pending_approvals` |
| 兼容 | `validate_task transition --to ready --approve --approved-by` 旧路径保留；任务存在未答复 asked 时被 `APPROVAL_PENDING` 拦住 |

### 9.4 纪律（写入 SKILL §0.5 与 `protocols/approval.md`）

1. 问用户前必须 `ask`；`APPROVAL_PENDING` 就等待，不重复提问。
2. 同一项目同一时刻只有一个待答问题；同链路多个待批任务用 `--also` 合并。
3. 用户答复只由 requester 落盘；跨客户端答复用 `--relay` 如实记录。
4. 批准只推进到 `ready`，不替代实现、验收与高风险独立验证。

### 9.5 验证

- `tests/test_approval.py`（新增）：ask 幂等、跨任务 `APPROVAL_PENDING`、非 needs_approval 拒绝、
  `--also` 合并、answer 批量 approve/重复答复/非 owner 无 `--relay` 拒绝、`--relay` 放行、reject→cancelled、
  cancel 后可重新 ask、TTL 过期可重问、enter/session-guard/status/doctor 字段、旧 transition 兼容。
- 全量（v1.4 时点）：`Ran 265 tests / OK`（exit 0，约 6 分钟；v1.3 时点基线 244）。

## 10. v1.5：任务原子性 + 拆任务 + 审批任务原子归属

### 10.1 用户指出的根因（v1.4 方向不够）

> 「每个客户端的 agents 都可以领任务/发任务，但要判断任务是否原子性；发布视频是独立任务，
> 应该由某一个客户端某个 agent 领取；人工审核也是独立任务；领到大任务/多步骤要拆任务再发布，
> 而不是自己全做完；多个客户端都弹人工审核是不对的。」

真实证据：P-goal-7666591eb6cf 的 T-007（人工检查门）/T-008（发布审批）都是 `needs_approval`，
但 `open_claims=0`——没有人原子拥有它们，所以 ZCode/DSH/WorkBuddy 各自把问题抛给用户。

### 10.2 实现

| 能力 | 行为 | 验证 |
|---|---|---|
| 原子性判定 | `swarmlib.task_atomicity_problems`：验收>6、产物>4、cost>8、objective>400 字、标题/目标含链式措辞（然后/并且/以及/同时/接着/再发布/and then/；/;） | `tests/test_atomicity.py` 创建/更新拒绝矩阵 |
| 发布/开工门 | `create/update` 默认 `NON_ATOMIC_TASK`（exit 2），仅 `--allow-non-atomic --reason` 可覆盖（notes+事件留痕）；`claim_task start` 对非原子任务 `TASK_NOT_ATOMIC` | 同上 |
| 拆任务 | `validate_task.py split --task T --file children.json`：要求父任务 live claim；原子创建子任务（`parent_task_id`、继承父依赖、逐个原子性校验）；父任务→`blocked`、释放 claim | split 成功/无 claim 拒绝/非原子子任务拒绝 |
| gate 任务原子归属 | `needs_approval` 任务可被 claim（status 保持 needs_approval），release 回到 needs_approval；`approval.py ask` 要求持有 batch 内**每个**任务 live claim（`CLAIM_REQUIRED`/`CLAIM_TAKEN`），`answer` 要求仍是 claim holder（`LEASE_LOST`），`--relay` 仅用于跨客户端代答留痕 | test_approval 24 项（含 3 个新 claim 用例） |
| 可见性/指引 | `enter.approvals.pending` 与 `session-guard.pending_approvals` 增加 `claimed_by/claim_live`；next_actions 区分「先 claim」「等别人」「你是 owner，ask」 | test_approval/test_atomicity |

### 10.3 设计边界

- 原子性阈值是**机械规则**，不是语义理解：一个拆得不好但字段合规的任务仍可能通过；协议要求
  规划者按 `protocols/atomicity.md` 自检，lint 对存量任务给 warning。
- 人工审核/发布能被 claim 后仍是 `needs_approval`（不是普通 in_progress），因为「获取用户答复」
  本身就是该任务的工作；批准后 `approval.py answer` 自动置 ready，claim 保留，可继续 start 做后续交付。
- `--allow-non-atomic` 是逃生门而非默认路径；必须给出 reason，可在 notes/事件里审计。


## 11. v1.10.1：同产品不同 goal 文本的汇合（真实事故）

**现象**：同一产品 `06110102` 被三个客户端用三种文本入场（`06110102折叠沙发床抖音带货视频`、
`P005 折叠沙发床 06110102 抖音带货视频`、完整目录 prompt），生成三个 project_id
（`P-goal-73c...` / `P-goal-e9dd...` / `P-goal-8190...`），用户看到三个“项目”。

**根因**：`goal_key = sha256(normalize(全文))` 对文本变体不收敛；旧相似度阈值 0.92 对
“短任务句 vs 长 prompt”只有 0.13–0.19，且 <20 字的文本被直接跳过相似度匹配。

**修复**：`swarmlib.goal_product_codes` 提取 6–10 位数字产品号，`goal_code_match` 要求共享
产品号 + 较短文本的字符相邻对 ≥50% 出现在较长文本中；`enter` 以 `matched_by=goal_code` 加入
已有项目（不再新建），`swarm.py duplicates` 也按共享产品号分组并给 canonical。不同产品号 /
泛化描述（“做个视频”）不会误合并。

**现场处置**：把两个空的历史变体项目 link 到规范项目后归档（`P-goal-73c...`、
`P-goal-e9dd...` → `P-goal-81906485d09e`），`duplicates` 从 1 组 3 个降为 0；监控大屏只剩
规范项目。

**验证**：`tests/test_goal_identity.py` 6 项（产品号提取/不同号不合并/泛化不合并/短文本 join
同一 id/duplicates 分组）；全量 `Ran 431 tests / OK`。


## 12. v1.10.2：Agent 活动判定（真实用户报告）

**现象**：DSH 正在发布 T-021、验收交付、提问审批，监控大屏把 `A-dsh-desktop-5mida13` 标成 `idle`。

**根因**：`_agents` 只用“是否有活跃 claim”判定 `working`，否则 `idle`；协调者/发布者在没有 claim
时做的实际工作完全不可见（`last_seen` 有更新但没用于活动判定）。

**修复**：`monitor.activity_window_seconds`（默认 180s，可配 30–3600）内任何非心跳事件
（排除 agent.heartbeat/agent.joined/project.created/project.updated）都算 `working`，并返回
`activity_basis` 说明依据（claim/recent_event/stale/lease_expired）、`current_task` 回退到最近
事件任务；纯心跳仍为 idle。大屏显示判定依据，CLI agents 增加 `activity_basis` 列。

**验证**：`tests/test_monitor.py` 22 项（新增最近事件/纯心跳/窗口配置 3 项）；全量 427 tests OK。


## 13. v1.11：submit 即交棒 / 拒绝回池（真实用户报告）

**现象**：一个 worker 提交 T-006 后进入 review，被拒后保持 claim 30 分钟；其间作者沉默，
另一个客户端的协调者既不能 verify 也不能 takeover，只能反复轮询等待（用户："做完一个任务就马上
交接啊，害的另外一个客户端 agents 一直在等"）。

**根因**：旧语义把 claim 当作「从开工到完成」的所有权：submit 只把任务改成 review，claim 仍被
提交者持有直到 verify 成功/拒绝后才变化；拒绝则回到 `in_progress` 继续由原 holder 独占。
作者一旦沉默，30 分钟租约就是其他人无法逾越的墙。

**修复**：
- `submit` 成功 → 任务 `review` + claim 归档 + `claim:null` + 容量槽释放（`claim_released:true`，
  事件 `task.released` reason=`delivery_submitted_handoff`）；验收者无需 claim 即可 verify。
- verify 失败 / 显式 `reject` → 任务 `ready` + claim 归档 + `claim:null` + `task.released`
  （reason=`rejected_handoff`）；作者需重新 claim 才能重交，其他 agent 也可立即接手。
- `CLAIM_BEARING_STATUSES` 移除 `review`：review 是无人持有的交接态。
- 契约/模板全面更新；新增 `tests/test_handoff.py` 4 项。

**验证**：`Ran 431 tests / OK`；实时场景：T-006 submit 后 claim 立即消失，验收者可直接 verify；
拒绝后任务在 ready 池可被任意 agent 秒级 claim。
