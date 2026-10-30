# 信息素与探索协议（pheromone-and-exploration）

> 适用对象：完成/失败任务后沉淀信号的 Agent，以及用信号调整任务选择的 Agent。
> 数学与上限定义：CONTRACT §8；配置默认值：`swarm.config.json` 的 `pheromone` / `exploration`。

## 1. 何时触发

- 通过 `/agent-swarm <goal>` 的 `enter` 拿到 `candidates` 后用 `recommend` 选任务时（信号参与 boost）。
- 任务 `completed` / `delivery.verified` 之后，路径可复用 → `success_path` 或 `knowledge_reuse`。
- 任务 `failed` 或某方案被证伪 → `failure_path`。
- 某模块待处理任务堆积 → `congestion`；跨能力任务缺搭档 → `collaboration_need`。
- 被证据反复验证的硬约束（版本限制、平台限制）→ `verified_constraint`。
- 选任务前读信号；`score_tasks.py recommend` 会自动融合 boost。
- 定期巡检 `pheromone list`，清理过期信号。

## 2. 前置读取

1. `swarm.config.json:pheromone`：`max_boost`(0.15)、`prune_below_strength`(0.05)、
   `prune_older_than_days`(30)、`decay_lambda_by_kind`。
2. `swarm.config.json:exploration`：`phase_ratios`、`pool_size`(5)。
3. `board/pheromone/*.json` 与 `board/pheromone/archive/`：已有信号，避免重复添加。
4. `PROJECT.json:phase`：决定探索比例。
5. `delivery/*.json`、`research/`、`tests/`、`board/tasks/<task_id>.json:result`：证据来源。
6. `board/events/<日期>.jsonl`：成功/失败/接管历史。

## 3. 信号类型与默认衰减

`kind` 枚举固定为 6 种（`../schemas/pheromone.schema.json`）：

| kind | 语义 | 对选择的期望影响 | 默认 `lambda` | 证据要求（`evidence_refs`） |
|---|---|---|---:|---|
| `success_path` | 某类任务/技术路径被成功走通 | 提升同类任务优先级 | 0.01 | 已验证的交付、测试输出 |
| `failure_path` | 某方案被证明不可行 | 对同类任务**降权**（boost 取负） | 0.02 | 失败日志、`task.failed` 证据 |
| `knowledge_reuse` | 已有研究覆盖该问题 | 优先复用而非重做 | 0.005 | `research/<task>-<slug>.md` |
| `collaboration_need` | 需要两种以上能力配合 | 吸引互补 Agent | 0.05 | 任务 `required_capabilities` + 证据 |
| `congestion` | 某模块任务堆积 | 引导空闲 Agent 分流 | 0.2 | `board/tasks` 计数 + 事件 |
| `verified_constraint` | 经测试确认的硬约束 | 长期提醒，避免重复踩坑 | 0.0002 | 可复现测试或官方文档 |

设计含义：短期热度（`congestion`）快速衰减；硬约束（`verified_constraint`）几乎不衰减，直到被新证据
推翻。`lambda` 可在添加时覆盖，但必须给出理由。

## 4. 证据要求（硬规则）

1. `evidence_refs` 必须非空，且每项指向真实存在的 `delivery/DL-###.json`、`research/...`、
   `tests/...`、`artifacts/...` 或事件中的证据路径。
2. 无证据不得加信号。主观评价（"感觉这个方案更好"）不是信号。
3. 同一 Agent 不得对自己刚完成的任务连续加多个正向信号（防反馈循环）：同一
   `capability_tags + task_ids` 组合在 24h 内最多 1 条；不同证据可合并到已有信号（`updated_at` 更新）。
4. 负向信号必须有可复现失败证据；"我试了没成功"需附命令与退出码。
5. 信号只影响**建议排序**，不得改变任务状态、不得替代审批或验收。

## 5. 步骤：写入信号

```bash
python scripts/score_tasks.py pheromone add --kind success_path \
  --tags research,documentation --tasks T-101,T-104 \
  --p0 0.8 --lambda 0.01 \
  --note "documentation-first tasks passed verification on first attempt" \
  --evidence delivery/DL-001.json tests/T-101.out --json

python scripts/score_tasks.py pheromone add --kind failure_path \
  --tags integration --tasks T-099 \
  --p0 0.6 --note "polling-based resume does not work on this client build" \
  --evidence artifacts/T-099-resume-trace.txt --json
```

规则与产物：
- 分配 `signal_id = PH-###`（项目内 `max+1`），emit `pheromone.adjusted`。
- `p0 ∈ (0,1]`；`lambda >= 0`；`updated_at` 默认等于 `created_at`；`agent_id` 可空。
- 写入 `board/pheromone/<signal_id>.json`，**不要**手工写该目录。

查看：

```bash
python scripts/score_tasks.py pheromone list --json
```

## 6. 衰减公式与 boost 融合

衰减（只读计算，永不修改 `p0`）：

```text
age_days = (now - created_at).total_seconds() / 86400
strength(t) = clamp(p0 * exp(-lambda * age_days), 0, 1)
```

任务评分融合（CONTRACT §8.1）：

```text
sign  = -1 if kind == "failure_path" else +1
boost = clamp(Σ strength_i * sign_i, -max_boost, +max_boost)     # max_boost 默认 0.15
final = clamp(score + boost, -1, 1)
```

信号匹配条件（满足其一）：
1. `signal.capability_tags` 与任务 `required_capabilities` 有交集；
2. `signal.task_ids` 包含该 `task_id`。

要点：
- boost 有上限 `max_boost`，单个 Agent 无法靠刷信号把任务推上天。
- `failure_path` 同分量的 `sign` 为 -1：信号越强，越降权。
- `score` 本身来自 [task-market.md](task-market.md) 第 3 节的六分量公式；boost 只做偏移。
- 复算入口：`python scripts/score_tasks.py explain --task T-101 --json`。

## 7. 剪枝（prune）

```bash
python scripts/score_tasks.py pheromone prune --json
```

规则（CONTRACT A6，normative）：信号**同时满足** `decayed_strength < prune_below_strength`(0.05)
**且** `age_days > prune_older_than_days`(30) 才剪枝，移到 `board/pheromone/archive/`
（不删除、可追溯）。只满足一个条件的一律保留。

- 只低于阈值但还很新的信号保留（可能被后续证据加强）。
- 只很老但仍强的信号保留（`verified_constraint` 的典型形态）。
- **永不**仅因为信号"老"就剪掉有证据支撑的信号；剪枝看的是衰减后强度，不是年龄本身。

## 8. 步骤：探索与利用选择

`exploration` 配置：

| 项目 `phase` | `phase_ratio`（探索概率） | 利用 |
|---|---:|---:|
| `discovery` | 0.7 | 0.3 |
| `design` | 0.5 | 0.5 |
| `implementation` | 0.25 | 0.75 |
| `integration` | 0.15 | 0.85 |

选择流程（`score_tasks.py recommend`）：

1. 候选池 = 可认领任务按 `final` 降序取前 `pool_size`(5)。
2. `exploit_pick` = 池内 `final` 最高者。
3. `explore_pick` = 池内满足任一条件的最高 `final` 者：能力覆盖 < 0.5、`type` ∈
   {`verification`,`research`}、`tags` 含 `explore`。
4. `recommended`：以概率 `phase_ratio` 取 `explore_pick`，否则 `exploit_pick`。
5. 随机种子默认 `sha256(project_id + agent_id + date)`，即同一天同 Agent 结果可复现；
   `--seed N` 可覆盖，`--explore RATIO` 可覆盖比例。

```bash
python scripts/score_tasks.py recommend --limit 5 --json
python scripts/score_tasks.py recommend --limit 5 --explore 0.5 --seed 42 --json
```

输出必含：`exploit_pick`、`explore_pick`、`recommended`、`phase_ratio`、`seed` 以及候选的
`components` 与 `pheromone_boost`。

**探索是建议不是强制**：忽略 `explore_pick` 时必须在任务 `notes` 或 `task.progress` 事件写明理由
（能力不足、依赖未满足、用户明确要求优先交付）。忽略而不记录 = 反馈机制失效。

## 9. 产物

| 产物 | 路径 | 必含 |
|---|---|---|
| 信号 | `board/pheromone/<signal_id>.json` | `signal_id`、`kind`、`capability_tags`、`task_ids`、`p0`、`lambda`、`created_at`、`updated_at`、`note`、`evidence_refs`（非空）、`agent_id`、`version` |
| 归档 | `board/pheromone/archive/<signal_id>.json` | 原信号内容（可追溯） |
| 评分证据 | 事件 `details` | 分量输入、`pheromone_boost`、`final`、`seed`、`phase_ratio` |

结构对齐 `../schemas/pheromone.schema.json`。

## 10. 事件

| 事件 | 触发点 | `summary` 要点 |
|---|---|---|
| `pheromone.adjusted` | `pheromone add` | kind、tags、tasks、p0/lambda、证据 refs |
| `pheromone.adjusted` | `pheromone prune` | 被归档信号数、最大强度、阈值 |
| `task.completed` / `delivery.verified` | 信号来源 | 关联 delivery id（作为证据锚点） |
| `task.failed` | 失败信号来源 | 失败原因与日志路径 |
| `research.published` | 知识复用来源 | 报告路径 |

## 11. 失败与阻塞处理

| 情况 | 动作 |
|---|---|
| `evidence_refs` 为空被拒 | 补齐真实证据路径；仍无证据 → 不加信号，写进任务 `notes`。 |
| 信号与其他信号矛盾 | 比较证据等级与适用版本；必要时开独立验证任务或决策记录，不要删对方信号。 |
| boost 使任务排序明显失真 | 检查是否有单一 Agent 刷信号；`pheromone list` 核对来源，必要时 `prune`，并汇报。 |
| 衰减后仍被误用 | 在任务 `notes` 标注信号可能过时；`verified_constraint` 应追求长期，不要随意剪。 |
| `congestion` 持续不降 | 是分配问题不是信号问题：拆任务或引导空闲 Agent，勿反复加同义信号。 |
| 探索比例与交付压力冲突 | 用 `--explore` 临时下调并记录理由；项目 `phase` 变化时同步更新 ratio。 |

## 12. 反模式

1. **无证据加信号**：把"感觉不错"写成 `success_path`，污染后续排序。
2. **自己给自己刷分**：同一 Agent 对同一批任务叠加多条正向信号。
3. **把信号当规则**：因为 `failure_path` 存在就拒绝尝试，忽略版本/环境差异。
4. **`lambda = 0` 图永久**：强度永不衰减，过时结论长期占权重。
5. **剪掉新鲜弱信号**：刚产生但尚未被证据加强的信号被提前归档。
6. **手工改 `p0` 或直接编辑信号文件**：绕过 `pheromone add` 的证据校验。
7. **把 `congestion` 当任务优先级**：拥堵只是分配提示，不提升业务价值。
8. **忽略 `explore_pick` 且不记录理由**：探索机制被静默关闭。
9. **永远选 `exploit_pick`**：项目错过更优方案；尤其在 `discovery` 阶段。
10. **用 `--seed` 随机挑任务**：可复现选择变成随意选择，无法解释。

## 13. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；入口用同一条 `enter`，候选来自 `enter`/`recommend`，信号不参与项目身份判定。
- [ ] 添加信号前读了现有信号与配置，未重复造同义信号。
- [ ] `evidence_refs` 非空且指向真实 `delivery/`、`research/`、`tests/`、`artifacts/`。
- [ ] `kind` 在 6 种枚举内，`p0 ∈ (0,1]`、`lambda >= 0`，默认 lambda 与 kind 匹配。
- [ ] 理解 boost 上限 0.15 与 `failure_path` 取负的融合方式，未手工改信号文件。
- [ ] prune 按"低于阈值**且**足够老"处理，归档而非删除。
- [ ] 选任务时读了 `recommend` 输出的 `components`/`pheromone_boost`，不是只看一个总分。
- [ ] 忽略 `explore_pick` 时已在 `notes` 或 `task.progress` 记录理由。
- [ ] 探索比例随 `phase` 变化，未把示例表当永久硬规则。
