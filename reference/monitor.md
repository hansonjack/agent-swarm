# 监控与评估（swarm_monitor.py）

> 只读观测：SQLite 是派生索引，不参与任务板/认领/验收；文件仍是唯一权威。
> 方案与数据模型见 `docs/agent-swarm-monitor-plan.md`（随 skill 附带）；本文件只列日常用法。

## 1. 快速开始

```bash
cd <skill-root>
python scripts/swarm_monitor.py init                 # 建库（默认 <home>/monitor/swarm.db）
python scripts/swarm_monitor.py sync                 # 增量采集 + 对账 prune
python scripts/swarm_monitor.py sync --rebuild       # 全量重建
python scripts/swarm_monitor.py verify               # DB vs 文件一致性（完整 integrity_check）

# 大屏（默认只绑本机；--watch 让它在后台每 10s 同步）
python scripts/swarm_monitor.py serve --port 19333 --watch
# 浏览器打开 http://127.0.0.1:19333/

# 终端查询
python scripts/swarm_monitor.py clients
python scripts/swarm_monitor.py swarms
python scripts/swarm_monitor.py agents --project P-xxx
python scripts/swarm_monitor.py tasks --project P-xxx --status ready,claimed
python scripts/swarm_monitor.py timeline --agent A-dsh-w2 --limit 50
python scripts/swarm_monitor.py eval --window 24h --json
python scripts/swarm_monitor.py snapshot --out monitor/dashboard.html

# 合成压测（W-P2-6 验收数字；见 §6）
python scripts/swarm_monitor.py bench --events 100000 --json
```

## 2. 大屏看什么

- **总览**：客户端（active/容量）、蜂群、KPI、告警（过期 claim/待审批/阻塞/重复项目）。
- **蜂群**：参与客户端、Agents、WIP、完成/总数、进度。
- **Agents**：项目、客户端、角色、父 Agent、当前任务、已持续、租约剩余、last_seen；
  `activity` 除活跃 claim 外，最近 `activity_window_seconds`（默认 180s）内任何非心跳事件
  （task.progress/delivery/approval 等）也算 working，`activity_basis` 显示 claim / recent_event /
  stale / lease_expired——协调者在没有认领时也不会被误标 idle。
- **任务**：状态/进度、**创建（派发）client/agent**、**领取 client/agent**、验收者、租约、年龄。
- **时间线**：按项目/客户端/Agent/任务过滤的原始事件。
- **评估**：功能闸门（pass/fail/**n/a**）+ 加权健康分；缺少数据的分类显示 `—`/`null`。

> 拉取式任务市场没有"管理员分配"字段：大屏把 `created_by` 显示为"创建（派发）"，
> `claims` 显示为"领取"；两者分开，避免把创建者当成执行者。

## 3. 评估口径

- **功能闸门三态**：`pass` / `fail` / `na`。
  - `na` = 没有足够数据判定（例如 F1 只有 1 个客户端、F3 窗口内没有已完成任务、F4 没有已验收
    交付、F2 还没有任何 claim、F5 不到 2 个项目、F6 没有审批记录、F7 没有事件、F8 无 worker
    且无数据）。`na` **既不算通过也不算失败**，不会把"空转蜂群"刷成绿色。
  - `functional_pass` = 无 `fail` 且 F1 `pass` 且 F2/F3/F4 至少一项 `pass`。空转蜂群（没有任何
    实质闸门被判定）一律 `functional_pass=false`。
  - 任一 `fail` = skill 异常（红色）。
- **分类分数**：功能30% + 流动25% + 质量20% + 协作15% + 时间10%。某个分类没有观测时是
  `null`（显示 `—`），**不合成 50/100 分**；总分只对可用的分类按权重重新归一。完全没有数据
  时 `score=null`（`eval` 打印 `n/a`，`eval_runs.score` 存 NULL）。
- **能如期**：吞吐、WIP、认领/周期/验收延迟、一次通过率、返工、租约健康、deadline/ETA。
  `eval --persist` 落 `eval_runs`，可对比版本（`score` 可能为 NULL，表示未测量）。

## 4. 配置（可选）

`<home>/monitor.config.json`：

```json
{
  "db_path": "~/.agent-swarm/monitor/swarm.db",
  "stale_agent_seconds": 900,
  "http_cache_seconds": 5,
  "activity_window_seconds": 180,
  "exclude_projects": ["P-demo-*"],
  "clients": {"aliases": {"other": "pi"}},
  "eval": {"window": "24h", "expected_clients": 2, "expected_fanout": true,
           "independence_target": 0.8}
}
```

`http_cache_seconds` 控制 HTTP 热路径缓存（overview/eval/verify）；默认 5s 且每次 `sync`
成功后立即失效。CLI 与测试永远读新鲜数据（`verify` 可用 `use_cache` 参数显式开启缓存）。

## 5. 边界

- **对账 prune（M3）**：`sync` 以文件为权威做对账——源文件删除/改名后，下一轮 `sync` 会删掉
  DB 里对应的 `agents` / `tasks` / `claims` / `deliveries` / `approvals` / `notes` /
  `decisions` / `handoffs` / `pheromone` / `plan_leases` 行，整个项目目录消失时连同项目行一起
  清理；返回值里的 `pruned` 给出删除统计。事件文件被删除只清 `ingest_files` 游标，已入库事件
  保留为历史；`verify` 把"文件已不在"记为 `stale`（不是失败），所以删除事件不会让 verify 永远红。
- **缓存（M4）**：HTTP 大屏的 `/api/overview`、`/api/eval`、`/api/verify`、`/api/export` 走
  进程内短 TTL 缓存，`sync` 后失效；`overview` 用单条 SQLite 连接组装，`verify` 用
  `PRAGMA quick_check`（完整 `integrity_check` 只在显式 CLI `verify` 里跑）。
- **安全（M2）**：默认只监听 `127.0.0.1`。非 loopback `--bind` 必须配 `--token`，否则拒绝启动
  （exit 2，`INSECURE_BIND`）；确实要在无 token 的局域网暴露时显式加 `--allow-insecure`（只警告，
  风险自负，仅限内网/VPN）。token 优先 `Authorization: Bearer <token>`；`?token=` 作为一次性
  curl 的降级方式仍可用，但响应会带 `X-Auth-Warning: token-in-query`（会进浏览器历史/代理日志）。
- **limit 上限**：HTTP `?limit=` 与 CLI `--limit` 都限制在 `1..2000`；非法值 HTTP 返回 400、
  CLI exit 2（SQLite 的 `LIMIT -1` 表示无界，不能透传）。
- 单机 ingester；**不要把 SQLite 放到 SMB/NFS**；跨机可把 `snapshot` 生成到共享盘。
- 监控失败不影响蜂群：它只读文件；`claim/verify` 从不依赖 DB。
- 没有显式 progress%：任务进度按状态阶段 + 时间展示，不伪造百分比。

## 6. 性能基线（bench，2026-11-02 实测）

`python scripts/swarm_monitor.py bench --events 100000 --json` 在开发机（Windows / Python 3.13 /
本机 SSD，合成数据 1 项目 / 4 agents / 20 tasks / 10 deliveries / 10 万事件，DB 约 41MB）实测：

| 指标 | 实测 | 方案 §11 目标 | 结论 |
|---|---|---|---|
| `sync`（10 万事件，全量首次） | ≈ 5.0–5.5 s | < 1 s | **未达标**（冷启动全量 ingest；日常增量只读新行） |
| `overview`（冷，单连接 + 评估） | ≈ 380 ms | < 100 ms | **未达标**（受 10 万事件聚合限制） |
| `overview`（缓存命中） | ≈ 0 ms | < 100 ms | 达标（大屏轮询走缓存） |
| `eval`（冷） | ≈ 355 ms | — | 可接受（定时任务） |
| `verify`（quick_check，热路径） | ≈ 230 ms | — | 可接受 |
| `verify`（完整 integrity_check，CLI） | ≈ 1.6 s | — | 仅显式校验时付出 |
| 首屏（缓存命中 + 浏览器渲染） | < 1 s | < 1 s | 达标（依赖本机浏览器） |

> 这些数字只代表当前开发机与合成数据，不作为发布承诺；换机器/换数据集请重跑 `bench` 并把
> 结果写回本表。**未验证**：同场景两次 eval 是否严格同分（浮点/顺序依赖）、100 万事件规模、
> 多项目/多客户端并发下的 HTTP 延迟。
