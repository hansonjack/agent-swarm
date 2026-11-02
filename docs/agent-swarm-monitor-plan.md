# Agent-Swarm 蜂群监控与 Skill 评估方案（v1.0 草案）

> 目标：把蜂群"正在发生什么"变成可查询的事实，把"这个 skill 到底能不能工作、能不能如期工作"变成可复算的评分，并提供一个零依赖的监控大屏。
>
> 范围：本方案只做**只读观测**，不改变任务板/认领/验收语义；SQLite 是派生索引，文件仍是唯一权威。
> 撰写依据：v1.6 skill（共享 OpenViking、worker 扇出、atomicity/approval/completion gate）。
>
> **实现状态（2026-11-02）**：P0/P1/P2 已落地为 `scripts/swarm_monitor.py`（v1.9.0）：
> `init/sync/rebuild/verify/watch/serve/snapshot/eval` + 客户端/蜂群/Agent/任务池/时间线查询 +
> 单页大屏 + 功能闸门/评分卡；新增 `tests/test_monitor.py`（19 个测试），全量 391 测试通过。
> 日常用法见 `agent-swarm/reference/monitor.md`。

---

## 0. 摘要（TL;DR）

- 采集：从 `~/.agent-swarm`（或 `AGENT_SWARM_HOME`）增量读取 `projects/*/` 下的 JSON/JSONL，写入本地 SQLite。
- 索引：事件表 + 快照表 + 归属视图；`created_by`/`claimed_by`/`verified_by` 全部打通到 **agent + client**。
- 大屏：`python scripts/swarm_monitor.py serve` 起一个纯标准库 Web 服务，单页展示：
  客户端 / 蜂群 / Agent / 任务池 / 任务归属 / 进度 / 时间线 / 评估评分卡。
- 评估：内置"能工作"功能闸门 + "如期"时间指标 + 加权健康分；每次评估落 `eval_runs`，可比较不同 skill 版本。
- 边界：SQLite 不参与 claim；不落密钥；默认只绑 `127.0.0.1`；可删除重建。

---

## 1. 需求拆解：每个问题落在哪个数据/页面

| 用户问题 | 数据来源 | 大屏位置 |
|---|---|---|
| 当前有哪些客户端？ | `agents/*.json:client`、`events.client`、`claims.client` | 总览顶部客户端条 / 客户端页 |
| 有哪些蜂群？属于哪些客户端？ | `PROJECT.json` + 该项目 `agents`/`claims`/`events` 去重 client | 总览蜂群表 / 蜂群详情 |
| 每个 Agent 在干嘛？ | live claim + 最近事件 + `agents.last_seen` | Agent 表 / Agent 时间线 |
| 任务池有什么？ | `board/tasks/*.json` 按状态/优先级/风险 | 任务池看板 / 任务表 |
| 任务是哪个客户端、哪个 Agent 派发的？ | `task.created_by` + `task.created` 事件 + agent 注册表 | 任务表"创建者"列 / 任务详情 |
| 哪个客户端、哪个 Agent 领取的？ | `board/claims/*` 历史 + `task.claim` live + claim 事件 | 任务表"领取者"列 / 认领历史 |
| 任务进度如何？ | 状态机 + claim/renew/progress/submit/verify 事件 | 进度条 / 阶段时间线 |
| skill 能不能工作？ | 功能闸门指标（原子认领、验证闭环、去重、审批单点等） | 评估页"功能"卡 |
| skill 能不能如期？ | 吞吐、周期、ETA、deadline、积压 | 评估页"时间"卡 / 蜂群 ETA |
| 哪个客户端贡献多少？ | 按 client 聚合 claimed/completed/verified | 评估页客户端贡献 |
| 现在有没有异常？ | stale lease、blocked、approval pending、重复项目、证据失败 | 总览告警条 |

---

## 2. 现状评审与设计原则

### 2.1 现状

- `board/events/*.jsonl` 已经是 append-only 的完整事实流（33+ 事件类型），但没有索引；
- `swarm.py status/agents` 是**实时重算快照**，没有历史时间线，跨项目聚合要手写脚本；
- 任务归属信息分散在：`tasks.created_by`、`claims`、`delivery.verified_by`、`agents.metadata.role/parent_agent`；
- v1.6 新增了 approval/atomicity/completion 等状态，需要统一进观测口径；
- OV 是共享经验层，不是任务状态源，**监控只采集文件，不采集 OV 内容**（最多加一个 OV 健康卡）。

### 2.2 原则（不可妥协）

1. **文件权威**：SQLite 只是派生读模型；`claim/verify` 永远不依赖 DB。
2. **单写者**：只有 monitor ingester 写 DB；Agent 不写 DB。
3. **只读观测**：大屏/查询不提供修改任务状态的能力（v1 不做"释放租约"按钮）。
4. **幂等可重建 + 对账**：事件按 `event_id` 去重；`rebuild` 可从文件完全重建；`sync` 每轮按文件
   对账 prune 已消失的实体（见 §4.2），`verify` 对比 DB 与文件（缺失源文件记为 `stale`，不是永久失败）。
5. **不在关键路径**：监控挂了，蜂群照常跑；DB 损坏，删了重建。
6. **本机 SQLite**：绝不把 `.db` 放 SMB/NFS；跨机时单机 ingester，其他机器读快照/API。
7. **不伪造**：缺失字段显示 `—`/`unknown`，不猜测客户端/进度。

---

## 3. 总体架构

```text
共享 home（权威，文件）
  projects/<P>/
    PROJECT.json
    board/tasks/*.json
    board/claims/*.json + history/
    board/events/*.jsonl          ──┐
    agents/*.json                  │  增量 tail / 快照 upsert
    delivery/*.json                │  （单写者、幂等）
    approvals/ notes/ decisions/   │
    handoffs/ pheromone/ plan.lease│
                                   ▼
                        ┌──────────────────────┐
                        │  swarm_monitor.py     │
                        │  ingest → SQLite     │
                        │  eval → 指标/评分     │
                        │  serve → 大屏/JSON API│
                        └──────────┬───────────┘
                                   │ 只读
              ┌────────────────────┼────────────────────┐
              ▼                    ▼                    ▼
        终端 CLI 查询          Web 大屏（127.0.0.1）   静态快照/导出
        (tasks/agents/...)     (总览/蜂群/Agent/任务/   (dashboard.html,
                                时间线/评估)             eval.json/csv)
```

- **Watcher**（推荐）：`swarm_monitor.py watch --interval 10`，轮询文件 mtime → `sync`；大屏读 DB。
- **按需**：`swarm_monitor.py sync`；`serve` 启动时自动 sync 一次。
- **跨机**：OV 共享不影响监控；共享盘上放 `monitor/` 导出文件，各机可看自己的 DB/快照。

---

## 4. 数据采集

### 4.1 数据源 → 表

| 源 | 方式 | 目标表 | 说明 |
|---|---|---|---|
| `board/events/*.jsonl` | 增量 tail（文件 offset 断点） | `events` | 主时间线；`INSERT OR IGNORE` |
| `board/tasks/*.json` | 快照 upsert | `tasks` | 当前状态/定义/优先级/风险 |
| `board/claims/*.json` + `history/` | 全量 upsert（按任务+seq） | `claims` | 认领历史；live claim 也在此。**另：`task.claim` 内嵌的 live claim 也 upsert 为合成行**（按 fencing/seq），避免 claim 文件缺失时看不到当前持有者 |
| `agents/*.json` | 快照 upsert | `agents` | client/role/parent/last_seen/capacity |
| `PROJECT.json` | 快照 upsert | `projects` | 状态/阶段/owner/plan/deadline |
| `delivery/*.json` | 快照 upsert | `deliveries` | 提交/验证/checks |
| `approvals/` | 快照 upsert | `approvals` | 审批单点/归属 |
| `board/notes/` | 快照 upsert | `notes` | 短共享上下文（可选） |
| `decisions/` `handoffs/` `pheromone/` | 快照 upsert | 对应表 | 审计/协作信号 |
| `plan.lease.json` | 快照 upsert | `plan_leases` | 规划租约 |
| `swarm.config.json` | 读取 | `meta`/`config_snapshot` | stale/capacity 等阈值 |
| OV | 不采集内容；可选 `ov_check` 健康 | `service_health` | 只加一个健康卡 |

### 4.2 增量与幂等

- `ingest_files(path, size, mtime, last_offset, sha256)`：
  - 记录每个事件文件的 byte offset；只处理**完整行**（最后一行无换行不推进 offset）；
  - 文件变短/轮转 → 从 0 重扫（仍按 `event_id` 幂等）；
  - `sync` 先扫 events，再 upsert 快照；`rebuild` 清空重来。
- 事件去重键：`events.event_id`（文件内唯一）；快照自然键：`(project_id, task_id)`、`(project_id, task_id, claim_seq)` 等。
- 未知事件类型不丢：`type` 存 TEXT，保留 `raw_json`；新 v1.x 事件无需改表。
- **对账 prune（v1.9，review M3）**：文件是权威，快照表不能只 upsert。每轮 `sync` 记录本轮
  实际看到的项目/agent/task/claim/delivery/approval/note/decision/handoff/pheromone/plan_lease
  id 集合，删除源文件已消失的行；整个项目目录消失时连同 `projects` 及其全部派生行一起删除
  （`clients`/`project_clients` 每轮重建）。`sync` 返回 `pruned` 统计。
  - 事件文件被删除/改名：只删除对应 `ingest_files` 游标，**已入库事件保留为历史**；`verify`
    把缺失源文件记为 `stale`（不是 `problems`），因此删除事件不会让 `verify` 永久失败，
    下一轮 `sync` 后 stale 清空。

### 4.3 多客户端/多机器一致性

- 同一 home 内所有客户端事件都在共享盘；**一台机器跑 ingester** 即可覆盖全部客户端。
- 其他机器的客户端只写文件，不写 DB；需要看大屏时：
  - 方案 A（推荐）：在大屏所在机器上跑 ingester + serve；
  - 方案 B：ingester 机器定期 `snapshot --out monitor/dashboard.html` 到共享盘，其他机器直接打开静态页；
  - 方案 C（后续）：只读 HTTP API 反代，不共享 SQLite 文件。

---

## 5. 数据模型（SQLite）

### 5.1 表（核心）

```sql
-- 维度（所有 *_epoch 由采集器从 ISO UTC 转换，范围查询只用 epoch）
projects(project_id PK, name, status, phase, created_by, owner,
         created_at, created_epoch, updated_at, updated_epoch, version,
         goal_key, plan_version, goal_json, policy_json, raw_json)
clients(client_id, host, first_seen, first_seen_epoch, last_seen, last_seen_epoch,
        agents_count, last_event_at, PRIMARY KEY(client_id))
project_clients(project_id, client_id, first_seen, last_seen, agent_count,
                coordinator_count, worker_count, PRIMARY KEY(project_id, client_id))
agents(project_id, agent_id, client, role, parent_agent, session_id, status,
       capabilities_json, max_concurrency, joined_at, joined_epoch,
       last_seen, last_seen_epoch, raw_json,
       PRIMARY KEY(project_id, agent_id))
tasks(project_id, task_id, parent_task_id, title, type, status, priority, risk_level,
      estimated_cost, created_by, created_at, created_epoch, updated_at, updated_epoch,
      version, objective, outputs_json, acceptance_json, approval_json, raw_json,
      PRIMARY KEY(project_id, task_id))
claims(project_id, task_id, claim_seq, agent_id, client, session_id,
       claimed_at, claimed_epoch, lease_until, lease_epoch, renewed_at, renewed_epoch,
       fencing_token, status, takeover_of, release_reason, raw_json,
       PRIMARY KEY(project_id, task_id, claim_seq))
events(event_id PK, project_id, ts, ts_epoch, agent_id, client, session_id, type,
       task_id, summary, details_json, evidence_json, source_file, ingested_at)
deliveries(project_id, delivery_id PK, task_id, agent_id, status,
           submitted_at, submitted_epoch, verified_at, verified_epoch, verified_by,
           checks_json, tests_json, artifacts_json, raw_json)
approvals(project_id, approval_id PK, tasks_json, requester_agent, client,
          asked_at, asked_epoch, expires_at, expires_epoch, status, decision,
          answered_by, answered_at, answered_epoch, note, raw_json)
notes / decisions / handoffs / pheromone / plan_leases / service_health  -- 略，字段对齐 schema

-- 采集状态
ingest_files(path PK, kind, size, mtime, last_offset, sha256, updated_at)
meta(key PK, value)                 -- schema_version, last_sync_at, home, skill_version
```

### 5.2 关键索引

```sql
CREATE INDEX ix_events_proj_ts   ON events(project_id, ts_epoch);
CREATE INDEX ix_events_agent_ts  ON events(agent_id, ts_epoch);
CREATE INDEX ix_events_task_ts   ON events(task_id, ts_epoch);
CREATE INDEX ix_events_type_ts   ON events(type, ts_epoch);
CREATE INDEX ix_tasks_proj_status ON tasks(project_id, status);
CREATE INDEX ix_claims_live ON claims(project_id, status, lease_until);
CREATE INDEX ix_claims_agent ON claims(project_id, agent_id, claimed_at);
CREATE INDEX ix_agents_client ON agents(project_id, client, last_seen);
CREATE INDEX ix_deliveries_task ON deliveries(task_id, status);
```

### 5.3 核心视图（大屏直接查这些）

```sql
-- 当前客户端有哪些、活跃/过期（epoch 比较；stale 阈值由应用层参数传入更灵活）
CREATE VIEW v_clients AS
SELECT c.client_id, c.host, c.agents_count, c.last_seen, c.last_seen_epoch,
       SUM(CASE WHEN a.last_seen_epoch >= CAST(strftime('%s','now') AS INTEGER) - 900
                THEN 1 ELSE 0 END) AS active_agents
FROM clients c LEFT JOIN agents a ON a.client=c.client_id GROUP BY c.client_id;

-- 蜂群 + 参与者客户端 + 进度
CREATE VIEW v_swarms AS
SELECT p.project_id, p.name, p.status, p.phase, p.created_at, p.updated_at,
       p.owner,
       (SELECT COUNT(*) FROM tasks t WHERE t.project_id=p.project_id) AS tasks_total,
       (SELECT COUNT(*) FROM tasks t WHERE t.project_id=p.project_id
          AND t.status='completed') AS tasks_done,
       (SELECT GROUP_CONCAT(DISTINCT pc.client_id) FROM project_clients pc
          WHERE pc.project_id=p.project_id) AS clients
FROM projects p;

-- 当前 Agent 在干嘛（live claim + last_seen；epoch 比较）
CREATE VIEW v_live_agents AS
SELECT a.project_id, a.agent_id, a.client, a.role, a.parent_agent, a.status,
       a.last_seen, a.last_seen_epoch,
       t.task_id, t.title, t.status AS task_status,
       c.claimed_at, c.claimed_epoch, c.lease_until, c.lease_epoch, c.fencing_token,
       CAST(strftime('%s','now') AS INTEGER) AS now_epoch
FROM agents a
LEFT JOIN claims c ON c.project_id=a.project_id AND c.agent_id=a.agent_id
     AND c.status='active' AND c.lease_epoch >= CAST(strftime('%s','now') AS INTEGER)
LEFT JOIN tasks t ON t.project_id=c.project_id AND t.task_id=c.task_id;

-- 任务池 + 归属（核心表；claim 用最新 seq 的 CTE，见上方说明）
CREATE VIEW v_tasks_enriched AS
SELECT t.project_id, t.task_id, t.parent_task_id, t.title, t.type, t.status,
       t.priority, t.risk_level, t.created_at, t.created_epoch,
       t.updated_at, t.updated_epoch, t.created_by,
       ca.client AS created_by_client, ca.role AS created_by_role,
       cl.agent_id AS claimed_by, cl.client AS claimed_by_client, cl.session_id,
       c.claimed_at, c.claimed_epoch, c.lease_until, c.lease_epoch,
       c.fencing_token, c.claim_seq,
       d.verified_by, d.verified_at, d.verified_epoch,
       d.status AS delivery_status, d.delivery_id
FROM tasks t
LEFT JOIN agents ca ON ca.project_id=t.project_id AND ca.agent_id=t.created_by
LEFT JOIN claims c ON c.project_id=t.project_id AND c.task_id=t.task_id
     AND c.claim_seq = (SELECT MAX(c2.claim_seq) FROM claims c2
                        WHERE c2.project_id=t.project_id AND c2.task_id=t.task_id)
LEFT JOIN agents cl ON cl.project_id=t.project_id AND cl.agent_id=c.agent_id
LEFT JOIN deliveries d ON d.project_id=t.project_id AND d.task_id=t.task_id
     AND d.status='verified'
ORDER BY t.priority DESC, t.created_epoch;
```

> 实现时 `v_tasks_enriched` 用 CTE 取每个任务**最新 claim**（`ROW_NUMBER() OVER (PARTITION BY task_id ORDER BY claim_seq DESC)`），
> 避免一个任务多行；`claim` 归属同时保留历史表供时间线查询。
>
> **时间字段统一约定**：采集时把所有 ISO UTC（`...Z`）转成 `*_epoch INTEGER` 入库，范围/租约/窗口
> 比较全部用 epoch（避免 SQLite 对 `T`/`Z` 文本解析差异），展示时再格式化为本地时间。

### 5.4 进度模型（不造假精度）

任务没有显式 percent 字段，用**阶段 + 时间**表达进度：

| 状态 | 进度 | 说明 |
|---|---:|---|
| `proposed` | 0% | 待发布 |
| `ready` | 5% | 可被认领 |
| `claimed` | 15% | 已认领/租约中 |
| `in_progress` | 40% | 已开工 |
| `needs_approval` | 60% | 等用户/审批 |
| `review` | 75% | 待验收 |
| `completed` | 100% | 已完成（须有 verified delivery） |
| `blocked` / `failed` / `cancelled` / `superseded` | 特殊色 | 不算正常进度 |

- 若事件 `task.progress.details.progress` 存在（未来可选），覆盖表值；
- 同时展示**阶段时间**（created→claimed→started→submitted→verified）和**停留时长**，比单一百分比更有信息量。

---

## 6. 归属模型（谁派发、谁领取、谁验收）

### 6.1 客户端归一化

`client` 在 `agents`/`claims`/`events` 中已有；历史数据里可能出现 `other`（例如 Pi 早期入场写成 other）。
规则：

1. 优先 `agents.client`；
2. 其次 `claim.client` / `event.client`；
3. 若为 `other`/空：从 `agent_id` 模式 `A-<client>-<host>[-wN]` 提取；
4. 仍失败 → `unknown`，并在采集日志告警；
5. 允许 `monitor.config.json.clients.aliases` 覆盖（如 `{"other":"pi"}`）。

### 6.2 任务的四个归属

| 归属 | 来源 | 展示 |
|---|---|---|
| 派发/创建者 | `tasks.created_by` → `agents`（role/client）；`task.created` 事件作为补证 | `创建：<client> / <agent>（coordinator/worker）` |
| 规划者 | `PROJECT.json.owner` / `plan.lease.holder` | 蜂群详情"规划租约" |
| 领取者 | 最新 `claims`（live 或 history）；`task.claim.agent_id` | `领取：<client> / <agent>` + 租约剩余 |
| 验收者 | `deliveries.verified_by`（及 `delivery.verified` 事件） | `验收：<client> / <agent>` + 是否独立 |

> 这是**拉取式任务市场**：没有"管理员分配"字段。所谓"派发"= 创建任务（含协调者拆出的子任务）；
> "领取"= claim。大屏把两者分开显示，避免把创建者误当成执行者。
> 若要区分"协调者创建"与"worker 自己拆子任务"，用 `parent_task_id` + `created_by` 的 role 标注。

### 6.3 扇出树

从 `agents.metadata.role/parent_agent` + `client_slot` 构建：
`coordinator (client) → worker-1/2/3`；每个 worker 展示当前 claim、完成数、最近事件。
用于回答"这个客户端到底用没用子 Agent"。

---

## 7. 监控大屏（简单版）

### 7.1 形态

- **单页 Web**：`python scripts/swarm_monitor.py serve --bind 127.0.0.1 --port 19333`
- 纯标准库：`http.server` + `sqlite3` + 内联 HTML/CSS/JS；**无 CDN、无 npm、无外网**。
- 自动刷新 5s（可配置）；顶部显示 `last_sync` 与数据滞后；DB 只读连接。
- 同时提供：
  - `GET /api/overview`、`/api/swarms`、`/api/agents`、`/api/tasks`、`/api/timeline`、`/api/eval`（JSON）
  - `GET /` 单页
  - `GET /export.json`、`/export.csv?table=...`
- 终端兜底：`swarm_monitor.py clients|swarms|agents|tasks|timeline|eval`（表格/JSON）。

### 7.2 页面结构

```text
┌────────────────────────────────────────────────────────────────────────────┐
│ Agent-Swarm Monitor        last_sync 10:42:03  lag 2s   [⟳] [Export]        │
│ Clients: dsh●3 pi●1 zcode●2 workbuddy●1 claude●2 codex●1     在线 10/12     │
├────────────────────────────────────────────────────────────────────────────┤
│ [总览] [蜂群] [Agents] [任务] [时间线] [评估]                                 │
├────────────────────────────────────────────────────────────────────────────┤
│ KPI: 活跃蜂群 3 | 活跃 Agent 8 | WIP 6 | 24h 完成 42 | 健康分 86 (绿)       │
│ 告警: stale lease 1 | approval pending 1 | blocked 2 | 重复项目 0            │
├────────────────────────────────────────────────────────────────────────────┤
│ 蜂群表                                                                      │
│ 蜂群            状态    阶段      参与客户端          Agent  完成/总  进度  ETA │
│ P-…edrop01      active  impl      dsh,pi,zcode,wb     12     8/15    53%  2h  │
│ P-…video        completed integr.  dsh,claude         6     6/6    100%  —   │
├────────────────────────────────────────────────────────────────────────────┤
│ Agent 表                                                                    │
│ Agent                 客户端    角色        当前任务  状态      已持续  租约剩余 │
│ A-dsh-w2              dsh       worker      T-012     in_progress 14m     16m   │
│ A-claude-…-w1         claude    worker      T-015     claimed    3m      27m   │
│ A-zcode               zcode     coordinator —         idle       —       —     │
│ A-workbuddy-w3        wb        worker      T-018     stale      —       已过期 │
├────────────────────────────────────────────────────────────────────────────┤
│ 任务池（按状态列）                                                           │
│ ready(7) | claimed(2) | in_progress(4) | review(1) | needs_approval(1) | blocked(2) │
│ T-012 渲染批次B3  in_progress 55%  创建 dsh/A-dsh-lead  领取 dsh/A-dsh-w2  验收 — │
├────────────────────────────────────────────────────────────────────────────┤
│ 时间线（最近 50 条，可按 client/agent/task/type 过滤）                         │
│ 10:41:20 task.progress  A-dsh-w2  T-012  ...                                │
└────────────────────────────────────────────────────────────────────────────┘
```

### 7.3 任务表列（必须包含归属）

| 列 | 说明 |
|---|---|
| Task | `T-012` + 标题 |
| Status / Stage | 状态 + 阶段进度条（% + 阶段） |
| Priority/Risk | 优先级/风险 |
| 创建（派发） | `client / agent (role)` + 时间 |
| 领取 | `client / agent` + claim_seq + 租约剩余 |
| 验收 | `client / agent` + 是否独立（不同 client/agent） |
| 年龄/更新时间 | 任务创建至今、最后动作 |
| Parent | 父任务/协调链 |

### 7.4 交互

- 过滤器：项目、客户端、Agent、任务状态、类型、时间窗；
- 点击任务/Agent 打开右侧详情（时间线、claim 历史、delivery、approval）；
- 蜂群详情展示：参与客户端、扇出树、任务池、事件流、审批、交付。
- v1 只读；后续可加"释放过期 claim"等按钮（需另做权限/审计）。

---

### 7.5 关键查询示例（大屏后端直接用）

```sql
-- 1) 当前每个 Agent 在干嘛
SELECT agent_id, client, role, parent_agent,
       COALESCE(task_id,'—') AS task,
       CASE
         WHEN lease_epoch IS NULL THEN 'idle'
         WHEN lease_epoch < CAST(strftime('%s','now') AS INTEGER) THEN 'lease_expired'
         ELSE 'working'
       END AS activity,
       (CAST(strftime('%s','now') AS INTEGER) - claimed_epoch) AS elapsed_seconds,
       (lease_epoch - CAST(strftime('%s','now') AS INTEGER)) AS lease_left_seconds
FROM v_live_agents
ORDER BY activity DESC, last_seen_epoch DESC;

-- 2) 任务：谁创建（派发）、谁领取、谁验收
SELECT task_id, title, status, priority,
       COALESCE(created_by_client,'unknown') || ' / ' || created_by AS created_by,
       COALESCE(claimed_by_client,'—') || ' / ' || COALESCE(claimed_by,'—') AS claimed_by,
       COALESCE(verified_by,'—') AS verified_by,
       CASE WHEN claimed_epoch IS NULL THEN NULL
            ELSE (CAST(strftime('%s','now') AS INTEGER) - claimed_epoch) END AS held_seconds
FROM v_tasks_enriched
ORDER BY priority DESC, created_epoch;

-- 3) 客户端贡献（任务领取/完成/验收）
SELECT client_id,
       SUM(claims) AS claims,
       SUM(completed) AS completed,
       SUM(verified) AS verified
FROM (
  SELECT client AS client_id, 1 AS claims, 0 AS completed, 0 AS verified FROM claims
  UNION ALL
  SELECT COALESCE(claimed_by_client,'unknown'), 0, 1, 0
    FROM v_tasks_enriched WHERE status='completed'
  UNION ALL
  SELECT COALESCE((SELECT client FROM agents a
                    WHERE a.agent_id=v.verified_by LIMIT 1),'unknown'), 0, 0, 1
    FROM v_tasks_enriched WHERE verified_by IS NOT NULL
) GROUP BY client_id;
```

> 这些查询就是"客户端 / 蜂群 / Agent / 任务池 / 派发-领取归属 / 进度"的底层口径；
> 页面只是它们的可视化。若视图返回多行（同一任务多次 claim/交付），后端按 `claim_seq`/`verified_epoch` 取最新。

---

## 8. Skill 评估：能不能工作、能不能如期

### 8.1 评估分两类

**A. 功能闸门（"能工作"）——三态：`pass` / `fail` / `na`；`fail` 即判定 skill 异常，`na` 表示没有数据可判定（既不通过也不失败）：**

| 闸门 | 定义 | 目标 | 何时 `na` |
|---|---|---|---|
| F1 蜂群成形 | 项目存在，参与客户端/Agent ≥ 预期（默认 2 client） | 通过 | 无项目；注册客户端数 < 预期（单客户端不够判定"多客户端成形"） |
| F2 原子认领 | 无同一任务同时多个 active claim；claim_seq/fencing 递增 | 0 冲突 | 还没有任何 claim |
| F3 验证闭环 | 每个窗口内 `completed` 任务有 `verified` delivery | 100% | 窗口内没有已完成任务 |
| F4 独立验收 | 验收者 ≠ 提交者（高风险任务强制；普通任务比例） | ≥80% 独立 | 没有已验收交付 |
| F5 去重 | 重复项目/重复任务 = 0（`duplicates`） | 0 | 范围内少于 2 个项目 |
| F6 审批单点 | 每个项目同时最多 1 个 active approval | 0 违规 | 没有任何审批记录 |
| F7 事件一致性 | `verify`（DB vs 文件）计数一致 | 通过 | 没有已入库事件 |
| F8 扇出有效 | 有 worker 的客户端，worker 至少 claim 过任务 | ≥1 | 配置不要求扇出；或无任何数据且无 worker |

- `functional_pass` 的判定：**无 `fail`** 且 **F1 为 `pass`** 且 **F2/F3/F4 至少一项 `pass`**。
  这样"空转蜂群"（只有空表/零完成/零交付）不会拿到"功能通过"。
- 兼容性：每条闸门仍带布尔 `pass`（= 未失败），旧消费者不受影响；新消费者应读 `status`。

**B. 时间/效率指标（"能否如期"）——持续观测：**

| 指标 | 公式 | 用途 |
|---|---|---|
| 吞吐 | completed / hour（按项目/客户端） | 实际速度 |
| WIP | claimed+in_progress+review | 并行度 vs 容量 |
| 认领延迟 | first claim − task created/ready | 任务市场是否活跃 |
| 周期时间 | completed − first claim（p50/p90） | 单任务快慢 |
| 队列时间 | claim − ready | 积压 |
| 提交→验收 | verified − submitted（p50/p90） | 验收瓶颈 |
| 验收一次通过率 | verified / submitted | 质量 |
| 返工率 | rejected / submitted | 质量 |
| 租约健康 | 过期 active claim / claims；takeover 次数 | 心跳/续租是否正常 |
| 空闲率 | idle agents / active agents | 扇出是否浪费 |
| 客户端贡献 | 各 client claimed/completed/verified 占比 | 是否只有单客户端在干 |
| 跨客户端协作 | 创建者 client ≠ 领取者 client 的比例 | 是否真协作 |
| 审批延迟 | answered − asked（p50/p90） | 人工门是否堵住 |
| ETA | now + remaining / velocity（velocity 用 1h/24h 窗口，取保守值） | 是否如期 |
| 截止期状态 | deadline − ETA；deadline phase（normal/warning/critical） | 风险 |
| 阻塞时长 | blocked 任务的停留时间 | 卡点 |

### 8.2 评分卡（可复算、可解释）

```text
总分 = 100 × (0.30×功能 + 0.25×流动 + 0.20×质量 + 0.15×协作 + 0.10×时间)
```

- **功能**：上述 F1–F8 中**已判定**（pass/fail）的比例（`na` 不计入分母，也不白送通过）；
  没有可判定闸门时为 `null`。
- **流动**：吞吐/WIP 是否匹配容量、队列时间、周期时间是否在目标内；两项都无观测时 `null`。
- **质量**：一次通过率、返工率、证据门失败、非原子任务比例；**没有提交/验收记录时 `null`，
  不合成 50 分**。
- **协作**：扇出利用率、跨客户端 claim/验收、客户端贡献均衡度、handoff；组件全缺时 `null`。
- **时间**：ETA vs deadline、超期任务、审批/阻塞等待；没有 deadline 时 `null`。
- **缺数据 = n/a，不是 0 分也不是满分**：分类为 `null`（大屏显示 `—`），总分只对非 null 分类
  按权重重新归一；所有分类都无数据时总分 `null`（`eval` 打印 `n/a`，`eval_runs.score` 存 NULL）。
- 状态：`≥85 绿`、`60–84 黄`、`<60 红`；**功能闸门任一 `fail` → 直接红，其余分不掩盖**；
  空转蜂群 `functional_pass=false`，不显示绿色"功能通过"。
- `eval_runs` 保存：时间、项目、窗口、skill_version、git commit、config hash、各指标分子/分母、
  总分、失败项、原始 JSON。→ 可比较 v1.5 vs v1.6，判断"这次改动有没有让 skill 变差"。

### 8.3 "能不能如期"的判定

```text
velocity   = completed_in_window / window_hours
remaining  = tasks with status not in (completed, cancelled, superseded, failed)
eta_hours  = remaining / max(velocity, 0.1)
on_track   = (deadline is null) or (now + eta_hours <= deadline_at)
```

同时给出：
- 剩余任务按状态拆分（ready/claimed/in_progress/review/blocked）；
- 按当前 WIP 和客户端数量估算"理论最短完成时间"；
- deadline 三档（normal/warning/critical）+ 逾期任务数；
- 若 velocity=0 且无 active claim → 判定"停摆"，而不是"ETA 很长"。

### 8.4 验收/回归场景（评估 skill 本身）

1. 起 3 个客户端（DSH/Pi/Zcode），输入同一目标，观察：
   - 是否汇合到同一 project（F1/F5）；
   - 是否有 coordinator + worker 扇出（F8）；
   - 任务是否被不同客户端领取（跨客户端协作）；
   - 完成的任务是否都有 verified delivery（F3/F4）；
   - 事件/认领是否有冲突（F2/F7）。
2. 跑 30–60 分钟，导出 `eval.json` + 大屏截图；
3. 换 skill 版本重跑，比较评分卡与指标（回归门禁：功能闸门不得退化）。
4. 人为注入故障（让一个 claim 过期、重复建一个项目），验证监控能报出来（可观测性测试）。

---

## 9. CLI 与 API

```bash
# 采集
python scripts/swarm_monitor.py init
python scripts/swarm_monitor.py sync
python scripts/swarm_monitor.py watch --interval 10
python scripts/swarm_monitor.py rebuild
python scripts/swarm_monitor.py verify          # 完整 integrity_check；HTTP/评估内部用 quick_check

# 查询（人类表格 / --json；--limit 取值 1..2000）
python scripts/swarm_monitor.py clients
python scripts/swarm_monitor.py swarms
python scripts/swarm_monitor.py agents --project P-xxx
python scripts/swarm_monitor.py tasks --project P-xxx --status ready,claimed
python scripts/swarm_monitor.py timeline --agent A-dsh-w2 --limit 200
python scripts/swarm_monitor.py eval --window 1h --json

# 大屏/导出/压测
python scripts/swarm_monitor.py serve --port 19333
python scripts/swarm_monitor.py snapshot --out monitor/dashboard.html
python scripts/swarm_monitor.py bench --events 100000 --json   # W-P2-6
```

> `export --format csv` 尚未实现（Phase 3）；当前用 `query <sql> --limit N` + `snapshot` 替代。

API（只读 JSON，服务端过滤/分页；`limit` 取 1..2000）：

```text
GET /api/overview
GET /api/swarms
GET /api/agents?project=&client=&stale=
GET /api/tasks?project=&status=&client=&agent=&limit=
GET /api/timeline?project=&agent=&task=&type=&limit=
GET /api/eval?window=1h
GET /api/verify?deep=1      # 默认 quick_check；deep=1 才跑完整 integrity_check
GET /api/export
```

- **M4 缓存**：`/api/overview`、`/api/eval`、`/api/verify`、`/api/export` 使用进程内短 TTL 缓存
  （`monitor.config.json` 的 `http_cache_seconds`，默认 5s），每次 `sync` 成功即失效；`overview`
  用单条 SQLite 连接组装（原先每请求 ~6 个连接 + 每次都 `verify` 全量重读事件文件）。
- **P3 参数校验**：`limit` 非整数/负数/超上限在 HTTP 返回 `400 bad_request`，CLI 由 argparse
  以 exit 2 拒绝（不能把 SQLite 的 `LIMIT -1`="无界" 透传）。
- `/api/clients` 默认只统计未归档项目下的客户端（`include_archived` 语义已生效，不再是 no-op）。

---

## 10. 跨机器与安全

- 大屏默认 `127.0.0.1`；需要局域网访问时显式 `--bind 0.0.0.0` + 简单 token（`--token`），并只在内网/VPN。
  - **M2 强制**：非 loopback `--bind` 且没有 `--token` 时 `serve` 拒绝启动（exit 2，
    `INSECURE_BIND`）；确实要在无 token 的局域网暴露时必须显式 `--allow-insecure`（只打印警告）。
  - token 优先 `Authorization: Bearer`；`?token=` 作为一次性 curl 的降级方式仍可用，但响应带
    `X-Auth-Warning: token-in-query`（token 会进浏览器历史/代理日志，不建议日常使用）。
  - token 比较用 `hmac.compare_digest`（常数时间）；未配置 token 时不做鉴权，此时只应绑 loopback。
- SQLite 文件权限 0600；DB 不含密钥；事件 summary 可能含路径，按项目控制访问。
- 单 ingester 写；其他机器只读快照/导出；**绝不把 SQLite 放共享盘**。
- 跨机时大屏可能滞后（取决于 ingester 同步频率），页面必须显示 `last_sync/lag`。
- 跨机器 OV 与本监控无关：OV 是经验层，监控只采文件；可加 OV 健康卡（`ov_check.py` 结果入 `service_health`）。

---

## 11. 实施计划

### Phase 0 — 采集与查询（0.5–1 天）
- `swarm_monitor.py init/sync/rebuild/verify`
- 表：projects/clients/project_clients/agents/tasks/claims/events/ingest_files/meta
- 视图：v_clients/v_swarms/v_live_agents/v_tasks_enriched
- CLI：clients/swarms/agents/tasks
- 测试：幂等 sync×2、rebuild=增量、截断最后一行、文件截断、归属 join、client 归一化

### Phase 1 — 大屏（0.5–1 天）
- `serve`：总览/蜂群/Agent/任务池/时间线
- API + 自动刷新 + 过滤器 + 详情抽屉
- 只读连接；`last_sync` 横幅；空态/异常态
- 测试：urllib 冒烟、SQL 注入防护（参数化）、页面无外链

### Phase 2 — 评估（0.5–1 天）
- `eval`：功能闸门 F1–F8 + 流动/质量/协作/时间指标 + 加权分
- `eval_runs` 历史；`--json/--markdown`；failure list 可解释
- 验收场景脚本（3 客户端/6 任务）+ 故障注入测试
- 回归门禁：功能闸门失败 → CI/人工阻断

### Phase 3 — 跨机/增强（按需）
- snapshot 到共享盘；多 ingester 只读合并（后续）
- 告警 webhook/邮件（可选）；Grafana 直连（可选）
- 只读 API token/反代；保留策略（事件全留，视图可按周归档）

### 验收标准
- **已实现并验证**（`tests/test_monitor.py`，2026-11-02）：
  - 连续 sync 两次数据量不变；rebuild 与增量一致；v1 库自动迁移（保留 eval_runs）；双项目同名
    `DL-001` 不互相覆盖；半行截断不推进 offset。
  - **M3 对账**：删除 agent/delivery/approval/note/task 源文件后下一轮 `sync` 会 prune（`pruned`
    统计）；删除整个项目目录后项目及其派生行、clients 全部清零；删除事件文件后 `verify` 只报
    `stale`（不失败），`sync` 后 stale 清空且事件历史保留。
  - **M4 缓存/连接**：`overview`/`eval`/`verify` 缓存生效且 `sync` 后失效；`verify(use_cache=True)`
    返回缓存而 `verify()` 保持新鲜；`overview` 单连接组装，`verify` 走 `quick_check`
    （`deep=True` 才完整校验）。
  - **M5 空数据**：空 home 的 `eval` 全部闸门 `na`、`functional_pass=false`、`score=null`、分类全
    `null`；有任务但零交付时 `quality=null` 且 F4=`na`（不再合成 50 分/平凡通过）。
  - **M2/P3**：非 loopback 无 token 的 `serve` 拒绝启动（`INSECURE_BIND`）；`--allow-insecure`
    只警告；`?token=` 响应带 `X-Auth-Warning`；HTTP/CLI `limit` 越界分别 400 / exit 2。
  - HTTP `/health`、token 401、`limit=abc` 400、`/api/verify`；`include_archived` 参数不再是 no-op。
- **性能（W-P2-6，`bench` 实测，开发机）**：10 万事件 / DB 41MB —— `sync` ≈ 5.0–5.5s（目标
  <1s，**未达标**：冷启动全量 ingest），`overview` 冷 ≈ 380ms（目标 <100ms，**未达标**）、缓存
  命中 ≈ 0ms，`eval` 冷 ≈ 355ms，`verify` quick ≈ 230ms / 完整 ≈ 1.6s。首屏依赖缓存，实测
  <1s。换机器/数据集请重跑 `bench --events 100000` 并回填本段。
- **仍未验证（Phase 3）**：100 万事件规模；同一场景两次 `eval` 是否严格同分（浮点/顺序依赖）；
  多项目并发 + 多客户端时的 HTTP 延迟；监控异常注入对 `claim_task.py` 的影响（设计只读，未实测）。
- 大屏能回答 §1 的 10 个问题。
- 391 现有测试保持全绿（含 monitor 19 个测试）。

---

## 12. 风险与开放问题

### 风险
| 风险 | 处理 |
|---|---|
| DB 滞后 | 显示 lag；watcher 10s；关键页面标注"数据截至" |
| 共享盘 SQLite 损坏 | 禁止放共享盘；单机 ingester；可重建 |
| client 字段 `other` | 归一化 + alias 配置；未知显示 unknown |
| 没有显式 progress% | 用阶段+时间；不伪造百分比 |
| 事件 schema 漂移 | 通用列 + raw_json；未知 type 保留 |
| 评估被"刷活动" | 只看 verified 完成、独立验收、返工；活动量不作为成绩 |
| 归档/演示项目噪音 | `exclude_projects` 配置；默认只显示 active/paused |
| 时钟偏移 | 用事件 ts；跨机顺序以追加顺序 + ts 排序；显示告警 |

### 需要你确认
1. 大屏只在本机看，还是要局域网/多机访问？
2. "派发"是否就按"任务创建者"理解（拉取式没有管理员分配），还是你有单独的派发动作需要记录？
3. 评估是**按需**跑，还是 watcher 每分钟自动落评分快照？
4. 是否需要历史对比（v1.5 vs v1.6）与回归门禁？
5. 是否要包含 archived/demo 项目？
6. 默认健康阈值按 §8.2 的初始值可以吗？
7. v1 是否坚持只读（不做"释放过期 claim"按钮）？

---

## 附录 A：完整 DDL（草案）

```sql
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS projects(
  project_id TEXT PRIMARY KEY, name TEXT, status TEXT, phase TEXT, created_by TEXT,
  owner TEXT, created_at TEXT, created_epoch INTEGER, updated_at TEXT,
  updated_epoch INTEGER, version INTEGER, goal_key TEXT, plan_version INTEGER,
  goal_json TEXT, policy_json TEXT, raw_json TEXT);
CREATE TABLE IF NOT EXISTS clients(
  client_id TEXT PRIMARY KEY, host TEXT, first_seen TEXT, first_seen_epoch INTEGER,
  last_seen TEXT, last_seen_epoch INTEGER, agents_count INTEGER, last_event_at TEXT);
CREATE TABLE IF NOT EXISTS project_clients(
  project_id TEXT, client_id TEXT, first_seen TEXT, first_seen_epoch INTEGER,
  last_seen TEXT, last_seen_epoch INTEGER, agent_count INTEGER,
  coordinator_count INTEGER, worker_count INTEGER,
  PRIMARY KEY(project_id, client_id));
CREATE TABLE IF NOT EXISTS agents(
  project_id TEXT, agent_id TEXT, client TEXT, role TEXT, parent_agent TEXT,
  session_id TEXT, status TEXT, capabilities_json TEXT, max_concurrency INTEGER,
  joined_at TEXT, joined_epoch INTEGER, last_seen TEXT, last_seen_epoch INTEGER,
  raw_json TEXT, PRIMARY KEY(project_id, agent_id));
CREATE TABLE IF NOT EXISTS tasks(
  project_id TEXT, task_id TEXT, parent_task_id TEXT, title TEXT, type TEXT,
  status TEXT, priority INTEGER, risk_level TEXT, estimated_cost INTEGER,
  created_by TEXT, created_at TEXT, created_epoch INTEGER, updated_at TEXT,
  updated_epoch INTEGER, version INTEGER, objective TEXT, outputs_json TEXT,
  acceptance_json TEXT, approval_json TEXT, raw_json TEXT,
  PRIMARY KEY(project_id, task_id));
CREATE TABLE IF NOT EXISTS claims(
  project_id TEXT, task_id TEXT, claim_seq INTEGER, agent_id TEXT, client TEXT,
  session_id TEXT, claimed_at TEXT, claimed_epoch INTEGER, lease_until TEXT,
  lease_epoch INTEGER, renewed_at TEXT, renewed_epoch INTEGER, fencing_token TEXT,
  status TEXT, takeover_of TEXT, release_reason TEXT, raw_json TEXT,
  PRIMARY KEY(project_id, task_id, claim_seq));
CREATE TABLE IF NOT EXISTS events(
  event_id TEXT PRIMARY KEY, project_id TEXT, ts TEXT, ts_epoch INTEGER,
  agent_id TEXT, client TEXT, session_id TEXT, type TEXT, task_id TEXT,
  summary TEXT, details_json TEXT, evidence_json TEXT, source_file TEXT,
  ingested_at TEXT);
CREATE TABLE IF NOT EXISTS deliveries(
  project_id TEXT, delivery_id TEXT PRIMARY KEY, task_id TEXT, agent_id TEXT,
  status TEXT, submitted_at TEXT, submitted_epoch INTEGER, verified_at TEXT,
  verified_epoch INTEGER, verified_by TEXT, checks_json TEXT, tests_json TEXT,
  artifacts_json TEXT, raw_json TEXT);
CREATE TABLE IF NOT EXISTS approvals(
  project_id TEXT, approval_id TEXT PRIMARY KEY, tasks_json TEXT,
  requester_agent TEXT, client TEXT, asked_at TEXT, asked_epoch INTEGER,
  expires_at TEXT, expires_epoch INTEGER, status TEXT, decision TEXT,
  answered_by TEXT, answered_at TEXT, answered_epoch INTEGER, note TEXT,
  raw_json TEXT);
CREATE TABLE IF NOT EXISTS ingest_files(
  path TEXT PRIMARY KEY, kind TEXT, size INTEGER, mtime REAL,
  last_offset INTEGER, sha256 TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS eval_runs(
  run_id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, window TEXT,
  project_id TEXT, skill_version TEXT, git_commit TEXT, config_hash TEXT,
  score REAL, functional_pass INTEGER, metrics_json TEXT, failures_json TEXT);
```

### 附录 B：指标实现提示

- 时间统一存 `*_epoch`（ISO UTC 转换）；窗口用 `[now-window, now]`；展示再格式化本地时间。
- 一次通过率：按 `deliveries` 的 `verified`/`submitted`（同一任务可能多次提交，用最新 attempt + 历史）。
- 独立验收：`verified_by` 与 `deliveries.agent_id` 不同，且 client 不同更优（分两档）。
- claim 归属：取 `claim_seq` 最大且 `status in (active, completed)`；被 takeover 的前序 claim 进时间线。
- ETA：若没有 deadline，显示理论 ETA + "未设截止期"。
- 事件去重/排序：`ORDER BY ts_epoch, event_id`（同秒多事件稳定）。
- 归档项目默认排除；`--include-archived` 可看。
- 客户端容量：从 `swarm.py agents --json` 或 `swarm.config.json.max_agents_per_client` 读取，
  大屏显示每 client `active/capacity/slots_free`。

