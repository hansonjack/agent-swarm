# 蜂群并行吞吐方案（选定策略 C · 完整设计 · 只设计不改动）

> 状态：**已选定策略 C** 为目标架构的完整实施设计稿，未改任何代码。
> C = 「真实扇出 + 多任务认领 + 弹性扩缩 CLI + 大 ready/关键路径调度 + 验证流水线 + 可选 worktree 隔离 + 背压/观测」。
> A（N×1 串行）/B（仅扇出）只作基线对照，不再作为候选。
> 依据：`../protocols/worker-fanout.md`(A18)、`task-market.md`、`goal-decomposition.md`、`recovery.md`、
> `verification.md`、`../reference/worker-adapters.md`、`../reference/dsh-superagent-mapping.md`(worktree 评估)。
> 宿主落点：`console-plugin/host/*`；技能落点：`scripts/*`。全部保持**文件权威、对等蜂群**，不引入中央 Engine。

---

## 0. 选定结论

**并行单位 = agent（执行上下文），不是客户端。** 目标：任意任务数 T 下，稳态上下文
`C = min(T_ready, global_max, 预算)`，做到「就绪即被领、领了即并行、交付即验证、不够即扩、闲了即缩」。
8 客户端 / 100 任务（含 +20 子任务）目标墙钟 ≈3tu（基线 A≈13tu，**~4.3×**）。

---

## 1. 问题与根因（真实数据）

- 现象：8 客户端 20 任务→8 领 1 剩 12 等；100 任务更甚。sub-agent 闲置。
- 根因三层：注入串行（只慢启动，保留）；**客户端执行层 N×1（主瓶颈，扇出未激活）**；任务图过度串依赖。
- 真实记录：仅 claude-code/opencode 偶尔 spawn worker，其余全 coordinator → 实际 C≈客户端数。
- 概念区分：**认领数**(max_concurrency)≠**上下文数**(spawn)。只提认领不 spawn 不增吞吐；只 spawn 不保 ready 会空转。两者联动。

## 2. 目标 / 原则 / 口径

- 目标：T_ready 就绪即并行；+子任务不堵；预算/容量有界；向后兼容；可验收。
- 原则：文件权威；worker 一等公民(A18)；不伪造 worker；背压硬上限；先配置/激活后最小新增代码。
- 口径：1tu=平均单任务执行时间；验证流水线重叠；open=ready+claimed+in_progress+review。

## 3. 容量模型

```
capacity(client)=max_agents_per_client        # 桌面默认4; CLI hard_cap 8
contexts(client)=active agents(client)        # 每agent≈1上下文
C=Σ contexts;  不排队充分条件 C≥T_ready;  否则靠周转率
8客户端: 4桌面×4=16 + 4CLI×(1→8) → C∈[8,48], global_max=40 截断
```

## 4. 总体架构（C）

单一宿主控制器 `swarm-controller`（由 watchdog.js 演进/并列 autoscaler.js），每 tick 读 board 事实，
依次做：**扇出决策 → 弹性扩缩 → 调度/物化 → 注入(互斥) → 验证分派 → 统计**。所有写操作走现有脚本/claim 引擎。

```
board(ready/WIP/agents/claims) ──读──> controller
   ├─ fanout:  有能力桌面客户端 spawn worker(≤capacity)
   ├─ autoscale: CLI deficit>0 → burst spawn 无头 worker; idle 自然缩
   ├─ scheduler: 保 ready≥C; 渐进物化(open≤60); 关键路径优先
   ├─ inject:  injectViaCli/injectViaCdp (IN_FLIGHT 互斥)
   ├─ verify:  空闲 agent 独立验证(流水线)
   └─ stats:   ready/WIP/C/扇出率/吞吐/等待 → /watchdog/status
```

## 5. 子系统设计

### 5.1 扇出激活（fanout）
- 判定式(A18)：`claimable≥2 && slots_free>0 && spawn_count=min(slots_free,assignable,needed)>0`。
- 能力探测：补 worker-adapters（DSH/Claude Code/Codex 明确 spawn 入口；未知→降级单 agent 并标注）。
- coordinator `assignable>2×capacity`→纯调度；否则自领1。assigned/pull 双模式；分配表与 live-claim 不重叠。

### 5.2 多认领与流水线（multi-claim）
- coordinator max_concurrency 2→3；worker 1（短批次可2）。claim 引擎已锁内校验(optimization P0-2)。
- pull 循环 `enter --role worker --follow --claim --pick random` 做完即领，保持流水线满。

### 5.3 弹性扩缩 CLI（autoscaler，核心新增）
- 只扩**已验证 CLI**(cli-check ok)；桌面不自动扩。
- loop：`deficit=min(ready+margin,global_max,budget)−C`；>0 且冷却到→burst spawn；缩容靠 worker 自然退出(K=3 timeout/run_limit/no_tasks)。
- 参数：tick15s、burst≤4、cooldown≥60s、margin2、global_max40、CLI hard_cap8、预算 cap。
- 容量语义：同 client 下 worker 计入 capacity；超4→动态提 capacity(≤hard_cap)，idle 回落。
- 身份 `A-<client>-<host>-wN` 唯一、parent=coordinator；与 watchdog 用 IN_FLIGHT 互斥防双 spawn。

### 5.4 调度器（scheduler）
- 保 ready≥C：渐进物化（planner 先有界批次，worker 做完再 split），open≤max_open_tasks60、depth≤4。
- 不串可并行依赖；关键路径优先（score 已含 priority/urgency/benefit/cost/load）；能力路由重任务给快客户端。

### 5.5 验证流水线
- 交付即验，优先级「其他客户端→同客户端其他worker→coordinator」；用空闲 agent；worker 永不自验；
  high-risk 强制独立；max_verify_rounds3 超限升级人工/drop。

### 5.6 隔离（可选 worktree）
- 仅「implementation 且 git 仓库」任务 per-task worktree+分支，coordinator 合并；
  非git/只读用 `artifacts/<task>/`+交接 patch（既定轻量路线）。不给只读任务加 worktree。

### 5.7 兜底
- lease 续期+stale takeover(recovery)；watchdog 拉回断线持有者；慢者租约过期被接管不拖尾。

### 5.8 观测与自调
- 指标：ready/WIP/C/扇出率/每client contexts/吞吐/排队等待；/watchdog/status 暴露。
- 自调：ready≫C→扩；C≫ready→缩/回收；预算紧→降 global_max。

## 6. 配置 schema（C 调参，新增字段均代码所有+版本迁移）

| 参数 | 现 | C | 说明 |
|---|---|---|---|
| max_agents_per_client | 4 | 桌面4/CLI hard_cap8 | 动态提≤hard_cap |
| global_max_agents | — | 40 | 总上下文上限 |
| coordinator max_concurrency | 2 | 3 | 在途/流水线 |
| worker max_concurrency | 1 | 1(批次2) | 周转 |
| autoscaler.tick/burst/cooldown/margin | — | 15s/4/60s/2 | 防抖 |
| max_open_tasks/depth | 60/4 | 保持 | 背压 |
| max_verify_rounds | 3 | 保持 | 防返工 |

## 7. 模块落点（implementation-ready，先不写）

- 新增 `host/autoscaler.js`（5.3 loop）；`host/fanout.js` 或并入 watchdog（5.1）。
- 扩展 `host/config.js`（§6 字段+CONFIG_VERSION 迁移）、`host/api.js`（/autoscaler/status、/autoscaler/tick）。
- 复用 `drivers.js injectViaCli`(身份注入已备)、`swarm.py agents`、`validate_task list --ready-only`、claim 引擎。
- 技能侧：worker-adapters 能力表补齐；WORKER_PROMPT 增 pull 循环指引。

## 8. 控制 loop 伪码（协同）

```
每tick:
  {ready,WIP,agents,C}=read_board()
  # fanout(桌面)
  for client in capable_desktop: if 判定式: spawn workers(≤slots_free)
  # autoscale(CLI)
  deficit=min(ready+margin,global_max,budget)-C
  if deficit>0&&cooldown: burst spawn CLI worker(pull)
  # scheduler
  materialize pending→ready 使 ready≥C 且 open≤60
  # verify
  for d in delivered_unverified: assign idle agent(优先级)
  stats()
```

## 9. 分阶段实施

- P0：§6 配置 C + 扇出激活 + 多认领。验收：C≥4×4，20任务零排队。
- P1：autoscaler + scheduler + 验证流水线 + watchdog 协同。验收：100任务≈3tu、+20不堵、open≤60。
- P2：可选 worktree。验收：并行写 git 不互踩。
- P3：观测+自调。验收：指标可复算、容量自适应。

## 10. 模拟（C，100任务/8客户端，+20）

| tu | 事件 | C | 完成 | done | open |
|---|---|---|---|---|---|
| 0 | 物化60;burst扩CLI | 8→40 | ~20 | 20 | ≤60 |
| 1 | +20入pending;满负荷 | 40 | 40 | 60 | ≤60 |
| 2 | 消化 | 40 | 40 | 100 | 0 |

基线A13tu/B4tu/C3tu。敏感性：仅k CLI验证 C=16+8k(k≥3到40)；预算紧降global_max。

## 11. 风险/反模式

超容量spawn/空转worker/抢同一任务/只提认领不spawn/串依赖/一次性物化撞背压/自验/伪造worker/只读上worktree/双spawn/预算超支。均有对应硬约束（§5/§6）。

## 12. 验收标准

- agents: worker>0、C≥min(ready,global_max)；并发claim≈C。
- 100任务/8客户端≈3tu、排队等待≈0；+20不堵、open≤60。
- 弹性：ready20/C8→扩到≥20；idle回落；不超global_max/hard_cap/预算；无重复id/双spawn。
- 无自验/无重复claim；降级如实标注；指标可复算。

## 13. 与现有代码映射

已备：claim引擎(max_concurrency/锁校验)、enter(--max-concurrency/--role/--task/--pick/--follow)、
swarm.py agents(容量/stale)、fanout协议、task-market评分、recovery(takeover)、watchdog.js、injectViaCli(身份)。
**缺口=激活/配置/适配器/autoscaler/scheduler/观测**，非新架构；新增代码集中 host/autoscaler.js+config+api+adapters。