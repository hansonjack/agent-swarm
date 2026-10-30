# 一键入场实录 — 同一段目标文本，两个客户端

这就是用户的工作流：每个客户端输入**同一段** `/agent-swarm <目标>` 文本，Agent 内部执行一条
入场命令。下面是 `run_demo.py` 真实跑出来的结果（不是手写）。

## 1. 用户输入（每个客户端完全相同）

```text
Produce a verified cross-client capability matrix for the agent-swarm skill.
Constraints: no network access required; python standard library only.
Acceptance: matrix lists at least 3 clients with a verified/assumed column, and every row cites evidence.
```

## 2. 客户端 A（dsh）先入场

```bash
python scripts/discover_project.py enter --goal-file goal.txt \
  --agent A-dsh-demo --client dsh \
  --capabilities research,implementation,testing,documentation --json
```

返回（节选）：

```json
{
  "action": "created",
  "project_id": "P-goal-d2da9b021254",
  "goal_key": "d2da9b021254f98c",
  "agent_id": "A-dsh-demo",
  "client": "dsh",
  "needs_plan": true
}
```

`needs_plan: true` → 客户端 A 作为首批入场者分解任务、补齐验收标准，然后认领开工。

## 3. 客户端 B（claude-code）**稍后**用同一段文本入场

```bash
python scripts/discover_project.py enter --goal-file goal.txt \
  --agent A-claude-demo --client claude-code \
  --capabilities testing,verification,research --json
```

返回（节选）：

```json
{
  "action": "joined",
  "project_id": "P-goal-d2da9b021254",
  "goal_key": "d2da9b021254f98c",
  "agent_id": "A-claude-demo",
  "client": "claude-code",
  "needs_plan": true
}
```

`action: "joined"` 且 `project_id` 与客户端 A 完全相同 → 两个客户端进入同一个蜂群；
`needs_plan` 为 `false` 时直接按 `candidates` 认领（`--claim` 可一步认领最优任务）。

## 4. 为什么两条命令必然汇合

```text
goal_key   = sha256(normalize(goal_text))[:16]   # 空白/大小写/NFKC/尾部标点归一化
project_id = "P-goal-" + goal_key[:12]
```

- 同样的文本 → 同样的 `goal_key` → 同样的 `project_id`：先到 `created`，后到 `joined`。
- 并发入场时 `mkdir` 只有一个成功，输者重新读取后 `joined`；不会出现两个项目。
- 改写文本（加客户端名、时间、自己的话术）会得到不同项目 —— 这是蜂群分裂的唯一常见原因，
  所以规则是「逐字使用用户文本」。

## 5. 入场之后（不需要用户分配任务）

| 客户端 | 下一步 |
|---|---|
| 先入场（`needs_plan=true`） | 分解 5–9 个任务 → `update --goal-file` 补齐验收 → `claim` → 开工 |
| 后入场（`needs_plan=false`） | 读 `candidates`/`peers` → `claim` → 开工 |
| 任何客户端 | 任务交付 → 另一个 Agent `verify` → 写 OpenViking 经验 → 认领下一项 |

本次 demo 后续的完整协作轨迹见 `demo-project/`。
