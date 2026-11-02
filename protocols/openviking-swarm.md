# OpenViking 共享记忆协议（openviking-swarm，v1.6 Shared OV Mode）

> 适用对象：所有按 `/agent-swarm <goal + context>` 进入项目的 Agent。
> **部署模式**：一个蜂群使用**一个共享 OpenViking 服务**（同一 URL + 同一租户 API key）。
> 各客户端（DSH / Pi / Zcode / Claude Code / Codex / WorkBuddy / 豆包…）都连到这一个 OV；
> 跨机器时用 OV 主机的内网地址（如 `http://192.168.6.x:1933/mcp`），不要每台再起一个本地 OV。
> 配置与逐客户端验证见 [../reference/openviking-shared-setup.md](../reference/openviking-shared-setup.md)。

## 1. 定位与硬边界

**是**：跨客户端、跨会话的**共享经验/知识/索引层**。存"怎么做、踩过什么坑、有哪些研究"，
以及轻量的 presence/项目索引，方便任何客户端一进场就知道前人做过什么。

**不是**：

| 禁止 | 原因 |
|---|---|
| 任务板 / 任务状态 / 依赖 / 优先级 | 权威在共享盘 `PROJECT.json` + `board/tasks/` |
| claim / 租约 / fencing / "谁在做" | 认领只走 `claim_task.py`；OV 是 last-write-wins |
| 验收/交付的最终事实 | 交付与验证只认 `delivery/` + `validate_delivery.py` |
| 密钥、token、隐私数据 | OV 多客户端可见，且可能被检索/召回 |
| 伪造"已写入" | 写入失败就降级，不假装成功 |

冲突时：**共享盘赢**。发现 OV 记录与共享盘不一致 → 以共享盘为准并修正 OV 条目。

## 2. 共享命名空间（所有客户端同一套）

根：`viking://resources/agent-swarm/<goal_key>/`
（`goal_key` 来自 `enter`，所有客户端对同一目标得到同一个 key）

| 路径 | 内容 | 写时机 | 读时机 |
|---|---|---|---|
| `README.md` | 项目指针：project_id、目标一句话、共享盘 home、参与者客户端、日期 | 首个入场的客户端（或发现缺失时） | 每次入场后 |
| `presence/<agent_id>.json` | 轻量在场：agent_id、client、role、parent、session、last_seen、当前 task（advisory） | 入场 / 每次任务切换（≤1 次/任务） | 想找"谁可能在线/做过什么"时 |
| `experience/<task_id>-<slug>.md` | 已验证经验：做法、适用版本/环境、失效条件、**共享盘证据路径**、复用步骤 | `delivery.verified` 之后 | 开始同类任务前 |
| `research-index.md` | 研究索引：问题、共享盘报告路径、一句话结论、日期、版本 | 研究发布/读过后 | 创建研究任务前 |
| `decisions/<decision_id>.md` | 共享决策摘要（链接到共享盘 `decisions/<id>.json`） | 决策写入后（可选） | 做相关选择前 |

规则：
- 显式写**资源**（`viking://resources/...`）才是跨客户端共享；不要依赖各客户端自动抽取的
  peer 私有记忆做协作。
- `evidence` 必须指向共享盘真实路径（`research/…`、`delivery/DL-###.json`、`tests/…`、`artifacts/…`），
  否则视为无证据。
- 同一内容先查后写：共享盘已有权威记录时不重复写；已有 OV 条目则更新而不是新建。
- 小步写：一次一条结论；长文放共享盘，OV 只存摘要 + 链接。

## 3. 步骤

### 步骤 1 — 入场后（必做，轻量）

1. 用 `goal_key`/目标关键词检索 OV：`README.md`、`research-index.md`、最近的 `experience/`。
2. 读共享盘权威状态（任务板/交付）——OV 只是"前人经验"，不是当前状态。
3. 写/刷新 `presence/<agent_id>.json`（一个任务一次即可，不要刷屏）。
4. `README.md` 缺失或明显过时时更新（project_id、目标、home、参与者）。
5. OV 工具不可用：静默跳过，继续共享盘流程；在任务 `notes` 记 `ov: unavailable`。

### 步骤 2 — 研究/实现前查重

1. 先查**共享盘** `research/` + `pheromone(knowledge_reuse)`（权威）。
2. 再查 OV `experience/`、`research-index.md`（跨客户端经验）。
3. 命中且仍适用：把共享盘报告加入 `inputs`，不新建任务；可记 `knowledge_reuse` 信号。
4. 命中但过时/范围不同：任务 `notes` 写明"OV 旧结论 X（日期/版本），需重验"。
5. 未命中：按去重协议创建任务。

### 步骤 3 — 验证后沉淀

1. 只在 `delivery.status == "verified"` 后写 `experience/<task_id>-<slug>.md`。
2. 必须含：结论、适用版本/环境、失效条件、共享盘证据路径、复用步骤。
3. 失败教训单独写"不可行/注意"并标注未验证；不要让失败经验看起来像已验证方案。
4. 研究类同时更新 `research-index.md`。

### 步骤 4 — 决策镜像（可选）

共享 `publish_event.py decision` 成功后写 `decisions/<decision_id>.md` 摘要；
冲突以共享盘 `decisions/<id>.json` 为准；镜像只用于检索便利。

### 步骤 5 — 清理

OV 是缓存式共享记忆：项目归档后可按团队策略压缩/归档 `experience/` 与 `presence/`；
共享盘上的 `research/`、`decisions/`、`delivery/`、`handoffs/` 是永久事实，清理 OV 不影响它们。

## 4. 检索顺序与权威性

| 顺序 | 来源 | 用途 | 冲突时 |
|---|---|---|---|
| 1 | 共享盘 board（`PROJECT.json`、`board/*`、`research/`、`decisions/`、`handoffs/`、`delivery/`、`artifacts/`、`tests/`） | 跨客户端唯一权威事实 | 以共享盘为准 |
| 2 | **共享 OV** `viking://resources/agent-swarm/<goal_key>/` | 跨客户端经验/知识/索引 | 与共享盘冲突 → 共享盘赢，修正 OV |
| 3 | 客户端本地会话 / 各客户端私有记忆 | 当前会话上下文 | 不进交接、不当证据 |

## 5. 跨机器

- OV 服务默认监听 `0.0.0.0:1933`；其他机器配置 `http://<OV主机IP>:1933/mcp` + **同一 API key**。
- 只在内网/VPN 暴露；`api_key` 模式必须有 key；不要把 OV 直接暴露公网。
- 同一租户 = 同一份数据；**不要每台再起一个本地 OV**，否则又变成多套记忆。
- 机器离线不影响其他客户端使用 OV；OV 不可达时按第 6 节降级。

## 6. 降级

1. OV 不可达/无权限/工具缺失：继续共享盘流程（enter → claim → 执行 → 交付），**协作不依赖 OV**。
2. 记录降级：在本次总结或 `task.notes` 写 `ov: unavailable`（不新增事件类型）。
3. 不重试循环、不猜测写入成功、不伪造"已写入 OV"。

## 7. 验证共享是否生效

1. 客户端 A 用其 OV 工具写 `viking://resources/agent-swarm/_ov-check/<agent>.json`。
2. 客户端 B（或 `python scripts/ov_check.py`）读取/列出同一路径；能看到 → 同一 OV、共享生效。
3. `python scripts/ov_check.py --json` 检查 endpoint、认证、共享根是否存在、条目数。
4. 跨机时在每台机器各跑一次；同一结果才算连通。

## 8. 反模式

| 反模式 | 后果 |
|---|---|
| 在 OV 维护任务清单/状态 | 与共享盘冲突、重复执行 |
| 用 OV 判断"谁认领了" | 没有原子性，必然出错 |
| 依赖各客户端自动记忆做协作 | 自动记忆按 peer 作用域，可能看不到对方 |
| 把长文/产物塞进 OV | 检索噪音、无 hash 校验 |
| 写未验证结论/临时进度 | 污染共享经验，后人误用 |
| OV 里写密钥/隐私 | 多客户端可见，泄露风险 |
