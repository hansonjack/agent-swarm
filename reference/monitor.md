# 监控与评估（swarm_monitor.py）

> 只读观测：SQLite 是派生索引，不参与任务板/认领/验收；文件仍是唯一权威。
> 方案与数据模型见 `docs/agent-swarm-monitor-plan.md`（仓库外）；本文件只列日常用法。

## 1. 快速开始

```bash
cd <skill-root>
python scripts/swarm_monitor.py init                 # 建库（默认 <home>/monitor/swarm.db）
python scripts/swarm_monitor.py sync                 # 增量采集
python scripts/swarm_monitor.py sync --rebuild       # 全量重建
python scripts/swarm_monitor.py verify               # DB vs 文件一致性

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
```

## 2. 大屏看什么

- **总览**：客户端（active/容量）、蜂群、KPI、告警（过期 claim/待审批/阻塞/重复项目）。
- **蜂群**：参与客户端、Agents、WIP、完成/总数、进度。
- **Agents**：客户端、角色、父 Agent、当前任务、已持续、租约剩余、last_seen。
- **任务**：状态/进度、**创建（派发）client/agent**、**领取 client/agent**、验收者、租约、年龄。
- **时间线**：按项目/客户端/Agent/任务过滤的原始事件。
- **评估**：功能闸门（原子认领/验证闭环/独立验收/去重/审批单点/事件一致/扇出）+ 加权健康分。

> 拉取式任务市场没有"管理员分配"字段：大屏把 `created_by` 显示为"创建（派发）"，
> `claims` 显示为"领取"；两者分开，避免把创建者当成执行者。

## 3. 评估口径

- **能工作（功能闸门）**：F1 蜂群成形、F2 原子认领、F3 验证闭环、F4 独立验收、F5 去重、
  F6 审批单点、F7 事件一致、F8 扇出有效；任一失败 = skill 异常（红色）。
- **能如期**：吞吐、WIP、认领/周期/验收延迟、一次通过率、返工、租约健康、deadline/ETA。
- 评分：`功能30% + 流动25% + 质量20% + 协作15% + 时间10%`；`eval --persist` 落 `eval_runs`，可对比版本。

## 4. 配置（可选）

`<home>/monitor.config.json`：

```json
{
  "db_path": "~/.agent-swarm/monitor/swarm.db",
  "stale_agent_seconds": 900,
  "exclude_projects": ["P-demo-*"],
  "clients": {"aliases": {"other": "pi"}},
  "eval": {"window": "24h", "expected_clients": 2, "expected_fanout": true,
           "independence_target": 0.8}
}
```

## 5. 边界

- 默认只监听 `127.0.0.1`；局域网访问需显式 `--bind 0.0.0.0 --token <token>`，并只在内网/VPN。
- 单机 ingester；**不要把 SQLite 放到 SMB/NFS**；跨机可把 `snapshot` 生成到共享盘。
- 监控失败不影响蜂群：它只读文件；`claim/verify` 从不依赖 DB。
- 没有显式 progress%：任务进度按状态阶段 + 时间展示，不伪造百分比。
