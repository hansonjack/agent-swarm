# 蜂群并行吞吐提升方案（提案 · 只设计不改动）

> 状态：**提案 / 思考稿**，未改任何代码。综合「客户端排队执行」「任务池 ≫ 客户端数」两轮讨论，
> 结合现有协议（worker-fanout/A18、task-market、goal-decomposition、recovery、verification）与
> 真实配置/agent 记录写成。目标：让 8 个客户端消化 20+ 任务时不排队、充分用上 sub-agent。
> 关联：`../protocols/worker-fanout.md`、`../protocols/task-market.md`、
> `../reference/worker-adapters.md`、`../reference/dsh-superagent-mapping.md`（worktree 既有评估）。

---

## 0. 一句话结论

**并行的单位是「agent（执行上下文）」，不是「客户端」。** 8 客户端 × 每客户端容量 4 = 最多 32 个
agent，足以覆盖 20 任务；现在跑成「8×1 排队」，是因为扇出（fan-out）没被触发、多数客户端降级为单
agent。**先激活扇出 + 多任务认领，把 N×1 变 N×M；git worktree 只是「git 写任务」的可选隔离层，
不是并行的主引擎。** 顺序不能反。

---

## 1. 问题与根因（基于真实数据）

### 1.1 现象
- 8 客户端、20 任务：8 个各领 1 个，剩 12 个排队等空闲，sub-agent 能力闲置。
- 观感「一个个客户端排队执行」。

### 1.2 三层根因
| 层 | 现状 | 影响 |
|---|---|---|
| 注入/派发 | console `serial_per_client:true`，逐客户端注入 | 只慢**启动**，不慢执行；防 UI 竞态，保留 |
| 客户端执行 | 每客户端=1 coordinator；真实记录里仅 claude-code/opencode 偶尔 spawn w1..w3，其余全 coordinator | **主瓶颈**：实际并行度≈客户端数，而非 agent 数 |
| 任务图 | planner 若给可并行任务加依赖 → ready 集合小 | 放大瓶颈 |

### 1.3 关键配置（现状，`swarm.config.json:defaults`）
```
max_agents_per_client = 4      # coordinator 占 1 → 每客户端最多 +3 worker
max_concurrency: coordinator=2, worker=1
max_open_tasks = 60            # board 背压
max_task_depth = 4             # 分解深度背压
max_tasks_per_agent_session = 12
lease_seconds=1800 / claim_renew_seconds=300 / agent_stale_seconds=900
max_verify_rounds=3 / max_events_per_minute=40
```

### 1.4 两个必须区分的概念
- **认领数（claims/in-flight）**：`max_concurrency` 控制一个 agent 能同时持几个 claim。提高它增加
  「在途」任务，让流水线不断（边验证边领下一个）。
- **执行上下文数（contexts）**：真正同时「干活」的 LLM 会话数。单个交互式会话即使持 2 个 claim，
  也基本一次干一件；**要同时干多件必须 spawn sub-agent（每个 worker=1 上下文）**。
- 因此：**吞吐 ≈ min(ready 任务数, 执行上下文数) × 单上下文周转率**。只提 max_concurrency 不 spawn，
  吞吐不翻倍；只 spawn 不保持 ready 充足，worker 空转。两者要一起调。

---

## 2. 目标与原则

1. 20 任务 / 8 客户端：就绪任务能被立即认领执行，不出现「12 个干等」。
2. 充分用 sub-agent：有能力客户端按容量扇出；无能力客户端诚实降级（不伪造 worker）。
3. 不引入中央 Engine/SQLite：保持**文件权威、对等蜂群**（README 的汇合前提）。
4. 有界：容量/深度/open_tasks/事件率硬背压，池子不爆炸、不空转。
5. 向后兼容：全部用现有 schema/事件/命令，优先「配置+激活」，新增代码最小化。

---

## 3. 容量模型与 20 任务推演

### 3.1 公式
```
capacity(client)      = max_agents_per_client            # 默认 4
active(client)        = 同 client 且 last_seen 新鲜的 agent 数
contexts(client)      = active(client)                   # 每个 agent≈1 执行上下文
总上下文 C            = Σ_client contexts(client)
不排队条件            = C ≥ ready 任务数（或靠高周转率消化）
```

### 3.2 8 客户端 / 20 任务推演
- 全部有能力且扇出到容量：C = 8×4 = 32 ≥ 20 → 20 任务可同时被 20 个 agent 认领，**零排队**。
- 只有 k 个客户端有能力扇出，其余单 agent：C = 4k + (8−k) = 3k+8。要 C≥20 → **k≥4**。
  即「至少 4 个客户端真实扇出到容量」即可覆盖 20 任务。
- 若全降级（k=0）：C=8 → 12 排队。这正是现状。
- 结论：**瓶颈不是客户端总数，而是「有能力且真的扇出」的客户端数 × 容量**。提升 k 与容量比加客户端更划算。

### 3.3 周转率兜底
即使 C 略小于 ready，靠「短原子任务 + 做完即领（pull）+ 验证流水线」提高周转率，也能在可接受墙钟内
消化；C≥ready 只是「零等待」的充分条件。

---

## 4. 方案组成（六个工作流，按收益排序）

### W1 激活真实扇出（主引擎，P0）
- 依据 `worker-fanout.md` 判定式：`claimable≥2 && slots_free>0 && spawn_count>0` 才 spawn。
- 补齐 `reference/worker-adapters.md` 的**能力探测**：对 DSH/Claude Code/Codex 等明确 spawn 入口；
  未知客户端降级单 agent 并在 summary 标注（不伪造）。
- coordinator 在 `assignable > 2×capacity` 时做**纯调度**（不自己占坑），否则自己也领 1 个。
- assigned（独立批次）与 pull（动态市场）双模式；coordinator 维护已分配集合，与 live-claim 不重叠。
- 容量：`max_agents_per_client` 4→可按机器能力上调（如 6~8），但受「不空转」约束（worker 数≤可分配任务数）。

### W2 多任务认领 / 保持流水线满（P0）
- coordinator `max_concurrency` 2→3~4（claim 引擎已支持，见 optimization-report P0-2 的锁内校验）。
- worker 默认 1；对「短平快批次」可设 worker `max_concurrency=2` 并配 pull 循环，做完即领。
- 关键：**多认领必须配多上下文或高周转**，否则只是积压 claim。与 W1 联动。
- 用 `enter --max-concurrency N --claim --pick random --follow` 让空闲者持续领，而非一次分完就 idle。

### W3 调度与任务图：保持 ready 充足 + 关键路径优先（P1）
- planner 不给可并行任务串依赖（goal-decomposition 反模式 #8）；依赖只表达「数据/决策必须先产生」。
- **渐进分解**：先发布有界 ready 批次，worker 做完再 split 下一层；不一次性物化全部子任务
  （背压：max_open_tasks=60 / max_task_depth=4 / max_tasks_per_agent_session=12）。
- 评分调度：task-market  score 已含 capability/priority/urgency/benefit/cost/load；
  优先做「能解锁后续」的前置（关键路径），让 ready 随时间增长。
- 能力路由：重任务给快客户端（capability 权重），避免慢者长占租约。

### W4 隔离：可选 git worktree（P2，仅 git 写任务）
- 定位：**隔离后端，不是并行引擎**。对「implementation 且目标为 git 仓库」的任务，可选
  per-task worktree+分支，coordinator 合并；非 git/共享盘/只读任务用 `artifacts/<task>/` 命名空间+交接 patch
  （dsh-superagent-mapping §2 的既定轻量路线）。
- 不给只读任务加 worktree（零收益、纯开销）。合并冲突由 coordinator 裁决，worker 不直接改主分支。

### W5 验证流水线（P1）
- 交付即验：按 A18 优先级「其他客户端 → 同客户端其他 worker → coordinator」，用**空闲** agent 验，
  不等全部做完再统一验（消除串行尾巴）。
- worker 永不自验；high-risk 强制独立验证；max_verify_rounds=3 防无限返工，超限升级人工/drop。

### W6 弹性与兜底 + 可观测（P1/P3）
- 横向扩容：board 共享盘权威，加客户端/机器即加上下文（cross-machine）。
- 兜底：lease 续期 + stale takeover（recovery）；watchdog/wake 把断线/空闲持有者拉回继续领任务。
- 可观测（P3）：monitor 增加指标——ready 数、WIP、总上下文 C、扇出率（worker/agent）、
  每客户端 contexts、吞吐（任务/分钟）、排队等待时长。用数据定位瓶颈层，再调参。
- 自动调参（P3，可选）：ready≫C 时提示/触发补扇出或唤醒空闲客户端；C≫ready 时回收空闲 worker。

### W7 按任务数自主扩缩 CLI 客户端/agent（弹性扩缩容，P1）
- 见 §9 专节。核心：ready≫上下文时自动 spawn 更多**无头 CLI worker**；ready 收缩时停止扩容、
  worker 自然退出。只扩 CLI（便宜、无 UI 竞态），不自动扩桌面客户端。

---

## 5. 配置建议表（权衡）

| 参数 | 现状 | 建议 | 权衡 |
|---|---|---|---|
| max_agents_per_client | 4 | 6~8（有能力客户端） | ↑并行；但 worker 数≤可分配任务，防空调度 |
| coordinator max_concurrency | 2 | 3~4 | ↑在途/流水线；需配 spawn 或高周转 |
| worker max_concurrency | 1 | 1（批次短任务可 2） | ↑周转；过大易租约 thrash |
| max_open_tasks | 60 | 保持/按池调 | 背压防爆炸 |
| max_task_depth | 4 | 保持 | 防无限分解 |
| lease/renew | 1800/300 | 短任务可 lease↓ | ↓占用时间↑周转；过短误 takeover |
| max_verify_rounds | 3 | 保持 | 防返工失控 |
| max_events_per_minute | 40 | 按规模↑ | 防刷事件；过高丢事件 |

---

## 6. 分阶段路线（只规划，不实施）

- **P0（激活）**：补 worker-adapters 能力探测；按判定式扇出；coordinator/worker max_concurrency 调参；
  pull 循环保持流水线满。预期：8×1 → ≥4×4，20 任务零/低排队。
- **P1（调度）**：ready 充足+关键路径+渐进分解+验证流水线+watchdog 唤醒空闲。预期：周转率↑、墙钟↓。
  **含 W7 弹性扩缩 CLI**：ready≫C 自动 spawn CLI worker，idle 自然回落。
- **P2（隔离）**：git 写任务可选 worktree；其余 artifacts 命名空间。预期：并行写代码不互踩。
- **P3（观测/自调）**：monitor 指标+自动调参。预期：瓶颈可定位、容量自适应。

> 现有代码已提供：claim 引擎(max_concurrency/锁内校验)、enter(--max-concurrency/--role/--task/--pick/--follow)、
> swarm.py agents(容量/stale)、worker-fanout 协议、task-market 评分、recovery(takeover)、watchdog.js。
> **缺口主要是「激活/配置/适配器」，不是新架构**；新增代码集中在能力探测、worktree 助手、monitor 指标。

---

## 7. 风险与反模式（对照 worker-fanout §12）

1. 超容量 spawn → CLIENT_CAPACITY_EXCEEDED；用 stale/退出释放，不硬扩。
2. 空闲 worker 空转刷心跳 → worker 数≤可分配任务数。
3. 两 worker 抢同一任务 → 以 board claim 为唯一事实，分配表与 live-claim 不重叠。
4. 只提 max_concurrency 不 spawn → claim 积压、吞吐不增。
5. 串依赖把并行任务串行化 → ready 萎缩。
6. 一次性物化全部子任务 → 撞 open_tasks/depth/事件率上限。
7. worker 自验 / 伪造 worker / 手工写 board → 破坏验证与原子性。
8. 给只读任务上 worktree → 纯开销。

---

## 8. 验收标准（如何证明并行了）

- `swarm.py agents --json`：worker 数>0 且 role/parent 正确；总上下文 C≥min(ready, 目标)。
- 并发 claim 数≈C（board claims 统计），而非≈客户端数。
- 20 任务 / 8 客户端：排队等待时长≈0（或显著下降）；墙钟较 N×1 基线明显缩短。
- 无 CLIENT_CAPACITY_EXCEEDED 滥用、无重复 claim、无自验；降级客户端如实标注。
- monitor：ready/WIP/C/扇出率/吞吐 曲线可复算。
- 弹性（W7）：ready=20/C=8 时能自动扩到 C≥20；ready 回落后 C 自然回落；不超 global_max/hard_cap/预算；
  无重复 agent_id、无双重 spawn。

---

## 9. 弹性 CLI 扩缩容（W7）：按任务数自主增加 CLI 客户端/agent

> 用户诉求：任务多时插件应**自主增加蜂群数量（客户端数，主要 CLI 类型）**。本节给出可行设计。
> 仍只设计不改动。落地宿主为 console-plugin（新增 autoscaler 循环，复用 `injectViaCli`/`swarm.py agents`/
> `validate_task list --ready-only`/watchdog）。

### 9.1 为什么扩 CLI 而不是桌面客户端
- CLI 是**无头进程**：`injectViaCli` 已 `detached+windowsHide`、注入 `AGENT_SWARM_CLIENT/AGENT` 身份，
  spawn 成本≈一次进程创建，无 UI 竞态、无单实例锁，可秒级横向扩。
- 桌面客户端（CDP）有单实例锁/UI 状态/重启接管成本，自动扩会互相抢窗口，**不自动扩**，只靠 W1 扇出。
- 因此「增加客户端数量」在实现上=**增加 CLI agent 实例数**（同一 client id 下新 worker，或动态提容量）。

### 9.2 控制 loop（设计伪码）
```
每 TICK(15s):
  ready    = count(validate_task list --ready-only)          # 需求
  C        = Σ active agents(有能力客户端)                    # 供给(swarm.py agents)
  target   = min(ready + margin, global_max_agents, budget_cap)
  deficit  = target - C
  if deficit > 0 且 cooldown 到期:
     burst = min(deficit, burst_limit, 可用CLI槽位)
     重复 burst 次:
        选一个 已验证(cli-check ok) 且 slots_free>0 的 CLI 客户端
        (若全满: 在 hard_cap 内动态上调该 client 的 max_agents_per_client)
        spawn CLI worker: injectViaCli(client, WORKER_PULL_PROMPT,
             { clientId, agentId: A-<client>-<host>-wN, role: worker, workdir })
        # prompt 指示 enter --role worker --follow --claim --pick random 循环，做完即领
  # 缩容: 不主动杀; worker 连续 K=3 timeout / run_limit / no_tasks 自然退出
```

### 9.3 边界与防抖（必须有）
- **总量上限** `global_max_agents`（如 32）与 **per-client hard_cap**（如 8），防无限扩。
- **预算**：读 `goal.budget`/token-plan 配额，超预算停止扩（CLI 越多 API 调用越多）。
- **滞回**：scale-out 阈值 `ready > C + margin`；scale-in 不主动杀、靠自然退出；cooldown≥60s、burst≤4/轮，防 thrash。
- **只扩已验证 CLI**：cli-check ok 的 pi/opencode/claude/codex/agy；未安装/未验证不扩。
- **容量语义**：同 client id 下 worker 计入 `max_agents_per_client`；要超 4 需动态提容量（写 config，
  受 hard_cap 约束）或注册为独立虚拟 client。推荐前者（保持 client 集合稳定）。
- **身份唯一**：`A-<client>-<host>-wN` N 不重复；parent=coordinator；board claim 为唯一事实，不重复派单。

### 9.4 与现有机制的衔接
- 扩出来的 worker 走标准 A18 worker 循环（pull/assigned、renew、delivery、独立验证），**不是新物种**。
- watchdog 负责「断线拉回」，autoscaler 负责「不够就加」；二者互补，共享 `swarm.py agents` 事实。
- 缩容后容量回落：autoscaler 在 idle 时把动态上调的 capacity 降回默认，避免幽灵容量。

### 9.5 20 任务 / 8 客户端 弹性推演
- 初始 C=8（全 coordinator）。ready=20 → deficit=12 → 分 3 轮 burst(4) spawn 12 个 CLI worker
  （pi/opencode/claude 各 +4，容量 4→8 在 hard_cap 内）→ C=20 → 零排队。
- 任务消化到 ready=3 → 停止扩容；多余 worker 连续 timeout 自然退出 → C 回落。
- 若只有 2 个 CLI 已验证：hard_cap 8×2=16 + 桌面 6=22≥20，仍够；否则提示安装/验证更多 CLI。

### 9.6 风险
- 扩太多→API 配额/费用超支（预算 cap 兜底）；worker 空转（worker 数≤ready 兜底）。
- 动态改 capacity 影响所有同 client agent（需 hard_cap+回落）；身份冲突（N 唯一性校验）。
- 与 watchdog 同时注入同一客户端→用 IN_FLIGHT 锁/冷却互斥，避免双重 spawn。

---

## 10. 结论

客户端数不是并行上限，**agent 数才是**。8×4=32≥20，数学上足够；现实差距在「扇出未激活」。
方案以「激活扇出+多认领」为主引擎，「调度+验证流水线」提周转，「worktree」做可选隔离，
「背压+观测」保稳定。全部落在现有文件权威模型内，先配置/激活、后最小新增代码，可行且可验收。

---

## 11. 模拟：100 任务 / 8 客户端（含过程中 +20 子任务）

> 只模拟不改动。口径：1tu=平均单任务执行时间(设2min)；验证流水线化(重叠)；
> 4桌面×容量4=16上下文 + 4CLI弹性1→8(hard_cap8)，global_max=40；max_open_tasks=60(背压)；
> t0 池80，t1 某 coordinator split +20 →100；burst≤4/tick、tick=0.2tu。

### 11.1 策略对比
| 策略 | 稳态C | 完成100 | 墙钟 |
|---|---|---|---|
| A 现状 N×1 | 8 | 13tu | ~26min |
| B 扇出容量4(不弹性) | 32 | ~4tu | ~8min |
| C 扇出+弹性CLI+pull+流水线 | 40 | ~3tu | ~6min |

C 比现状快 ~4.3×，+20 不造成停滞。

### 11.2 策略C时间线（open≤60）
| tu | 事件 | C | 完成 | done | open |
|---|---|---|---|---|---|
| 0 | 物化60；autoscaler burst 扩CLI | 8→40 | ~20 | 20 | 60→40→补20→60 |
| 1 | +20子任务入pending(背压)；满负荷 | 40 | 40 | 60 | 60→20→补20→40 |
| 2 | 消化剩余 | 40 | 40 | 100 | 40→0 |

+20 吸收：子任务先入 pending，完成释放槽位即物化被 pull 走，不堆爆 board。
分派20任务的客户端转纯调度(assignable>2×capacity)，子任务进公共 ready 池由弹性 CLI worker 跨客户端领走。

### 11.3 敏感性
- 仅k个CLI已验证：C=16+8k；C≥40需k≥3；k=2→C=32→~4tu，仍远快于现状。
- 预算紧：global_max/预算cap 下调C，墙钟线性变长（预算换并行度）。
