# 记忆与经验沉淀协议（memory）

> 适用对象：所有 Agent。任务级状态与权威知识留在共享工作目录；可复用经验才进共享 OpenViking。
> 机制依据：CONTRACT §2（swarm home）、§4.2（`PROJECT.json:memory`）、**A16.4（共享 OV）**、
> 设计文档 §14；OV 用法见 [openviking-swarm.md](openviking-swarm.md)。

## 1. 何时触发

- 收到 `/agent-swarm <goal + context>` 并 `discover_project.py enter` 之后（可选）：在共享 OV 检索
  与该目标相关的旧经验（见 [openviking-swarm.md](openviking-swarm.md) 步骤 1）。
- 会话启动、接手任务前：按第 3 节顺序检索已有记忆，避免重复劳动。
- 任务 `completed` / `delivery.verified` / `task.failed` 之后：判断是否值得沉淀到**共享** OV 或共享盘。
- 发现某条既有记忆已过时/被证伪：修正或标注，不静默沿用。
- 准备把某方案写成"项目经验"之前：先查重（第 5 节）。

## 2. 三层记忆

| 层 | 内容 | 写入方式 | 权威性 |
|---|---|---|---|
| **共享工作目录**（网络盘上的 `projects/<project_id>/`） | 目标与计划（`PROJECT.json`、`GOAL.md`、`PLAN.md`）、任务状态（`board/tasks/`）、认领（`board/claims/`）、事件（`board/events/`）、短共享上下文（`board/notes/`，`board.py`）、研究（`research/`）、决策（`decisions/`）、交接（`handoffs/`）、交付（`delivery/`）、产物（`artifacts/`）、测试证据（`tests/`） | 只通过 `scripts/*.py` 与真实文件写入；事件 append-only，notes 不可变 | **跨机唯一事实来源** |
| **共享 OpenViking**（一个蜂群一个 OV 服务/租户） | 跨客户端经验（`experience/`）、研究索引（`research-index.md`）、项目索引 `README.md`、轻量 presence、可选决策摘要；**所有客户端可见** | 客户端 OV 工具（`search`/`find`/`read`/`write`/`remember`，名称随客户端；`scripts/` 本身不联网） | 共享参考，**不是**项目状态、租约或任务板 |
| **客户端本地会话** | 当前会话推理、临时草稿、客户端专属配置 | 客户端自身 | 仅对当前会话有效，其他客户端/机器不可见 |

边界：
- 任务、认领、租约、进度、阻塞、产物索引**只能**在共享工作目录，不进 OV 当作状态。
- **跨客户端知识共享**：所有客户端连同一个 OV 服务 + 同一租户 key，共用命名空间
  `viking://resources/agent-swarm/<goal_key>/`；显式写资源才是共享的，各客户端自动抽取的
  peer 私有记忆不保证可见。跨机用 OV 主机的内网 URL（详见
  [../reference/openviking-shared-setup.md](../reference/openviking-shared-setup.md)）。
- OV 里"某方案可用"是历史经验，落地前仍要按当前版本/环境影响重新验证（见
  [research.md](research.md) 证据等级），且证据必须能在共享盘找到。
- 客户端本地记忆不能作为交接依据；交接必须写 `handoffs/`（见 [recovery.md](recovery.md)）。
- OV 服务不可达/某客户端未配置 OV：继续共享盘协作并记录降级；不得伪造"跨客户端已共享"。

## 3. 步骤：检索顺序（先近后远，先硬后软）

1. **共享工作目录**（跨机事实）：
   - `PROJECT.json`、`GOAL.md`、`PLAN.md`；
   - `board/tasks/*.json`、`board/claims/`、`board/events/`（最近事件）、`agents/`；
   - `board/notes/`（v1.1 短共享上下文：`board.py snapshot` 取未读，`board.py grep --types FAIL`
     找已证伪路径）；`research/`、`decisions/`、`handoffs/`、`delivery/`、`artifacts/` 清单。
2. **共享 OpenViking**（跨客户端，可选但推荐）：按 `enter` 返回的 `goal_key` 检索
   `viking://resources/agent-swarm/<goal_key>/` 的 `README.md`、`research-index.md`、`experience/`；
   命中后必须回到第 1 层确认是否仍适用于本项目版本。工具不可用/该客户端未配置则静默跳过
   （见 [openviking-swarm.md](openviking-swarm.md) 第 6 节）。
3. **客户端本地会话**：只用于理解本次任务上下文，不作为他人可见的证据。

查询工具：

```bash
python scripts/validate_task.py list --json            # 当前项目任务全景
python scripts/board.py snapshot --agent <A> --json    # 未读短发现/失败教训/在做什么
python scripts/board.py grep --words "<表达式>" --types FAIL --json  # 全历史布尔检索
python scripts/publish_event.py tail --limit 20 --json # 最近事实
python scripts/score_tasks.py pheromone list --json    # 项目内复用/失败信号
```

共享 OV 检索用客户端提供的记忆接口；结果为**跨客户端历史经验**，引用时必须标注来源与时间，
 不得当成当前项目的事实断言，也不能代替共享盘上的证据。

## 4. 任务完成后可沉淀什么

只有满足"有证据 + 可复用 + 非项目临时状态"三条件才沉淀：

| 类别 | 条件 | 沉淀内容 | 落点 |
|---|---|---|---|
| 经验证方案 | `delivery.status == "verified"` + 可复现证据 | 方案要点、适用版本/环境、失效条件、证据路径 | 共享 OV + 共享 `research/` 引用 |
| 失败原因 | `task.failed` 或 `failure_path` 信号 + 可复现日志 | 尝试了什么、为何失败、如何避免 | 共享 OV + `pheromone`（`failure_path`） |
| 有效执行策略 | 同类任务 ≥2 次成功（跨任务证据） | 分工/顺序/工具组合、成本区间 | 共享 OV + `success_path` 信号 |
| 技能改进 | 反复出现的流程缺陷 | 对 `SKILL.md`/`protocols/`/`scripts/` 的具体修改建议 | 建任务或决策，**不直接改**他人 scope 的文件 |

**不沉淀**：任务临时进度、当前 claim/租约/fencing token、未验证假设、某次会话的临时路径、
用户隐私与凭证、可被项目状态直接查询到的事实（重复存会漂移）。

## 5. 步骤：写入前查重（knowledge_reuse）

1. 项目内查重：
   ```bash
   python scripts/score_tasks.py pheromone list --json
   ```
   已有 `knowledge_reuse` 覆盖同一问题 → 复用/补充该信号（更新 `note`、追加 `evidence_refs`），
   不新增同义信号。
2. 共享 OpenViking 内查重：按问题关键词检索 `<goal_key>/experience/` 与 `research-index.md`
   （见 [openviking-swarm.md](openviking-swarm.md) 步骤 2）；命中则更新原条目（追加版本/日期/反例），
   不复制一份新条目。注意 OV 只是经验层，是否仍适用要回共享盘验证；某客户端未配置 OV 时它看不到。
3. 有对应任务/报告时先关联：`evidence_refs` 指向 `research/<task_id>-<slug>.md`、
   `delivery/DL-###.json`、`tests/*.out`。
4. 证据不足时**不写**长期记忆；先按 [research.md](research.md) 补证据或按
   [deduplication.md](deduplication.md) 建独立复核任务。

写入后必须留共享痕迹（否则其他 Agent 不知道有这条经验）：

```bash
python scripts/score_tasks.py pheromone add --kind knowledge_reuse \
  --tags research,documentation --tasks T-104 \
  --p0 0.6 --evidence research/T-104-client-recovery.md \
  --note "reusable: client recovery matrix, applies to build >= 2026-09" --json
```

## 6. 硬规则：OpenViking 不能替代任务调度与客户端唤醒

1. 把新任务写进 `board/tasks/` **不会**唤醒离线客户端。Claude Code/DSH 等是否会自动恢复执行，
   取决于该客户端是否有持续运行或外部唤醒能力；没有就只能等其下次启动时自行 `enter`。
2. 因此：任务分配、认领、租约、交接、验收全部依赖共享工作目录 + 脚本；OV 只提供跨客户端经验。
3. 不要因为"记忆里有 Agent 做过类似任务"就等待某个 Agent 出现；需求仍要通过任务市场发布
   （见 [task-market.md](task-market.md)），由当前在线的 Agent 认领。
4. 不要用 OV 存储 live claim/租约/进度并在恢复时据此推断任务归属——以
   `board/claims/` 与 `claim_task.py status` 为准（见 [recovery.md](recovery.md)）。
5. **A16.4 部署事实**：所有客户端连同一 OV 服务 + 同一租户 key，共用
   `viking://resources/agent-swarm/<goal_key>/`。OV 只做共享经验/索引（experience、研究索引、
   轻量 presence、决策摘要）；权威事实与跨机知识仍以共享盘 `research/`、`decisions/`、
   `handoffs/`、`delivery/`、`artifacts/` 为准。OV 的 presence 只是 advisory，不是执行权依据，
   也不得据 OV 推断其他机器状态。`memory.openviking_enabled: false`（用户明确关闭）或 OV
   工具不可用/该客户端未配置时静默降级，降级不影响共享盘协作。

## 7. 产物

| 产物 | 路径 | 必含 |
|---|---|---|
| 项目内经验引用 | `research/<task_id>-<slug>.md` / `delivery/DL-###.json` | 证据、适用版本、失效条件 |
| 复用/失败信号 | `board/pheromone/<signal_id>.json` | `knowledge_reuse` / `failure_path` + 非空 `evidence_refs` |
| 决策记录 | `decisions/D-###.json` | 沉淀结论的依据与影响任务 |
| OpenViking 条目（共享，若启用） | `viking://resources/agent-swarm/<goal_key>/` | 来源任务、共享盘证据路径、日期、适用版本、失效条件；所有客户端可见 |
| 共享痕迹 | `board/events/<日期>.jsonl` | `pheromone.adjusted` / `task.completed` / `research.published` |

信号结构对齐 `../schemas/pheromone.schema.json`；不要手工写 `board/pheromone/`。

## 8. 事件

| 事件 | 触发点 | `summary` 要点 |
|---|---|---|
| `task.completed` | 任务验收通过 | 任务与交付 id（沉淀的证据锚点） |
| `research.published` | 可复用研究发布 | 报告路径、结论、适用版本 |
| `pheromone.adjusted` | `knowledge_reuse`/`failure_path` 信号 | kind、tags、tasks、证据 refs |
| `decision.recorded` | 沉淀/推翻某结论 | decision_id、影响任务 |
| `task.failed` | 失败教训 | 失败原因与日志 |
| `handoff.created` | 经验随任务交接 | 未验证假设、下一步 |

## 9. 失败与阻塞处理

| 情况 | 动作 |
|---|---|
| 无证据想写经验 | 不写；先补证据或降级为 `[ASSUME]` 留在研究报告里。 |
| OpenViking 不可用/未启用 | 不阻塞任务；经验落到共享盘（`research/` + `research.published`），本机下次可用时再补索引。 |
| 发现记忆与当前证据冲突 | 以当前可复现证据为准；更新/标注旧条目，必要时发 `error.reported` 或决策记录。 |
| 共享 OV 说某任务完成/某人空闲 | 不采信；共享盘 `board/` 才是状态与在场事实。 |
| 记忆检索命中但版本不符 | 不复用；在报告里注明旧结论的适用版本，并建立新研究任务。 |
| 疑似写入隐私/凭证 | 停止写入；检查项目 `policy` 与用户授权，只写脱敏结论。 |
| 重复条目膨胀 | 合并到原条目并保留来源；用查重（第 5 节）而非不断新增。 |

## 10. 反模式

1. **把 OpenViking 当任务板**：在记忆里写"任务 T-101 由 A 执行中"，实际 claim 已过期。
2. **把共享 OV 当跨机共享层**：以为别人能看到你的 presence/经验；所有客户端连同一 OV（A16.4）。
3. **以为写事件能唤醒离线客户端**：长时间等待一个不会自己启动的客户端。
4. **记忆当事实**：直接引用旧经验，不做当前版本验证。
5. **无证据沉淀**：把猜测写成"已验证方案"，误导后续 Agent。
6. **重复沉淀**：不做 `knowledge_reuse` 查重，同一经验散落多条。
7. **把临时状态写进长期记忆**：fencing token、租约、当前进度漂移后变成错误信息。
8. **直接改别人 scope 的文件来"沉淀技能改进"**：应建任务/决策，由 owner 实施。
9. **隐私/凭证入记忆**：不可撤回的泄露。
10. **客户端本地记忆当交接**：换客户端后下一位执行者拿到的是残缺上下文。
11. **把本机绝对路径写进经验**：别的机器看不到该路径（A16.1）。

## 11. 检查清单

- [ ] **错峰入场假设**：客户端不同时在线；用同一条 `enter` 进入项目，未询问用户路径/项目名。
- [ ] 共享 OV 只作 experience/research-index（及可选决策摘要），未写 presence/README/租约/claim。
- [ ] 会话启动已按"共享盘 board → 共享知识目录 → 共享 OV → 客户端本地"顺序检索。
- [ ] 跨机知识只从共享盘 `research/`、`decisions/`、`handoffs/`、`delivery/`、`artifacts/` 获取，未声称 OV 共享。
- [ ] 沉淀内容满足"有证据 + 可复用 + 非临时状态"，证据指向共享盘真实路径。
- [ ] 写入前已用 `pheromone list` 与共享盘/共享 OV 查重，必要时更新而非新增。
- [ ] 已 emit `pheromone.adjusted`/`research.published` 等共享痕迹，其他 Agent/机器可见。
- [ ] 未用 OV 代替任务调度/租约/唤醒；任务归属以 `board/claims/` 为准。
- [ ] 记忆与当前证据冲突时已修正旧条目或标注失效条件；未写入隐私/凭证/租约。
