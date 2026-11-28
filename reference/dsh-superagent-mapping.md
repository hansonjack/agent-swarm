# dsh-superagent-prototype 机制吸收映射（v1.10）

> 来源：[deepseek-ai/dsh-superagent-prototype](https://github.com/deepseek-ai/dsh-superagent-prototype)
> （MIT，commit `6337fc8`，2026-10-31；研究原型，非正式产品）。
> 本文记录 v1.10 从其吸收的机制、在本项目的落地形态与刻意不采纳的部分，
> 与 [optimization-report.md](optimization-report.md)（Agensh 映射）同一款式。
>
> **为什么借它**：dsh-superagent 是单宿主（中央 Engine + SQLite 单写者）的值守型 agent，
> agent-swarm 是对等蜂群（N 客户端 × M worker，文件权威）。拓扑不同，但它在
> 注意力纪律、状态建模、持久化副作用、提示词工程四方面明显更成熟；这些是
> **机制级**能力，不依赖拓扑。与 v1.1 借 Agensh（同样是中央 harness）同理：借机制，不借架构。

## 1. 吸收清单

| # | dsh-superagent 机制（源文档） | agent-swarm 落地（v1.10） | 改造点 |
|---|---|---|---|
| 1 | **dropped 报告**：worker 报 `dropped` → 工单静默终结（无可奉告），人后来的消息可复活（docs/003 Execution "How a Ticket ends"） | `claim_task.py drop --task --reason`：持单者（fencing 校验）关单为终态 `dropped`，原因进 `notes` + `task.dropped` 事件；同伴 `validate_task.py transition --to ready` 重开 | 权属对等化：dsh 由 host 裁决复活，蜂群里"有异议的同伴"即可重开；不依赖 Eval/Mandate |
| 2 | **一次一个具体问题 + 回复词数硬上限**（docs/000 Philosophy；prompts/replies.md 100 词、按词元计中文、反规避条款） | `approval.py ask --summary` 校验：必须单一可回答问题（`？/?` 或 是否/能否/approve? 句式）且 ≤100 词（`swarmlib.word_count`，CJK 逐字计）→ 违者 `APPROVAL_SUMMARY_INVALID`(2)；默认 summary 自身也服从该纪律（超长先降级为 id 列表） | 只约束"问用户"这一条通道（board note 已有 100 字符上限）；纯校验、不改变审批单点语义 |
| 3 | **自动审查轮次预算**：每个 PR 每个自动审查者至多 3 轮，轮次台账跨 worker/重启续数，超限如实交付（prompts/team/communication.md） | `defaults.max_verify_rounds`（1–10，默认 3）：被拒交付达上限后再 `submit` → `VERIFY_ROUNDS_EXHAUSTED`(5)；最后一轮 submit 发 `budget.warning`（kind=verify_rounds）预告全群；出口=升级人工（`transition --to needs_approval` + `approval.py ask`）或 drop/cancel | 轮次由**派生事实**（数 `delivery/*.json` 里该任务 rejected 记录）而非台账字段——文件即权威，可复算；无 `--force` 旁路 |
| 4 | **stored work / Effects**：决定先落盘、提交后执行、幂等键、失败退避、恢复路径（docs/007 Architecture "Effects"/"Stored work"） | **写前意向日志**：`split` 与交付 `submit` 动手前写 `<project>/.pending/<key>.json`（O_EXCL，记 `files`/`expect_status`），完成才删；`swarm.py status` 报 `stale_intents`；`swarm.py recover` 按任务终态判定补清理/回滚孤儿文件 | 蜂群无中央常驻进程 → 不做执行队列，只做**崩溃遗留物的确定性裁决**（到达预期态=成功，否则回滚）；`.pending` 是内部控制状态，不进 lint、不发事件 |
| 5 | **docs / model-surface 测试**：文档只链接已引入概念、模型读到的一切对照 schema 且限尺寸（tests/docs.spec.ts、model-surface.spec.ts） | `tests/test_docs.py`：文档中每个 `scripts/x.py 子命令 --flag` 对照**运行时 argparse 树**（import 各 CLI 构建真实 parser）；README 的测试/Schema/模块计数对照现实；版本号 ↔ changelog 对账 | 源项目校验文档互链，本项目校验**命令面**——历史上「11 schemas/9 modules」「worker 模板缺 --goal-file」这类事故正是它拦的 |

## 2. 讨论过但本版未采纳（留档）

| dsh 机制 | 不采纳/暂缓原因 |
|---|---|
| Ticket stage 表（first-match-wins 单一推导） | v1.9 已在 status/session-guard 各自实现且行为一致；统一成单一纯函数留待监控大屏改版时一并做（避免本轮触碰 2038+ 行的 swarm_monitor） |
| observe 影子模式（accept mode off/observe/auto） | 蜂群的 enter/评分已有 `--pick`/`would` 输出可覆盖大半场景；引入全局 accept mode 需要新配置语义，收益不清 |
| Mandate/policy_version 授权凭据 | v1.8/v1.9 已修复审批伪造路径（`--relay` 留痕、禁冒充、risk 禁降级）；结构化凭据在需要多租户策略时再上 |
| 每任务 git worktree 隔离 | 跨客户端无统一 git 前提；`artifacts/<task>/` 命名空间 + 交接 patch 是更轻的第一步（未做，见下） |
| 中央 Engine / SQLite 权威 / Source 插件 / DSH Session | 与对等蜂群模型根本冲突，**永不采纳**（README「为什么能汇合」所依赖的正是文件权威） |

## 3. 致谢与许可

- 上游为 MIT 许可；本项目（MIT，见仓库根 LICENSE）未逐字复制其任何文本，吸收的是机制思想并以本项目
  语境重写。测试文件 docstring 与各协议条目已注明来源指针。
- 调研底稿：本仓库工作区 `research-report-dsh-superagent-20261102T135219+0800-zcode.md`
  （带时间戳的完整对照分析，仓库外文件）。
