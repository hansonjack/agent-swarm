# 事故复盘：同一目标分裂成两个项目、两套 25 视频计划（2026-10-30）

## 发生了什么

用户在 **DSH、Zcode、WorkBuddy** 三个客户端先后输入同一句：

```text
/agent-swarm 把D:\edrop 下的产品都各自做一个对应的视频
```

结果两个项目各自规划了一套 25 视频计划，用户看到"三个都说自己是第一个入场者"。

## 现场证据（真实数据，非模拟）

| 项目 | 创建者 | 时间 (UTC) | 当时的 goal 文本 | goal_key |
|---|---|---|---|---|
| `P-goal-10d7f07d9627` | `A-zcode-desktop-2bhcmhj` | 06:04:45 | `把D:\edrop 下的产品都各自做一个对应的视频` | `10d7f07d96271b76` |
| `P-goal-d0142621bf1d` | `A-workbuddy-workspace` | 06:04:55 | `把D:/edrop 下的产品都各自做一个对应的视频` | `d0142621bf1d480e` |

- 两个 goal 文本**只差路径分隔符**：`\` vs `/`。
- DSH 在 06:15 以同一句入场，命中了 Zcode 的项目（同一个 `goal_key`），当时该项目还没有任务，
  于是 DSH 也拿到 `needs_plan=true`，在 06:17 规划了自己的 7 个任务；WorkBuddy 在另一个项目
  06:12 规划了 8 个任务。这就是"两套 25 视频"的来源。

## 根因（两个，都已修）

1. **目标身份归一化不完整**：`normalize_goal` 没有把 `\` 与 `/` 视为同一字符，也没有剥掉
   `/agent-swarm` 前缀。同一句话因书写格式不同得到不同哈希 → 不同项目。
2. **没有唯一规划者**：`needs_plan` 只看"项目里有没有任务"，不看"是否已有 Agent 正在规划"。
   两个客户端先后入场时都可能规划，产生并行任务集。

## 修复（CONTRACT A17，已实现并回归测试）

| 修复 | 行为 |
|---|---|
| A17.1 目标归一化 | NFKC、大小写、空白、尾部标点之外，新增：剥 `/agent-swarm` / `用 agent-swarm 执行：` 前缀；`\` ≡ `/`；合并重复 `/`。`D:\edrop` 与 `D:/edrop` 现在哈希相同 |
| A17.2 相似度兜底 | 确定性项目不存在时，先按归一化目标精确匹配，再按相似度 ≥0.92（短目标必须完全一致）加入已有项目，返回 `matched_by=goal_similarity`；不会对归档项目"复活" |
| A17.3 规划租约 | 空项目只有拿到 `board/plan.lease.json` 的 Agent 能规划（`needs_plan=true`）；其他 Agent 得到 `needs_plan=false` + `wait_status=planning`，只能等任务出现；非持有者创建第一个任务被拒（`PLANNING_LEASE_HELD`，退出 3） |
| A17.4 归档项目只读 | 归档项目上的 claim/create/submit/verify 等一律 `PROJECT_ARCHIVED`（退出 4），避免继续产生重复产物 |
| A17.5 重复项目检测 | `swarm.py duplicates` 列出同目标的项目组并给出 `suggested_canonical` |

回归测试：v1.1 全量 217 个测试全绿（事故发生时 144 个），其中包含本事故的逐条复现（`D:\` / `D:/` / 带前缀三种写法必须落到
同一个 `project_id`；第二个客户端不得再规划；非持有者建首个任务必须失败；归档项目只读）。

## 现场处置（已执行）

1. 规范项目：`P-goal-d0142621bf1d`（含 `artifacts/products_manifest.json` 与 8 任务计划：
   调研→模板/资产→文案→TTS→两批渲染 16+9→QC，覆盖 25 款产品）。
2. 重复项目 `P-goal-10d7f07d9627`：
   - 已 `link --relation supersedes` 到规范项目；
   - 已 `update --status archived`（只读）；
   - 其中的 6 个认领已释放，后续写入会被归档保护拒绝。
3. 规范项目内已记录决策 `D-001`（保留哪个项目、为什么、反对意见）。
4. 三个客户端用**同一句**重新入场，现在都会得到：
   `action=joined`、`matched_by=deterministic`、`needs_plan=false`、同一 `project_id`。

## 现在应该怎么做

1. **先停掉仍在旧项目里工作的 DSH/Zcode/WorkBuddy 会话**（它们可能还在归档项目里操作，
   新代码会拒绝并报 `PROJECT_ARCHIVED`）。
2. 三个客户端重新输入同一句目标（可以写 `D:\edrop` 或 `D:/edrop`，已等价）。
3. 每个客户端都会加入 `P-goal-d0142621bf1d`，从现有 8 个任务里认领；只有"25 视频"一套计划。
4. 检查：

```bash
cd C:\Users\<user>\.agents\skills\agent-swarm
python scripts/swarm.py duplicates --json                  # 应为 {"groups":[]}
python scripts/discover_project.py show --project P-goal-d0142621bf1d
python scripts/validate_task.py list --project P-goal-d0142621bf1d
python scripts/validate_task.py lint --project P-goal-d0142621bf1d --json   # errors/warnings 应为空
```

## 以后如何避免

- 每个客户端都输入**同一段文本**，不要加客户端名/时间/自己的话术（额外的词仍会导致分裂）。
- 同一目标只会有一个规划者；非规划者看到 `wait_status=planning` 时应等待，不得另起计划。
- 如果怀疑分裂，先 `swarm.py duplicates --json`，不要各自继续规划。
