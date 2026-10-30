# 调研协议（research）

> 适用对象：领取 `type: "research"` 或需要为决策提供证据的 Agent。
> 本文件只写操作细节；去重见 [deduplication.md](deduplication.md)，验收见 [verification.md](verification.md)，
> 本机 OV 研究索引见 [openviking-swarm.md](openviking-swarm.md)（local-only，不跨机共享）。

## 1. 何时触发

- 通过 `/agent-swarm <goal>` 的 `discover_project.py enter` 进入项目后，`candidates` 中有研究任务
  （或 `needs_plan=true` 时自己规划出研究任务）。**错峰入场是常态**：不假设其他客户端同时在线，
  研究结论一旦发布到共享盘，任何机器后续都能读取。
- 领取到 `type: "research"` 的任务，或 `required_capabilities` 含 `research`。
- 方案选型、接口行为、版本兼容、失败原因不明，且现有 `research/` 无覆盖。
- 实现/集成阶段发现"假设不成立"，需要可复现证据推翻旧结论（见 [implementation.md](implementation.md)）。
- 高影响决策（部署、发布、删除数据、付款、架构变更）尚无证据锚点。

## 2. 前置读取（先查再调研）

1. `board/tasks/<task_id>.json`：`objective`、`inputs`、`outputs`（研究产物必须是
   `research/<task_id>-<slug>.md`）、`acceptance_criteria`、`dependencies`。
2. `research/` 目录下所有既有报告：优先复用；只有"证据过时/范围不同/结论有缺口"才新建。
3. 本机 OpenViking `<goal_key>/research-index.md` 与 `experience/`（A16.4：client-local，只提示
   "本机以前研究过"，不是跨机共享）：命中按 [openviking-swarm.md](openviking-swarm.md) 步骤 2 处理；
   跨机证据仍以共享盘 `research/`、`decisions/`、`delivery/` 为准。
4. `decisions/*.json`：已经拍板的结论不要重复调研；若证据冲突，按 [recovery.md](recovery.md) 提复核。
5. `board/pheromone/*.json`：`knowledge_reuse`（可复用）与 `failure_path`（已证不可行）信号。
6. `PROJECT.json:policy.high_impact_actions`、`policy.allowed_clients`。
7. 目标与约束：`GOAL.md`、`PROJECT.json:goal.constraints`。
8. 自身能力与租约：`agents/<agent_id>.json`、`claim_task.py status --task T-XXX`。

## 3. 独立性要求（硬规则）

1. 研究任务**不产出实现代码**。研究任务的 `outputs` 只能是 `research/**`、`artifacts/**`、
   `tests/**` 下的证据文件；需要写实现时另建实现任务并在研究中声明依赖方向（研究 → 实现）。
2. 同一任务内不得"边研究边改结论去适配实现"。若实现需要方案，先发布研究结论，再由实现任务引用。
3. 高影响决策的独立复核必须是**不同 Agent、不同证据路径**：官方文档、源码、可复现测试三条路径
   分别交给不同 Agent（或同一 Agent 但声明为独立验证任务，见
   [deduplication.md](deduplication.md) 的 `independent_verification`）。

## 4. 步骤

### 步骤 1 — 认领并确认范围

```bash
python scripts/claim_task.py claim --task T-104 --lease 1800 --json
python scripts/claim_task.py start --task T-104 --reason "begin research" --json
python scripts/validate_task.py show --task T-104 --json
```

租约内工作，按 `claim_renew_seconds`（默认 300s）续租：

```bash
python scripts/claim_task.py renew --task T-104 --lease 1800 --json
```

### 步骤 2 — 写明研究问题与排除范围

在报告开头写清三件事：**要回答什么**、**不回答什么**、**判定完成的边界**。研究问题必须可被证据
回答（"X 是否支持 Y" 可答；"X 好不好" 不可答）。

写报告骨架前先做 OV 查重：按研究问题关键词检索 `<goal_key>/research-index.md` 与 `experience/`；
已有结论仍适用 → 复用并只在任务里补充引用；过时/范围不同 → 在 `notes` 说明差异后继续
（见 [openviking-swarm.md](openviking-swarm.md) 步骤 2）。

### 步骤 3 — 建报告骨架

从项目内 `<project>/templates/RESEARCH_TEMPLATE.md` 复制（skill 源
`../templates/project/research/RESEARCH_TEMPLATE.md`；A11：模板只放 `<project>/templates/`，
不要放进 `research/` 等真实记录目录），重命名为 `research/<task_id>-<slug>.md`，
例如 `research/T-104-client-recovery.md`。报告必须在以下章节全部有内容（空章节写"未覆盖及原因"）：

| 章节 | 必须内容 |
|---|---|
| 头部元信息 | Task、Agent、Client、Date、Status（draft/reviewed/accepted）、Scope |
| Question | 一个精确研究问题 |
| Method | 查了哪些来源（含版本/日期）、执行了什么命令、原始输出落在哪 |
| Evidence | 表格：Claim / Evidence / Source / Version+date / Verified? |
| Findings | 分三段：**已验证事实** / **推断** / **未验证假设** |
| Options compared | ≥1 个备选方案，按兼容性/成本/风险/可靠性/可维护性对比 |
| Conclusion and recommendation | 结论 + 适用条件 + 何时结论失效 |
| Limitations and follow-ups | 未解决项 + 建议后续任务 |
| Evidence index | 每个证据引用到 `artifacts/...` 或 `tests/...` 的真实路径 |

### 步骤 4 — 取证据（按证据等级排序）

| 等级 | 来源 | 使用要求 |
|---|---|---|
| L1 | 可复现测试 / 实际命令输出 | 必须记录命令、版本、退出码、原始输出路径；最有说服力。 |
| L2 | 官方文档 | 记录 URL、访问日期、文档标注的版本。 |
| L3 | 源代码 | 记录仓库、commit/tag、文件路径与行号。 |
| L4 | 论文 / 第三方文章 | 只作背景与线索，不得单独支撑实现决策。 |

证据落盘：

```bash
mkdir -p artifacts
some-command > artifacts/T-104-recovery-trace.txt 2>&1; echo "exit=$?" >> artifacts/T-104-recovery-trace.txt
```

每条证据在 `Findings` 里必须被标注为 `[FACT]`（直接观察）、`[INF]`（由事实推出但未直接观察）、
`[ASSUME]`（未验证假设）。**混淆三者即为不合格调研**；`[ASSUME]` 必须进入
`Limitations and follow-ups` 或实现任务的 `inputs` 待验证清单。

### 步骤 5 — 至少一个备选方案对比

无备选时写明"为何不存在合理备选（例如平台唯一接口）"，不能留空。对比表每列都要有依据或明确写
"unknown（未验证）"。结论必须说明在什么条件下不再成立（版本升级、客户端差异、规模变化）。

### 步骤 6 — 发布报告与证据

```bash
python scripts/publish_event.py emit --type research.published \
  --task T-104 --summary "client recovery: 3 mechanisms, only hooks resumable" \
  --evidence artifacts/T-104-recovery-trace.txt \
  --details '{"report":"research/T-104-client-recovery.md","options":2,"facts":6,"assumptions":2}' --json
```

`research.published` 是"证据已进入共享环境"的唯一信号；只写文件不发事件，其他 Agent 不知道可复用。

### 步骤 7 — 交付验收（研究任务同样要走交付）

研究交付的 `artifacts` 至少包含报告本身，`acceptance` 逐条映射任务验收条件（例如"区分已验证事实与
未验证假设"的 `evidence` 指向报告对应章节行号）：

```bash
python scripts/validate_delivery.py check --file /tmp/DL-research.json --json
python scripts/validate_delivery.py submit --task T-104 --file /tmp/DL-research.json --json
```

`research` 类型**不要求** `tests[]` 有 exit 0 条目（只有
`implementation|testing|integration` 强制要求，见 CONTRACT §7.7），但若做了可复现测试，必须附上
命令与退出码。`check`/`submit`/`verify` 见 [verification.md](verification.md)。

### 步骤 8 — 高影响决策的交叉复核

高影响结论不要只靠一个 Agent 的结论文字。做法：

1. 主研究发布后，另建 `type: "verification"` 或 `type: "research"` 任务，`objective` 写明
   "独立复核 T-104 的结论，使用不同证据路径（源码/最小测试）"。
2. 该任务的 `acceptance_criteria` 必须包含"独立取得证据，不得仅复述原报告"。
3. 结论不一致时：不投票，比较证据等级、版本与适用条件；仍不能收敛则写决策提案：

```bash
python scripts/publish_event.py decision --file /tmp/D-002.json --json
python scripts/validate_task.py transition --task T-105 --to blocked \
  --reason "evidence conflict, awaiting decision D-002" --json
```

决策文件用 `<project>/templates/DECISION_TEMPLATE.json`（skill 源
`../templates/project/decisions/DECISION_TEMPLATE.json`；A11），`options` ≥1，
`evidence`/`dissent` 必须落盘。决策记录后，受影响任务用 `update` 或新建任务引用它。

### 步骤 9 — 沉淀可复用信号

结论可复用时（同一能力/同一批任务）：

```bash
python scripts/score_tasks.py pheromone add --kind knowledge_reuse \
  --tags research,documentation --tasks T-104 \
  --p0 0.6 --evidence research/T-104-client-recovery.md --note "reusable: client recovery matrix" --json
```

`evidence_refs` 为空会被拒绝——无证据不得加信号。信号规则见
[pheromone-and-exploration.md](pheromone-and-exploration.md)。

## 5. 产物

| 产物 | 路径 | 必含 |
|---|---|---|
| 研究报告 | `research/<task_id>-<slug>.md` | 第 4 步表格中的 9 个章节 + `[FACT]/[INF]/[ASSUME]` 标记 |
| 证据原件 | `artifacts/<task_id>-<slug>-*` | 原始日志、截图、benchmark 输出，可复现 |
| 测试证据 | `tests/<task_id>-*.out` | 命令、版本、退出码、输出 |
| 交付记录 | `delivery/DL-###.json` | `summary`、`artifacts`（含报告 hash/bytes）、`acceptance`、`known_limits` |
| 决策（可选） | `decisions/D-###.json` | options、decision、rationale、evidence、affected_tasks |

文件内容与 JSON 结构分别对齐 `<project>/templates/RESEARCH_TEMPLATE.md`（skill 源
`../templates/project/research/RESEARCH_TEMPLATE.md`）与
`../schemas/delivery.schema.json`。**报告路径必须是 `research/<task_id>-<slug>.md`**，
不要写到 `board/` 或 `artifacts/` 根目录。

## 6. 事件

| 事件 | 触发点 | `summary` 要点 |
|---|---|---|
| `task.claimed` | 认领研究任务 | task_id、lease、fencing |
| `task.progress` | 阶段性发现（每 30–60 分钟最多一条） | 已确认/已排除什么，下一步 |
| `research.published` | 报告发布 | 报告路径、结论一句话、备选方案数、假设数 |
| `decision.recorded` | 高影响结论拍板 | decision_id、结论、受影响任务 |
| `delivery.submitted` | 提交研究交付 | delivery_id、报告路径、验收覆盖 |
| `delivery.verified` / `task.completed` | 验收通过 | 验证者、证据路径 |
| `task.blocked` | 缺权限/数据/接口 | 具体缺什么、需要谁提供 |
| `pheromone.adjusted` | 沉淀复用/失败信号 | kind、tags、tasks、evidence |

## 7. 失败与阻塞处理

| 情况 | 动作 |
|---|---|
| 证据不足以下结论 | 把结论降级为 `[ASSUME]`，在 `Limitations` 写明还需什么证据；不要编造"业界普遍认为"。 |
| 关键来源不可访问（无权限/无网络） | `task.blocked`，注明缺的访问权与替代来源；恢复方法见 [recovery.md](recovery.md)。 |
| 研究问题本身不成立 | 不硬凑结论；用 `validate_task.py update` 改 `objective`/`acceptance_criteria` 并说明，或发 `error.reported` 请求重规划。 |
| 与既有结论冲突 | 保留双方证据，建独立复核任务；不得静默覆盖旧报告。 |
| `DEP_UNSATISFIED` | 依赖研究未完成，先做依赖项；不要提前宣称结论。 |
| `LEASE_EXPIRED` / `LEASE_LOST` | 停止写入，重新 `claim --takeover` 或读交接记录（见 [recovery.md](recovery.md)）。 |
| `VERSION_CONFLICT` | 重读任务后重试更新；不要覆盖他人对同一任务的修改。 |
| `BUDGET_EXCEEDED` | 研究成本超预算：缩小范围到单一问题，拆成多个小任务或请求用户裁决。 |

## 8. 反模式

1. **把"我觉得"写成已验证事实**：不标 `[FACT]/[INF]/[ASSUME]`，后续 Agent 直接据此实现。
2. **只查一篇博客就下结论**：L4 证据单独支撑实现决策。
3. **研究里夹带实现**：研究任务直接改 `artifacts/` 下的生产代码，或边做边改结论。
4. **无备选方案**：直接推荐第一个想到的方案，不留比较。
5. **报告不落盘只发事件**：事件说"已研究"，`research/` 找不到文件。
6. **重复调研**：不读 `research/` 与 `knowledge_reuse` 信号，把已解决的问题再查一遍。
7. **忽略版本**：结论不写适用版本，升级后仍被引用。
8. **用投票代替证据**：两个 Agent 说同一结论就算成立；应比较证据路径与可复现性。
9. **隐藏失败实验**：失败的尝试不记录，导致后续 Agent 重复踩坑（应发 `failure_path` 信号）。

## 9. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；用同一条 `enter` 进入项目，研究任务来自 `candidates`/规划，未另建项目。
- [ ] 任务 `outputs` 只含 `research/**`/`artifacts/**`/`tests/**`，没有实现代码混入。
- [ ] 已先检索共享盘 `research/`、`decisions/`、`knowledge_reuse` 信号，再查本机 OV 索引，确认不是重复调研。
- [ ] 报告按 `research/<task_id>-<slug>.md` 落盘到共享盘，9 个章节齐全，其他机器可读。
- [ ] 每条结论标了 `[FACT]/[INF]/[ASSUME]`，`[ASSUME]` 已进入限制/后续任务。
- [ ] ≥1 个备选方案对比，结论写明失效条件。
- [ ] 证据索引指向真实存在的 `artifacts/`/`tests/` 文件，含版本与日期。
- [ ] 已 emit `research.published`（含报告路径与 evidence），可复用结论已加 `knowledge_reuse` 信号。
- [ ] 研究交付已 `check` + `submit`，验收条件逐条映射，未跳过验证。
