# 部署清单 — agent-swarm（本机默认 / 跨机器可选）

## 0. 本机模式（默认，先做这个）

前提：本机装好 skill（Python 3.9+，仅标准库）。**不需要设置任何环境变量。**

```bash
cd C:\Users\<user>\.agents\skills\agent-swarm
python scripts/swarm.py doctor        # 环境自检（应全绿）
python scripts/swarm.py home          # 默认共享目录：C:\Users\<user>\.agent-swarm
```

- 同一台机器上的所有客户端默认共享 `~/.agent-swarm`，**装好即用**。
- 每个客户端先/后输入同一条 `/agent-swarm <目标>` 即可（顺序随意）。
- 数据都在 `~/.agent-swarm` 下；删掉该目录 = 清空所有本机蜂群项目。

## 1. 放置 skill

把整个 `agent-swarm/` 目录复制到本机客户端的 skills 目录，目录名保持 `agent-swarm`：

| 客户端 | 典型 skills 目录 |
|---|---|
| DSH | `~/.agents/skills/agent-swarm/`（Windows `C:\Users\<user>\.agents\skills\`） |
| Claude Code | `~/.claude/skills/agent-swarm/` |
| Codex | `~/.codex/skills/agent-swarm/` |
| Zcode | `~/.zcode/skills/agent-swarm/` |
| 其他 | 客户端文档指定的 skills 目录 |

**不要**把 skill 目录当数据目录；数据在 `~/.agent-swarm`。每台机器/客户端各自有一份 skill 代码，
状态才共享。

## 2. 本机数据目录

```text
C:\Users\<user>\.agent-swarm\
├── swarm.config.json
├── .lock/
└── projects/<project_id>/
    ├── PROJECT.json  GOAL.md  PLAN.md  README.md
    ├── board/tasks/ board/claims/ board/events/ board/pheromone/
    ├── agents/ research/ decisions/ handoffs/
    ├── artifacts/ tests/ delivery/ templates/
```

查看：

```bash
python scripts/swarm.py status --project P-goal-xxxxxxxxxxxx --json
python scripts/validate_task.py list --project P-goal-xxxxxxxxxxxx --json
python scripts/claim_task.py available --project P-goal-xxxxxxxxxxxx --agent A-<client>-<host> --json
```

清理（示例项目体验完后）：

```powershell
Remove-Item -Recurse -Force "$env:USERPROFILE\.agent-swarm"
```

## 3. 客户端逐个输入（先后皆可）

在每个客户端输入**同一条**消息（内容一致是唯一硬要求）：

```text
/agent-swarm <目标 + 约束 + 已有材料>
```

不支持斜杠命令的客户端输入「用 agent-swarm 执行：<同一段>」。

Agent 内部自动执行（无需用户介入）：

```bash
python scripts/discover_project.py enter --goal-file <逐字保存的用户文本> \
  --agent A-<client>-<host> --client <client> --capabilities <真实能力> \
  --follow 600 --poll-interval 5 --pick random --top-k 5 --jitter-ms 800 --claim --json
```

- 同一段文本 → 同一个 `project_id`：先到 `created`，后到 `joined`。
- 后到者看到当前任务板：已完成的不重做、已认领的不重复领；没活就等
  （`wait_status=timeout` 是正常结果）。
- 随机领取：从前 5 个候选里加权随机 + 抖动，避免多个客户端同时抢同一个任务。
- **不要**让 Agent 改写目标文本（加机器名/时间/自己的话术会导致分裂成不同项目）。

## 4. 本机验证清单

- [ ] `python scripts/swarm.py doctor` 退出 0
- [ ] `python scripts/swarm.py home` 输出 `C:\Users\<user>\.agent-swarm`
- [ ] `python scripts/swarm.py verify-share --concurrency 4` 退出 0（本机目录也应通过）
  - v1.9 起 `hardlink_atomic_publish` 是 **critical**：共享盘不支持硬链接时自检 exit 2，并在 notes 说明
    `create_json_exclusive` 会降级为直接 O_EXCL 写（崩溃窗口可能留半写 claim/lease）。
- [ ] 客户端 A 输入目标 → 生成项目与 5–9 个任务
- [ ] 客户端 B（可稍后）输入同一段 → `joined`，看到 A 的任务与认领
- [ ] B 能验证 A 的交付（共享同一 home，hash 重算通过）
- [ ] `validate_task.py lint` errors=0
- [ ] 同一任务被两个客户端同时认领时，一个成功、一个 `CLAIM_TAKEN`（退出 3）

## 5. 跨机器（可选，预留能力）

需要多台机器协作时才做。要求：共享目录支持 **原子 `mkdir`**、**`O_CREAT|O_EXCL`**、
**`os.replace`**。SMB/NFS 通常满足；同步盘（OneDrive/坚果云等）不满足，不要用。

### 5.1 创建共享（Windows 示例，任一台常开机）

```powershell
# 管理员 PowerShell
New-SmbShare -Name swarm -Path D:\swarm -FullAccess "Domain Users"
# 无域时可用 -FullAccess Everyone（仅限可信内网）
```

### 5.2 各机器挂载并配置

```powershell
$env:AGENT_SWARM_HOME = "\\nas\swarm"      # UNC（推荐）
# 或 net use Z: \\nas\swarm 后 $env:AGENT_SWARM_HOME = "Z:\swarm"
```

也可写进 `~/.agent-swarm.json`：`{"home": "\\\\nas\\swarm"}`。

### 5.3 每台机器自检共享盘

```bash
python scripts/swarm.py verify-share --home \\nas\swarm --concurrency 4 --json
```

- 退出 0：可用。按 `recommendations` 调整共享盘 `swarm.config.json`：

```json
{"defaults": {"stale_lock_seconds": 300, "lease_seconds": 3600, "lock_timeout_seconds": 60}}
```

- 退出 2：该盘缺少原子语义或延迟过高，不要用；继续本机模式或换共享盘。

### 5.4 常见问题

| 现象 | 处理 |
|---|---|
| `LOCK_TIMEOUT` 频繁 | 调大 `stale_lock_seconds`/`lock_timeout_seconds`，或检查网络 |
| 两个 Agent 同时领到同一任务 | 同步盘不支持 `O_EXCL`；跑 `verify-share` 确认并换盘 |
| 事件行丢失/乱序 | 同步盘不保证追加可见性；改用 SMB/NFS |
| 路径找不到 | 用 UNC 写法（`\\server\share`），`swarm.py home` 打印解析结果 |

协议细节见 `protocols/cross-machine.md`。

## 6. OpenViking（跨客户端共享记忆）

- **一个蜂群共用一个 OV 服务 + 同一租户 key**；所有客户端把 OV MCP 指向同一个 URL
  （本机 `http://127.0.0.1:1933/mcp`；跨机 `http://<OV主机IP>:1933/mcp`）。
- 共享命名空间：`viking://resources/agent-swarm/<goal_key>/`（`README.md`、`presence/`、
  `experience/`、`research-index.md`、`decisions/` 摘要）；显式写资源才会跨客户端可见。
- OV 是 last-write-wins 的**经验层**，不承担任务调度/认领/租约；冲突以共享盘为准。
- 工具名因客户端而异（`search`/`find`/`read`/`write`/`remember`），协议只要求等价能力。
- 某客户端未配置 OV → 它只能共享盘协作；OV 不可用不影响蜂群完成，不要伪造写入。
- 逐客户端配置、跨机暴露、验证步骤见 [openviking-shared-setup.md](openviking-shared-setup.md)。

## 7. 客户端能力矩阵（逐项验证）

| 能力 | 验证方法 | 影响 |
|---|---|---|
| skill 加载 | 客户端处理一个多 Agent 目标，观察是否读到 `SKILL.md` | 不能加载则无法参与 |
| 执行 shell/python | 执行 `python scripts/swarm.py doctor` | 不能执行则降级模式 |
| 访问共享 home | `swarm.py doctor` + `home` 正常 | 本机默认必然满足 |
| 后台/长任务 | 跑超过单轮时长的任务并观察是否继续 | 影响租约时长与接管频率 |
| 外部唤醒 | 别的客户端写任务后能否被唤起 | 通常不能，见 §9 |
| 并发 subagent | 能否并行跑多个子代理 | 影响单机内部分工 |

把结果写进 `agents/<id>.json` 的 `metadata`，让其他 Agent 知道哪台机器能做什么。

## 8. Agent 身份

- `agent_id` 格式 `A-<client>-<host>`，如 `A-dsh-pc01`、`A-claude-pc01`；同机不同客户端用不同 client。
- 同一客户端多会话可用不同 `--session`，但建议复用同一 `agent_id`。
- 能力通过 `enter --capabilities` 登记；虚报会污染评分。
- 并发上限 `agents/<id>.json` 的 `max_concurrency`。

## 9. 唤醒限制（必须向用户说明）

共享环境**不能唤醒已关闭的客户端**。任务写进共享目录 ≠ 另一客户端会自动恢复。

可行做法：

1. 需要参与的客户端保持常驻（长会话/守护进程/定时轮询）。
2. 由用户或外部调度器按需唤起客户端，再让它执行 `enter --follow`。
3. 轮询方案：客户端每 N 分钟 `enter --follow 300 --claim` + `swarm.py status`；
   限制频率避免刷屏。
4. 无法唤醒时：任务留在共享环境，由在线 Agent 继续；完成声明里说明"哪些能力因客户端离线未被验证"。

不要假装别的客户端会响应；不要因为写了任务就宣布已被接管。

## 10. 权限与安全

- 各客户端权限不同：高风险操作（部署、付款、改价、退款、删数据、发布）必须走
  `needs_approval` + 用户批准，且只在具备该权限的客户端执行。
- 共享目录（本机默认也在用户目录下）不要写密钥/token/隐私数据到事件、交接、研究中。
- 本机数据目录按用户权限保护；跨机器时共享目录建议协作组可写、其他人只读。
