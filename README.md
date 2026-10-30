# agent-swarm

本机开箱即用的自主 Agent 蜂群 skill。让本机上多个客户端（DSH、Claude Code、Codex、Zcode、Qwen、
WorkBuddy、豆包等）各自的 Agent，在**同一条 `/agent-swarm <目标>`** 输入下自动汇合为一个蜂群：
自主分解任务、**随机领取任务**、原子认领、并行执行、互相验收、接管失败任务并沉淀经验。
**每个客户端不是只出 1 个 Agent，而是 1 个协调者 + 多个子 Agent（worker）扇出**，worker 也是
独立蜂群成员（自己的 agent id、认领、租约、交付），所以 3 个客户端可以形成 12 个 Agent 的蜂群。
客户端可以**先后陆续入场**、随时领取新任务，不要求同时在线，也不要求同时输入。

跨机器（共享网络盘）是**可选/预留能力**，本机模式不需要任何配置。

## 本机模式（默认，开箱即用）

前提：本机装好 skill（Python 3.9+，仅标准库）。**不需要设置任何环境变量。**

```bash
cd C:\Users\<user>\.agents\skills\agent-swarm
python scripts/swarm.py doctor          # 环境自检
python scripts/swarm.py home            # 默认共享目录：C:\Users\<user>\.agent-swarm
```

然后在**每个客户端**（可先后，不必同时）输入同一条消息：

```text
/agent-swarm 给 X 加导出功能，约束是……，验收要求是……
```

（不支持斜杠命令的客户端，输入「用 agent-swarm 执行：<同一段目标和约束>」。）

每个客户端的 Agent 内部自动执行：

```bash
python scripts/discover_project.py enter \
  --goal-file <逐字保存的用户文本> \
  --agent A-<client>-<host> --client <client> \
  --capabilities <真实能力> \
  --follow 600 --poll-interval 5 \
  --pick random --top-k 5 --jitter-ms 800 --claim --json
```

- 同一段文本 → 同一个 `goal_key` / `project_id`：先到者 `created`，后到者 `joined`。
- 先到者分解 5–9 个任务并补齐验收标准；后到者直接看到任务板，不重做、不重置。
- 没活时 `--follow` 等（默认最多 10 分钟），有活就随机领一个并加抖动，避免同时抢同一个任务。
- 领到后：`start` → 干活 → 交付 → 另一个 Agent 验收 → 再 `enter --follow` 领下一项。

你不需要：建项目、分配任务、指定执行者、维护依赖、通知其他客户端。

## 每个客户端用满子 Agent（扇出，核心能力）

蜂群 = N 个客户端 × 每客户端 M 个 Agent，而不是 N 个 Agent。协调者入场后：

```bash
# 1) 看容量和现有 Agent（默认每客户端 4 个，协调者算 1）
python scripts/swarm.py agents --project <P> --json

# 2) 看可领任务
python scripts/validate_task.py list --project <P> --ready-only --json

# 3) 用本客户端的子 Agent 能力派生 worker（数量 = min(slots_free, 可领任务数)）
#    初始任务 = 填好的 templates/worker/WORKER_PROMPT.md
#    worker: agent id A-<client>-<host>-wN，--role worker --parent-agent A-<client>-<host>
#            独立批次用 --task T-00N 指派；动态任务市场用 pull 模式

# 4) worker 自己的循环：enter --role worker --follow 60 --claim → start → 干活 → submit → 报告
#    连续 3 轮没活退出；LEASE_LOST 立即停写；从不规划、不建任务、不验证自己
```

- 容量硬上限：`defaults.max_agents_per_client`（默认 4，协调者算 1）；超了会
  `CLIENT_CAPACITY_EXCEEDED`。`defaults.agent_stale_seconds`（默认 900s）之外的 Agent 不占槽位。
- 示例：3 个客户端 × (1 协调者 + 3 worker) = **12 个 Agent** 同时从同一任务板认领任务。
- 验收优先级：另一个客户端的 Agent > 同客户端其他 worker > 协调者；高风险任务禁止自我验证。
- 客户端没有子 Agent 能力时单 Agent 工作，并在总结里写 `degraded: no sub-agent capability`。
- 细节：[protocols/worker-fanout.md](protocols/worker-fanout.md)、
  [reference/worker-adapters.md](reference/worker-adapters.md)、
  [templates/worker/WORKER_PROMPT.md](templates/worker/WORKER_PROMPT.md)。

## 常见问题（本机）

**同一目标出现了两个项目 / 两个客户端都说自己是首个规划者？**

先看有没有重复项目：

```bash
python scripts/swarm.py duplicates --json
```

根因通常是目标文本被改写（例如一个客户端传 `D:\edrop`、另一个传 `D:/edrop`，或加了客户端名）。
归一化现在容忍 `\`/`/`、大小写、空白、尾部标点和 `/agent-swarm` 前缀差异，但**额外的词仍会分裂项目**。
修复方式：保留任务更多/产物更全的那个项目，另一个归档（`discover_project.py update --status archived`）
并在规范项目里记录决策；然后各客户端用同一条目标文本重新入场。真实案例复盘见
[examples/incident-2026-10-30-duplicate-goals.md](examples/incident-2026-10-30-duplicate-goals.md)。

**一个项目里会不会被多个客户端各规划一遍？**

不会：`enter` 用**规划租约**（plan lease）只允许一个 Agent 规划；其他 Agent 得到
`planning.owner=false`，只能 `--follow` 等任务出现。非持有者创建第一个任务会被拒绝
（`PLANNING_LEASE_HELD`）。归档项目只读（`PROJECT_ARCHIVED`）。

## 验证本机可用

```bash
python scripts/swarm.py doctor                     # 全绿
python scripts/swarm.py verify-share --concurrency 4   # 本机目录自检
python -m unittest discover -s tests -v            # 151 个契约测试（含 worker 容量/分配）
```

本机上已经跑过一次真实的两客户端接力（项目留在默认 home）：

```bash
python scripts/swarm.py status --project P-goal-8fa085297947
# 或直接看：C:\Users\<user>\.agent-swarm\projects\P-goal-8fa085297947\
#   board/tasks/ delivery/ artifacts/ board/events/
```

体验完可清理（**会删除所有本机蜂群项目**）：

```powershell
Remove-Item -Recurse -Force "$env:USERPROFILE\.agent-swarm"
```

## 为什么能汇合、又不会重复执行

- `goal_key = sha256(normalize(目标文本))[:16]`，`project_id = P-goal-<goal_key[:12]>`：
  同样的输入 → 同一个项目；不同输入 → 不同项目。
- 入场幂等：`mkdir` 原子创建，后到者读取后 `joined`；不同时间入场也指向同一个项目。
- 领任务：能力/优先级/负载评分 → 前 5 个候选 → 加权随机 + 抖动 → 原子认领
  （`O_EXCL` claim + CAS + fencing + 租约）；抢重复时只有一个成功，其余自动换下一个。
- 完成只能由 `validate_delivery verify` 产生：验收条件、产物哈希、测试证据逐项核对。
- 客户端退出后任务不被永久占用：租约过期，其他 Agent 报告 `takeover_ready`，检查交接记录后接管。

## 目录

| 组成 | 作用 |
|---|---|
| `SKILL.md` | 入口：`/agent-swarm` 响应流程、一键入场（含等活/随机领活）、九阶段路由、硬约束 |
| `protocols/` | 可执行协议：目标分解、调研、任务市场、去重、实现、验收、恢复、信息素/探索、记忆、OV 本地记忆、（预留）跨机器 |
| `scripts/` | 引擎：`enter --follow/--pick`、`verify-share`、任务校验、原子认领、事件、交付验收、评分、自检（纯标准库） |
| `schemas/` | 10 份严格 JSON Schema（机器校验的唯一格式来源） |
| `templates/` | 新项目/任务/交付模板 + `worker/` 子 Agent 工作单与 prompt |
| `reference/` | CLI 全量参考、部署清单（本机/跨机器）、子 Agent 适配表 |
| `tests/` | 134 个契约测试（同目标汇合、先后入场、等活、随机领活、并发认领、接管、验收、编码） |
| `examples/` | 真实脚本跑出来的入场实录、错峰入场实录、**扇出实录（1 协调者 + 3 worker）**、两 Agent 协作记录、事故复盘 |

## 安装

把整个目录复制到本机客户端的 skills 目录（共享环境是数据目录，不要复制它）：

| 客户端 | 典型 skills 目录 |
|---|---|
| DSH | `~/.agents/skills/agent-swarm/` |
| Claude Code | `~/.claude/skills/agent-swarm/` |
| Codex | `~/.codex/skills/agent-swarm/` |
| Zcode | `~/.zcode/skills/agent-swarm/` |
| 其他 | 客户端文档给出的 skills 目录 |

同一台机器上的所有客户端默认共享 `~/.agent-swarm`，所以**装好即用**。

## 跨机器（可选，预留）

需要多台机器协作时，把共享目录放 NAS/SMB/NFS，所有机器设置同一个 `AGENT_SWARM_HOME`，
并每台机器跑一次 `swarm.py verify-share`。完整步骤、UNC 示例、调参与故障排除见
[reference/cross-client-setup.md](reference/cross-client-setup.md)；协议见
[protocols/cross-machine.md](protocols/cross-machine.md)。跨机器不影响本机模式的任何行为。

## 依赖

- Python 3.9+（**仅标准库**，无需 pip install；Windows/macOS/Linux）
- 无网络依赖、无 git 依赖（git 仅推荐用于产物版本管理）
- OpenViking 可选：每台机器本地经验记忆，不参与任务调度

## 设计来源

实现 `agent-swarm-skill-design.md` 的协议：环境痕迹协作 + 能力驱动动态分工 + 竞争式任务认领 +
有规则的共识裁决 + 数字信息素与持续反馈。把"靠模型自觉"的部分（入场汇合、原子认领、状态机、
版本、验收、接管）改为脚本强制。
