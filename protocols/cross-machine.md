# 跨机部署协议（cross-machine，可选/预留）

> 本机模式（默认，零配置）**不需要本文**；只有把多台机器接到同一块共享网络盘时才参考。
>
> 适用对象：在不同机器上运行、共用同一块网络盘的客户端与 Agent。
> 依据：CONTRACT A16.1（共享网络 home + `verify-share`）；A16.2/A16.4 见
> [goal-decomposition.md](goal-decomposition.md) 与 [openviking-swarm.md](openviking-swarm.md)。

## 1. 何时触发

- 第一次把某台机器接入蜂群，或换了一台机器/换了一个共享盘挂载点。
- `enter` 报 `HOME_UNAVAILABLE`、`LOCK_TIMEOUT` 频率异常，或事件/交付出现"看不到"。
- 共享盘变慢、换 NAS/SMB/NFS、或有人报告 claim 频繁互相抢。
- 需要在另一台机器上验证别人的交付 hash（验收、接管、审计）。

## 2. 前置读取

1. A16.1 与本文第 3、5 节；`swarm.config.json` 现有覆盖（`defaults.stale_lock_seconds`、
   `defaults.lease_seconds`、`defaults.claim_renew_seconds`）。
2. `python scripts/swarm.py home --json`：确认解析出的 home 与 `home_source`
   （`flag|env|config|cwd|default`），且**不在** skill 目录内（A14）。
3. `PROJECT.json:policy.lease_seconds` 与 `goal.budget`。
4. 共享盘自身的挂载信息：UNC / 挂载点 / 权限 / 剩余空间；不要用本机盘符假设别的机器。

## 3. 部署模型（A16）

```text
machine A (dsh)      machine B (claude-code)      machine C (zcode)
    |                     |                          |
    +------- SMB/NFS/NAS 共享目录 ------------------+
          \\fileserver\swarm\home  ==  /mnt/swarm/home  ==  Z:\swarm\home
                         |
                  <HOME>/projects/<project_id>/{board,research,decisions,handoffs,delivery,artifacts,tests}
```

规则：
1. 共享 board 只靠"同一个目录"成立；各机挂载路径/盘符**可以不同**，但必须是同一份数据。
   协议与脚本只使用 `projects/<id>` 下的相对结构；`PROJECT.json` 存 id，不存绝对路径。
2. OpenViking 是**共享经验层**：各机器客户端连同一个 OV 主机（`http://<OV主机IP>:1933/mcp`，
   同一租户 key，A16.4），共享 `viking://resources/agent-swarm/<goal_key>/`；权威事实仍以共享盘
   `research/`、`decisions/`、`handoffs/`、`delivery/`、`artifacts/` 为准。OV 只在内网/VPN 暴露。
3. 客户端错峰入场：不假设同时在线；共享盘状态就是协作事实（见 [goal-decomposition.md](goal-decomposition.md) 1.2）。
4. 任何机器都能验证交付：`artifacts/` 的 `sha256`/`bytes` 与 `delivery/*.json` 记录都在共享盘上，
   重新计算即可，不需要上传服务。
5. **目标文本里的路径写法由归一化统一（A17.1）**：`D:\edrop` ≡ `D:/edrop`，`\` 统一成 `/`；
   不要因为本机是 Windows 就把用户目标里的 `/` "修正"成 `\`（或反之），也不要在目标文本里补本机
   挂载路径。同一段目标在不同机器上必须算出同一个 `goal_key`。
6. 若怀疑同一目标被建成了两个项目（例如 `enter` 返回 `matched_by=goal_similarity` 但 board 已另有
   项目）：先跑 `python scripts/swarm.py duplicates --json`，报告 `groups`/`suggested_canonical`；
   相似目标保护（A17.2）**不能**替代规划租约（A17.3）——空项目仍需单一 owner 规划。

## 4. 步骤

### 步骤 1 — 挂载共享盘并指向同一个 home

```bash
# Linux/macOS（SMB 示例；NFS 用 mount -t nfs）
sudo mount -t cifs //fileserver/swarm /mnt/swarm -o username=swarm,uid=$(id -u)
export AGENT_SWARM_HOME=/mnt/swarm/home

# Windows（UNC 或已映射盘符都可以；不要假设别人也看到 Z:）
set AGENT_SWARM_HOME=\\fileserver\swarm\home
```

- 也可以写 `~/.agent-swarm.json` = `{"home": "<本机可见的路径>"}`（每台机器各写各的，内容不同）。
- `--home` > `AGENT_SWARM_HOME` > `~/.agent-swarm.json` > `<cwd>/.agent-swarm`（仅当已存在）>
  `~/.agent-swarm`（A14）。**第一次跨机部署必须显式设置**，否则会各自落到本机默认目录，
   形成互不相通的"假蜂群"。
- home 不允许落在 skill 目录内；`swarm.py home --json` 自查。

### 步骤 2 — 每台机器自检共享盘（强制）

```bash
python scripts/swarm.py verify-share --home "$AGENT_SWARM_HOME" --concurrency 4 --json
```

- 它在 `<HOME>/.share-check/<uuid>/` 内跑跨进程自测并清理：mkdir 原子竞争、`O_EXCL` 创建竞争、
  `os.replace` 原子覆盖 + 回读、硬链接原子发布（v1.9 起 critical）、追加写入可见性与顺序、
  往返延迟 median/p95、mtime 粒度。
- exit 0 才可在该 home 上认领/交付；exit 2 表示至少一个 critical check 失败 → 换挂载/修权限，
  **不要**带着不通过的自检去 `enter --claim`。
- `init_swarm.py check` 只是单进程快速子集：writable / `O_EXCL` create+delete / `os.replace` /
  append；延迟 >200ms/op 打印 warning 但不失败。

### 步骤 3 — 应用 recommendations

`verify-share` 输出 `recommendations`，按共享盘实测延迟给出下限：

| 字段 | 公式（p95 单位 ms） | 用途 |
|---|---|---|
| `stale_lock_seconds_min` | `max(120, ceil(p95/1000)*10)` | 写入 `swarm.config.json:defaults.stale_lock_seconds` |
| `lease_seconds_min` | `max(300, stale*2)` | 写入 `defaults.lease_seconds`（或 `PROJECT.json:policy.lease_seconds`） |
| `poll_interval_seconds` | `max(5, ceil(p95/1000)*3)` | 作为 `enter --follow ... --poll-interval N` 的下限 |

```json
{
  "defaults": {
    "stale_lock_seconds": 240,
    "lease_seconds": 1200,
    "claim_renew_seconds": 300
  }
}
```

- `swarm.config.json` 的覆盖是 authoritative（A16.1）；不要只在命令行传一次就以为全局生效。
- `claim_renew_seconds` 必须显著小于 `lease_seconds`（默认 300 vs 1800）；慢盘上把 renew 提前，
  不要卡在到期前几秒。
- `poll_interval` 低于推荐值会放大锁竞争与事件噪音；高于推荐值会降低吞吐，按实测取。

### 步骤 4 — 加入（错峰）

```bash
python scripts/discover_project.py enter \
  --goal-file /tmp/agent-swarm-goal.txt \
  --agent "$AGENT_SWARM_AGENT" --client "$AGENT_SWARM_CLIENT" \
  --pick random --top-k 5 --jitter-ms 800 --claim \
  --json
```

- `jitter-ms` 是随机 sleep 再 claim：多台机器即使同一分钟入场，也不会同时抢同一任务；
  上限 5000。慢盘可适当调大（800–2000）。
- 没有可认领任务时用 `--follow 900 --poll-interval 15` 有界等待；`poll-interval` 用步骤 3 的下限。

### 步骤 5 — 跨机验收/接管时读共享盘

1. 交付记录：`delivery/DL-###.json` 的 `artifacts[].path/sha256/bytes`。
2. 在**本机**或共享盘直接重算：

   ```bash
   python -c "import hashlib,sys;d=open(sys.argv[1],'rb').read();print(hashlib.sha256(d).hexdigest(),len(d))" \
     "$AGENT_SWARM_HOME/projects/<project_id>/artifacts/<file>"
   ```

3. 与记录逐字比较；不一致即 `ACCEPTANCE_UNMET`，不要用本机缓存副本替代共享盘原件。
4. 事件、claim、任务状态一律以共享盘为准；共享 OV/本地记忆只能作参考。

### 步骤 6 — 慢盘的运行期处置

- `LOCK_TIMEOUT` 增加：先把 `stale_lock_seconds` 调到 `verify-share` 推荐值以上，再重试一次。
- 租约提前续：renew 间隔取 `claim_renew_seconds` 的一半开始；跨机时钟用 NTP 同步（时间戳都是 UTC）。
- 事件 `agent.heartbeat` 保持 ≤60s/次；follow 轮询不要用极短 `--poll-interval`。
- 大文件交付：先在本地生成、一次 `os.replace` 到共享盘，再用交付记录固定 hash；不要边写边被验证。

## 5. 产物

| 产物 | 位置 | 说明 |
|---|---|---|
| 共享 home | `$AGENT_SWARM_HOME/projects/<id>/` | 所有机器同一份；协议不存绝对路径 |
| 自检记录 | `artifacts/verify-share-<agent_id>.json`（可选） | 保存 `verify-share` 输出，供排障 |
| 配置覆盖 | `<home>/swarm.config.json` | `stale_lock_seconds` / `lease_seconds` 按实测调整 |
| 交付与证据 | `delivery/`、`artifacts/`、`tests/`、`board/events/` | 都在共享盘，任何机器可验证 |

## 6. 事件

不新增事件类型。跨机问题用现有事件记录：

| 事件 | 何时 | `summary` 要点 |
|---|---|---|
| `error.reported` | `verify-share` 失败、共享盘不可用、hash 不一致 | home、失败 check/命令、exit code、影响面 |
| `agent.heartbeat` | 跨机长任务存活证明 | 机器/客户端、last_seen |
| `task.blocked` | 慢盘导致无法在租约内完成 | 阻塞点、需要的输入/资源 |

## 7. 失败与阻塞处理

| 情况 | 动作 |
|---|---|
| `verify-share` exit 2 | 不在该盘认领/交付；修挂载/权限/协议（SMB 版本、locking 选项），换盘后重跑。 |
| home 解析到本机默认目录 | 显式 `--home`/`AGENT_SWARM_HOME`/`~/.agent-swarm.json`；否则各机形成互不相通的假蜂群。 |
| 各机路径字符串不同 | 正常：只共享 `projects/<id>` 相对结构；禁止代码/协议比较绝对路径。 |
| 延迟高、mtime 粒度 1s | 不靠 mtime 排序，靠事件；按 recommendations 抬高 stale/lease，缩小事件频率。 |
| 时钟偏差 | 全部时间戳用 UTC + NTP；偏差大时 lease 可能提前/延后到期，按 recovery.md 判定。 |
| 挂载断开后恢复 | 重新 `verify-share`；`lint` 检查状态一致性；不根据离线期间本地缓存直接交付。 |
| 交付 hash 与共享盘不符 | 以共享盘重算为准；重新提交新交付，不要改记录里的 hash。 |

## 8. 反模式

1. **只用盘符/绝对路径判断同一性**：`Z:\` 与 `/mnt/swarm` 可以是同一目录，也可能不是；用 home 解析 + 相对结构。
2. **跳过 `verify-share` 直接认领**：SMB/NFS 的原子语义不等于本地盘，claim 可能在跨机时失效。
3. **把 OV 当任务板/执行权**：OV 虽共享，但 last-write-wins、无原子认领；presence 只是 advisory（A16.4）。
4. **多机各有自己的 home**：形成多个互不相通的"假蜂群"，事件与任务对不上。
5. **慢盘上沿用本地默认 lease**：租约在正常操作期间过期，任务被误接管。
6. **用事件写入时间/mtime 推断先后**：跨机时钟与粒度不可靠，顺序以事件追加顺序为准。
7. **边写大文件边提交交付**：验证方读到半成品，hash 必不一致。
8. **不记录 verify-share 输出**：慢盘问题无法复盘。

## 9. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线，共享盘才是事实来源；每台机器显式设置同一个共享 home。
- [ ] 没有改写目标文本里的路径分隔符/本机挂载路径；`D:\edrop` 与 `D:/edrop` 由 A17.1 归一为同一 `goal_key`。
- [ ] 怀疑重复项目时已跑 `swarm.py duplicates --json` 并报告；未把 similarity 保护当作规划租约的替代。
- [ ] 已在**本机**跑 `swarm.py verify-share --home <HOME> --json`，exit 0，并保存输出。
- [ ] 已按 `recommendations` 写 `swarm.config.json`（stale_lock/lease）或 `--poll-interval` 下限。
- [ ] 没有在协议/脚本/命令里假设别的机器看到相同盘符或绝对路径。
- [ ] `swarm.py home --json` 的 `home_source` 正确，且 home 不在 skill 目录内（A14）。
- [ ] `enter` 带 `--jitter-ms` 与有界 `--follow`，慢盘上 `--poll-interval` 不低于推荐值。
- [ ] 跨机验收只看共享盘 `delivery/` + `artifacts/` 重算 hash，未用本机缓存替代。
- [ ] 慢盘问题已用 `error.reported`/`task.blocked` 记录，未用新的自造事件类型。
