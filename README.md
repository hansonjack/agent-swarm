# agent-swarm

本机开箱即用的自主 Agent 蜂群 skill。让本机上多个客户端（DSH、Claude Code、Codex、Zcode、Qwen、
WorkBuddy、豆包等）各自的 Agent，在**同一条 `/agent-swarm <目标>`** 输入下自动汇合为一个蜂群：
自主分解任务、**随机领取任务**、原子认领、并行执行、互相验收、接管失败任务并沉淀经验。
**每个客户端不是只出 1 个 Agent，而是 1 个协调者 + 多个子 Agent（worker）扇出**，worker 也是
独立蜂群成员（自己的 agent id、认领、租约、交付），所以 3 个客户端可以形成 12 个 Agent 的蜂群。
客户端可以**先后陆续入场**、随时领取新任务，不要求同时在线，也不要求同时输入。

## 安装与自检

本技能配合 **DeepSeek Harness（DSH）+ 控制台插件 `agent-swarm-console` + 本地共享 OpenViking** 使用最佳：
装上 DSH 后，把本仓库内容放进某个客户端的 skills 目录（如 `~/.agents/skills/agent-swarm`）即可使用；
控制台插件提供一次输入分发到所有客户端、面板看任务/审批、自动派发与自愈；本地 OpenViking 提供
跨会话/跨客户端的共享记忆。

装好后先跑一次自检（**缺控制台插件 / OpenViking 会自动安装，并配置各客户端**）：

```bash
python scripts/preflight.py            # 自动检测 + 自动安装（控制台插件、OpenViking）
python scripts/preflight.py --json     # 机器可读
python scripts/preflight.py --no-install  # 只检测不安装/不改配置
```

- 自动把 `console-plugin/` 装进 DSH profile 的 `node_modules/` 并加入 `dsh.profile.bundles`，
  **重启 DSH** 生效；失败时输出手动步骤。
- 缺 **OpenViking**：自动装 `ov` CLI（`npm install -g @openviking/cli`）、尝试启动本地服务、检查 DSH
  记忆插件 `@openviking/dsh-memory-plugin`，并把本地共享 OV 的 MCP（默认 `http://127.0.0.1:1933/mcp`）
  合并写入 pi / workbuddy / zcode / claude_code / codex / qoder / opencode / agy 的配置（备份、幂等）。
- **平台**：本技能目前**只适配 Windows**；macOS / Linux / iOS 尚未适配，脚本多能跑但需自行调整
  路径/对话框/启动命令（iOS 尤其不适合：需要桌面端 Python/Node 与客户端环境）。

v1.1 参考 Microsoft **Agensh**（*A Decentralized, Scalable Multiagent Harness*）的协作机制做了三项
强化（映射与取舍见 [reference/optimization-report.md](reference/optimization-report.md)）：

- **短共享上下文** `scripts/board.py`：`FACT / OBSERVED / FAIL / CLAIM / PATCH_SUMMARY` 五类短 gist
  （100/300 字符上限）、`FAIL` 失效最新 patch、CLAIM 带 TTL、未读游标、布尔 grep、detail/unfold。
  目标是把「同伴已经证伪的路径」压缩成一行，避免重复探索。
- **截止期三档降级** `swarm.py deadline`：`normal → delivery → final/expired`，到点停发新功能、
  只做集成与收尾；`enter` 返回 `deadline` 与 `nudge`，`claim/create` 在 final 阶段硬拒绝。
- **交付证据质量门** `validate_delivery.py`：占位/模糊证据（`TBD`、`未验证`、`should work`）与
  无锚点证据一律 `EVIDENCE_INVALID`；`--by` 必须是已注册 Agent；`result_path` 必须真实存在。

v1.2 修复真实运行暴露的「一个客户端提前结束/宣告完成后，其他客户端还在不断做」问题；v1.3 加入
「先入后出」规则：

- **项目完成门**：`update --status completed` 先检查未完成任务/活认领/待验交付，有阻塞 →
  `PROJECT_NOT_COMPLETE`，只有 `--force --reason` 才能显式提前收尾。
- **完成后只读**：`completed` 项目上 claim/create/update/submit/verify 一律 `PROJECT_COMPLETED`；
  `release`/`handoff`/只读命令仍可用；重开需 `update --status active`。
- **会话结束硬门**：`swarm.py session-guard --assert`，只要项目未完成或有活认领就返回
  `SESSION_NOT_SAFE`（退出 5），列出下一步动作——不允许「自己任务做完就默默结束」。
- **先入后出（v1.3）**：项目 `created_by`（第一个入群者）默认是协调者/收尾者；即使项目已完成，
  只要还有其他活跃 Agent，它的 `session-guard` 仍是 `may_end=false`，必须等 peers 退出或静默；
  紧急收口用 `session-guard --force` 并在报告里说明。
- **停滞可见**：`status`/`enter` 返回 `completion`、`stalled`、`orphaned_claims`，后来者能发现
  「项目没人推进」并接管，而不是永远 heartbeat 空转。

v1.4 修复「两个客户端同时弹出同一个审批问题」：

- **审批门单点化** `scripts/approval.py`：同一项目同一时刻只允许**一个**待用户答复的问题；
  `ask` 原子登记（重复问会被 `APPROVAL_PENDING` 拦住），`--also T-008` 可把同链路多个待批任务
  **合并成一次提问**，`answer` 幂等落盘（批准=批量 ready，拒绝=批量 cancelled），
  用户在别的客户端答复时用 `--relay` 如实记录。
- **入队友情提示**：`enter` 返回 `approvals.active/pending`，`session-guard` 返回
  `pending_approvals` 与「等谁答复、不要重复问」的 next_actions。

v1.5 修复「任务原子性缺失 + 人工审核没有归属」（用户指出的真正根因）：

- **任务原子性判定**：`validate_task.py create/update` 默认拒绝非原子任务（验收>6、产物>4、
  成本>8、链式描述）→ `NON_ATOMIC_TASK`；只有 `--allow-non-atomic --reason` 才可覆盖；
  `claim_task.py start` 对非原子任务返回 `TASK_NOT_ATOMIC`。
- **拆任务**：`validate_task.py split --task T --file children.json`——领到偏大/多步骤任务时，
  先 claim 再拆成子任务发布（父任务 `blocked`、claim 释放），而不是自己全做完。
- **审批任务原子归属**：`needs_approval` 任务（人工审核/发布审批）现在可被 claim，**claim 者独占
  提问权**；`approval.py ask` 要求持有 batch 内每个任务的 live claim（否则 `CLAIM_REQUIRED` /
  `CLAIM_TAKEN`），因此同一时刻只有一个 Agent 能问用户。

v1.6 修正 OpenViking 部署模型（用户要求共享一个 OV）：

- **共享 OV 模式**：一个蜂群一个 OV 服务 + 同一租户 key，所有客户端（DSH/Pi/Zcode/Claude Code/
  Codex/WorkBuddy）都连它；跨机用 OV 主机内网 URL，不再每台各起一个本地 OV。
- **共享命名空间**：`viking://resources/agent-swarm/<goal_key>/` 下的 `README.md`、`presence/`、
  `experience/`、`research-index.md` 跨客户端可见；显式写资源才共享，自动抽取的 peer 私有记忆不算。
- **仍不是任务板**：OV last-write-wins，任务/认领/租约/验收只认共享盘；presence 只是 advisory。
- 新增 `scripts/ov_check.py`（只读诊断）与
  [reference/openviking-shared-setup.md](reference/openviking-shared-setup.md)（逐客户端配置/验证）。

v1.7 新增**只读监控与 skill 评估**：

- `scripts/swarm_monitor.py`：从共享文件增量采集到本机 SQLite（派生索引，不参与任务板），
  提供客户端/蜂群/Agent/任务池/归属/进度/时间线查询；
- `monitor serve`：纯标准库单页大屏（默认 `127.0.0.1:19333`），无 CDN/外部依赖；
- `monitor eval`：功能闸门（原子认领、验证闭环、独立验收、去重、审批单点、事件一致、扇出）
  + 加权健康分 + deadline/ETA，可 `--persist` 落历史评分；
- 用法见 [reference/monitor.md](reference/monitor.md)，方案见 `docs/agent-swarm-monitor-plan.md`。



v1.8 根据两份独立评审报告修复 P1（共 325 个测试）：

- goal 身份：非 ASCII 项目名稳定哈希、复用条件改为精确 name/goal；归一化先统一 `\`→`/` 再剥前缀。
- 原子版本写：`write_json_versioned` 增加 path 级锁，心跳/认领并发不再丢 `current_tasks`。
- 路径边界：project/agent/task/claim/approval id 全部正则校验，拒绝 `../`/`C:/evil`。
- 状态机：create/claim/split/delivery 在锁内重读 PROJECT 复查完成门/只读；verify/reject 锁内复查状态，
  防止 `verified→rejected`、`completed→in_progress` 翻转；split 继承高危风险；update 禁降 risk；
  gate-claim 与 lint 对齐；reject/approve 释放 gate claim；`--relay` 留痕并禁止 Agent 冒充用户。
- 监控：v1 库自动迁移（保留 eval_runs）；双项目同名交付不互相覆盖；HTTP token/limit 校验；
  大屏去掉内联 JSON（修存储型 XSS）。
- 文档：worker 模板补 `--goal-text`、README 计数、OV 共享表述、示例路径/字段、监控方案并入 skill docs。

v1.9 完成两份评审的剩余 P2/P3（共 391 个测试）：

- 锁：owner.json 加 host/pid/nonce，同机活进程不回收、回收/释放前校验 nonce；
- 事件：进程内增量索引（size+mtime+tail hash），热路径不再每事件全量解析；
- board：孤儿 detail 自动恢复、snapshot 与 read 重放一致；
- 入场：goal-file 统一读取/编码错误 exit 2、`.creating` 标记可恢复目录毒化、follow 每轮重读状态、
  claim_errors 去重限 10；verify-share 增加 hardlink critical（无硬链接 exit 2）；
- 交付：verify 先写任务后清 claim 可重试；split 统一 project→task 锁序并回滚子任务；
  dedup 豁免收紧；证据门去裸 `/`、拒 TODO/非零 exit、修子串误伤；低/中危默认禁自验
  （`--allow-self-verify` 留痕）；链式措辞统一；start `--allow-non-atomic` 必须 `--reason`；
- 监控：sync prune 删除实体、HTTP TTL 缓存/verify 快照、空数据评估 na、非 loopback 无 token 拒绝、
  limit 校验、`bench` 10 万事件基线；性能冷路径未达标已如实记录。

v1.10 吸收 [dsh-superagent-prototype](https://github.com/deepseek-ai/dsh-superagent-prototype)（MIT，研究原型）
的四个机制并改造为纯文件/对等实现（映射见 [reference/dsh-superagent-mapping.md](reference/dsh-superagent-mapping.md)，共 501 个测试）：

- **dropped 报告语义**：持单者发现「无需处理」（不可复现/与已完成工作重复/已被替代）时
  `claim_task.py drop --task T --reason`：claim 归档、任务置 `dropped`、原因写进 notes 与
  `task.dropped` 事件；不产出交付、不打扰用户。有异议的同伴用
  `validate_task.py transition --to ready` 重开。
- **审批问题纪律**：`approval.py ask --summary` 必须是**单一可回答问题**且 ≤100 词
  （CJK 逐字计数）：陈述句、多问连发、超长汇报一律 `APPROVAL_SUMMARY_INVALID`（退出 2）。
- **验收轮次预算**：每个任务默认最多 3 轮被拒交付（`defaults.max_verify_rounds`，1–10 可配）；
  最后一轮提交时广播 `budget.warning`，超限后再提交 → `VERIFY_ROUNDS_EXHAUSTED`（退出 5），
  只能升级人工（`transition --to needs_approval` + `approval.py ask`）或关单——终结 submit/verify
  ping-pong。
- **写前意向日志**：`split` 与交付 `submit` 这类跨文件多步写在动手前先把意图落进
  `<project>/.pending/`；进程崩溃后 `swarm.py status` 列出 `stale_intents`，
  `swarm.py recover` 按任务终态判定「补清理」或「回滚孤儿文件」——对等蜂群没有中央
  看门狗，恢复纪律由协议自带。
- 新增 `tests/test_docs.py`：文档里出现的每个脚本/子命令/旗标对照 argparse 实测
  （运行时内省），README 的测试/Schema/模块计数对照现实——文档漂移从此进不了主干。

v1.10.1 修正「同一产品用不同 goal 文本入场 → 拆成多个项目」，并升级监控为项目视图：

- **goal 身份（同一产品汇合）**：两段 goal 共享 6–10 位数字产品号（如 `06110102`）且短文本的
  字符相邻对 ≥50% 出现在长文本中 → `enter` 以 `matched_by=goal_code` 加入已有项目（短句、
  带 `P005` 前缀、完整目录 prompt 都是同一个 `project_id`）；不同产品号或"做个视频"这类泛化
  描述不会误合并；`swarm.py duplicates` 按共享产品号分组并给 canonical。
- **监控项目视图**：大屏新增「项目」tab——项目列表 → 点任意项目下钻「任务列表 + 蜂群列表」；
  时间线/CLI 时间按本地时区显示（如 `+0800`），存储与 `--json` 仍是 UTC。
- 测试：新增 `tests/test_goal_identity.py`（6 项），全量计数见下。

v1.10.2 修正「Agent 明明在工作，大屏却显示 idle」：

- **活动判定不只看 claim**：监控原有逻辑「有活跃 claim=working，否则 idle」，导致协调者/无认领时
  正在发布、验收、提问的 Agent 被误标 idle。现在除了 claim，**最近 180s 内任何非心跳事件**
  （task.progress/delivery.verified/approval 等）也算 working，并返回 `activity_basis`
  （claim/recent_event/stale/lease_expired）；`current_task` 回退到最近事件的任务。
  窗口可用 `~/.agent-swarm/monitor.config.json` 的 `monitor.activity_window_seconds` 调整（30–3600）。
- 大屏 Agents 表显示判定依据（claim/recent_event），CLI `swarm_monitor.py agents` 增加
  `activity_basis` 列；新增 3 个监控测试（最近事件/纯心跳/窗口配置）。

v1.11 修正「做完任务不交接，其他客户端一直等」：

- **submit 即交棒**：交付提交成功 → 任务 `review`、**自动归档 claim（`claim:null`）、释放容量槽**；
  验收者/其他客户端立刻可 `verify`，不再等提交者 30 分钟租约；提交者应立即领下一个任务。
- **拒绝即回池**：交付被拒（verify 失败或 `reject`）→ 任务回 `ready`（无 holder），原 claim 归档；
  作者可重新 claim 返工，其他人也可直接认领——不再出现「作者沉默，别人干等」。
- **重新提交必须重新 claim**：防止无主任务被悄悄改产物；`submit` 返回 `claim_released` 便于 agent
  判断是否已交棒。
- 协议/模板同步：`protocols/verification.md`、`protocols/implementation.md`、`protocols/task-market.md`、
  `reference/cli-reference.md`、worker `WORKER_PROMPT.md`/`WORK_ORDER.md` 全部写明「交棒后立刻领下一单」。
- 测试：新增 `tests/test_handoff.py`（4 项：submit 释放 claim / 验收者无 claim 验证 / 拒绝回 ready
  他人可 claim / 重新提交需 claim）；全量 524 项。

v1.12 预规划竞选制选举（`design-proposal-election-attention-final-20261103.md` 的落地）：

- **先预规划、再选举**：空项目第一个客户端入场时开启 campaign（默认 120s）；每个客户端写一份
  `board/election/<round>/platforms/platform-<client>.json`（目标细化 + ≤9 任务草案 + 理由），
  竞选期任务板保持为空；提交了合法 platform 的客户端每客户端 1 票（coordinator 投，可自投）。
- **封盘与组阁**：campaign/vote 截止后确定性计票（多数票；平票用 platform_metrics；零票/零 platform
  兜底）；写 `PROJECT.planner/planner_client/planner_round/planner_token/closure_owner`。
  只有当选 planner 能拿绑定 round/token 的 `plan.lease` 并建首任务；当选者读全部 platform、整合后
  `swarm.py election finish --sources ...`，项目进入 execution。
- **职责分离**：planning / attention / closure 分开；最终规划发布后 planner 死亡不重写规划，
  attention fallback、closure_owner 转移。重选举仅发生在规划发布前，platform 跨轮继承。
- **人工参与归一化**：`needs_approval` gate 只能由 planner client claim/ask；planner client 全 stale
  时 fallback；非 planner 持有的 gate 可 `claim_task.py transfer-gate` 转移（留 `attention.transferred`）。
- **兼容/开关**：`election.mode=off`、`campaign_window_seconds=0` 或 `AGENT_SWARM_ELECTION=off`
  回到 v1.11 行为；`discover_project.py enter --no-election` 在创建时冻结关闭；旧项目无 planner
  时 fallback created_by。竞选期 create/update goal 返回 `ELECTION_IN_PROGRESS`。
- 测试：新增 `tests/test_election.py`（campaign 闸门 / 投票整合 / 错峰 / 重选举 / 注意力路由 /
  gate 转移 / --no-election）；全量 524 项。

v1.13 跨客户端输入自动化（`input-ui-automation-design-20261103.md` 的落地）：

- **一次输入**：入口客户端运行 `swarm.py launch --goal-file ...` 创建 launch；桌面/CLI 客户端
  自动收到短指令 `/agent-swarm --join L-...`，不再重复手打目标。
- **每客户端一个适配模块**：`scripts/input/adapters/` 下 10 个模块（DSH/ZCode/WorkBuddy/豆包/
  智谱 AutoClaw/千问办公 + Claude Code/Pi/OpenCode/Codex），公共流程在 `desktop_base.py` /
  `cli_base.py`；桌面选择器由 probe/config 驱动，不硬编码坐标。
- **安装后配置**：`init_swarm.py init` 在交互终端检测已安装客户端并提示选择；写入
  `~/.agent-swarm/input/clients.json`；非交互环境用
  `swarm.py input setup --enable dsh,zcode,codex --yes`。之后可手工增删/禁用客户端并
  `swarm.py input validate` 校验。
- **加入与验证**：客户端 Agent 运行 `swarm.py input join --launch L-...` 读取 launch 的
  `goal.txt` 并调用现有 `enter --goal-file`，写 join ack；Broker 只有看到 ack 才标记
  `JOINED`，`SENT` 不等于成功；失败客户端隔离，不阻塞其他客户端。
- **可选依赖**：桌面 UI Automation 需要 `uiautomation`（或等价 UIA 后端）；未安装时桌面
  adapter 返回 `SKIP_UNSUPPORTED`，CLI/手动输入仍可用。核心 swarm 仍只依赖 Python 标准库。
- 测试：新增 `tests/test_input.py`（setup/手动增删、launch 排除 initiator、dry-run、join ack、
  配置校验、adapter probe）；全量 524 项。

v1.13.1 跨客户端自动输入 E2E 修复（2026-11-03 实测）：

- **Windows CLI `.cmd` shim**：`claude.CMD`/`pi.CMD` 路径含空格时，
  `cmd /d /s /c` 被拆成多个 argv → `'C:\Program' is not recognized`。改为单条命令行字符串
  `cmd /d /s /c ""C:\Program Files\nodejs\claude.CMD" -p "..."`；Claude Code 端到端输出
  `AUTOINPUT_OK`。
- **CDP 注入改为可信输入**：原 `innerText` + 合成 Enter 对 Lexical/ProseMirror（豆包等）无效，
  发送按钮保持 disabled。改为 `Input.insertText` + 优先点击发送按钮 + 兜底
  `Input.dispatchKeyEvent` 可信 Enter；Chrome 111+ 需同时加 `--remote-allow-origins=*`。
- **桌面检测回退**：DSH 实际进程 `DeepSeek Harness.exe`、AutoClaw 实际 `AutoClaw2.exe` 已加入
  registry；`DesktopAdapter.capability` 在安装路径未检测到时回退到“运行窗口是否存在”，
  probe 可正常报告窗口/选择器缺失（Electron composer 仍需 CDP）。
- 实测结论：CLI Claude Code PASS；Pi 输入送达但回复未验证；ZCode/WorkBuddy/豆包/DSH/AutoClaw
  的 UIA 找不到 composer，需以调试端口重启客户端后走 CDP；千问/OpenCode/Codex 未安装 SKIP。
  详见 `.research/input-e2e-report-20261103.md`。

v1.13.2 跨客户端输入自动化 E2E（登录态）实测修复：

- **DSH 环境变量泄漏**：DSH 给子进程设 `ELECTRON_RUN_AS_NODE=1`，Electron 客户端会“启动即退出”
  （WorkBuddy 实测 exit 0）。`desktop_base._launch_missing` 启动客户端前已剔除该变量；
  手动启动用 `%USERPROFILE%\agent-swarm-launchers\restart-*-cdp.cmd`（内含 `set ELECTRON_RUN_AS_NODE=`）。
- **join agent id 规范化**：client_id 含下划线（如 `zhipu_autoclaw`）时客户端派生的
  `A-zhipu_autoclaw-jack` 会被 `AGENT_ID_RE` 拒绝；`broker.join_launch` 现在统一把非法字符
  规范成 `-`（AutoClaw 实测因此从 exit 2 变为 JOINED）。
- **技能备份目录不能再放在 skills 下**：ZCode 会把 `agent-swarm.v1.5.0.bak-*` 当成另一个 skill
  加载，导致 `--join` 语义缺失；已把历史备份移到 `%USERPROFILE%\agent-swarm-backups\`，
  各客户端 skills 目录只保留 `agent-swarm`。
- **AutoClaw 技能路径**：其技能在
  `%APPDATA%\AutoClaw-official\accounts\<id>\runtime\zwork-agent\skills\agent-swarm`，
  需单独同步；本次已同步到 1.13.x。
- 登录态：所有 CDP 测试均用**默认 profile**（已登录）重启，WorkBuddy/ZCode/AutoClaw 的 join ack
  实测成功；豆包输入可注入且 AI 有回复，但不会执行 `input join`（聊天客户端，非 agent）。
- 详细报告：`.research/input-e2e-report-20261103.md`。

v1.13.3 跨客户端 E2E 全部打通（登录态 CDP + 客户端专属提示词）：

- **实测 JOINED**：WorkBuddy、ZCode、智谱 AutoClaw、豆包、Pi 全部完成
  `/agent-swarm --join` → 共享盘 join ack（Claude Code 早前也已 PASS）。
- **豆包**：聊天客户端对 `/` 命令不友好，且需先选「工作」模式 + 工作目录；新增
  `input.pre_click_texts`（自动点「工作」）与 `input.prompt_template`（自然语言点名
  「使用 agent-swarm 技能」并给出 `input join` 命令），实测 JOINED。
- **Pi**：默认 settings 的 zai/GLM 在 print 模式 401；按用户实际使用配置
  `launch.arguments = ["--model","deepseek-flash","-p","{entry}","--approve"]`
  后输出 `PI_OK` 并 JOINED（deepseek 503 时重试一次即可）。
- **CDP 提示词模板**：`_dispatch_cdp` 用模板渲染后的提示词注入并在 dispatch details
  返回实际 prompt（此前误报 entry prompt）。
- 报告与启动器：`.research/input-e2e-report-20261103.md`、
  `%USERPROFILE%\agent-swarm-launchers\`。

v1.13.4 修复真实蜂群运行暴露的 schema/lint 缺陷（WorkBuddy 实测报告）：

- **claim schema 漏枚举**：v1.11 起 submit 会把 claim 归档为 `handoff_to_review`，
  但 `schemas/claim.schema.json` 的 `claim_status` 枚举没有该值 → 任何 submit 过的项目
  `lint` 都会 `SCHEMA_INVALID`。已补枚举。
- **rejected 交付误报 hash**：`lint` 对所有 `delivery/DL-*.json` 校验 artifact hash；被拒交付
  在返工后 hash 必然变化，导致每次 reject→rework 都留下 `ARTIFACT_HASH_MISMATCH`。现在
  `status=="rejected"` 的历史交付跳过 hash 校验（保留记录，不再按失败计）。
- **CDP 发送按钮误判**：发送按钮匹配曾把 IDE 的「提交/Git commit」当成 send（ZCode 会把
  join 消息留在输入框并打开 Git 面板）。现在排除 `提交/commit`，只认 `发送/send/submit`。
- `.gitignore` 忽略客户端把本仓库当工作区时生成的 `.workbuddy/` 与 `artifacts/`。
- 真实 WorkBuddy 会话的 `lint` 修复后为 `ok=true, errors=[], warnings=[]`。

v1.13.5 自动输入改为转发用户原始 goal（真实使用反馈）：

- **内容一致性**：`launch` 默认注入的 entry prompt 从 `/agent-swarm --join L-...` 改为
  `/agent-swarm <用户原始 goal 文本>`。之前客户端里看到的合成 join 令牌与用户实际输入不一致，
  预规划/竞选的依据也因此看起来不对。现在目标文本原样转发（空白折叠为单行）。
- **JOINED 判据**：客户端按同一 goal 正常 `enter` 后，broker 读取项目 `agent.joined` 事件
  （client 匹配、时间晚于 launch 创建）即判定 JOINED；显式 `input join` 写 ack 的旧路径仍兼容。
- `--entry-prompt` 仍可自定义（豆包等需要自然语言模板的客户端不受影响）。
- tests/test_input.py 增加「无 ack、仅项目 join 事件也算 JOINED」用例。

v1.13.6 修复 lint 路径显示 bug：delivery 错误路径曾重复追加 .json（如 DL-004.json.json），
误导排障；现在统一用真实文件名。真实项目 P-goal-11456f4e0932 的 lint 已 errors=[]。

v1.13.7 监控视图去重（真实蜂群运行发现）：

- `/api/agents`：同一 agent 合法持有 2 个并发 claim（max_concurrency=2）时，旧 JOIN
  会返回两行 → Agent 在 UI 重复、`agents_working` 虚高。现在每个 agent 只取最新 active claim。
- `/api/tasks`：任务被重新验收会产生第二条 `verified` delivery，旧 JOIN 会让同一 task
  出现两行、任务总数虚高。现在只取最新一条 verified delivery。
- 两个回归测试：多并发 claim 不重复 agent、多 verified delivery 不重复 task。
- 验证：test_monitor 24/24；真实库 P-goal-68dd48d8b53c T-002 由 2 行恢复为 1 行。

v1.13.8 任务池领取四大修复（真实蜂群 P1-13.8 事故：workbuddy 埋头干活租约过期，dsh-lead
2~3 分钟内接管并用其半成品重做 T-002/T-004，重复劳动；接管还把 workbuddy 的并发槽占死）：

- **租约跟随活性**：任何一次成功的 board 触碰（任意 CLI 命令）自动续租剩余 < `claim_renew_seconds`
  （默认 300s）的**活**租约，结果附在信封 `data.auto_renewed`；已过期租约不复活（仍走接管）。
  事故根因：agent 14:11 续租、14:28 再 claim（刷了 last_seen 但没续第一个租约）、14:41 首租约
  过期、14:44 被接管。现在只要还在跑命令租约就不会过期；租约过期 = 真死。
- **takeover 回收旧持有者并发槽**：接管归档旧 claim 时同步从旧持有者 `current_tasks` 移除该
  任务。之前漏清理 → 事故后 workbuddy `current_tasks=[T-002,T-004]` 永久占满 max_concurrency=2，
  `release/renew` 又因 LEASE_LOST 失败无法自清，Agent 被永久卡死到 BUDGET_EXCEEDED。
- **current_tasks 对账自愈**：heartbeat 与并发检查前都会剔除没有活 claim 的 `current_tasks`
  条目（`reconcile_agent_tasks`），陈年记账再也不能阻塞新认领。
- **takeover 活性护栏 `HOLDER_STILL_ALIVE`**：旧持有者在租约过期后仍有心跳（`last_seen >
  lease_until`）时接管默认拒绝（exit 3）——持有者在干活不是死了；确需强抢用 `--force` 并写明
  理由。真死（过期后无心跳）的接管路径不变。
- 回归测试 `tests/test_claim_guards.py` 10 例覆盖四个修复点（含事故原样时序：claim A → claim B
  → A 租约必须被 B 的触碰自动续上）。

v1.13.8 真正的一次输入自动分发（用户实测反馈：DSH 输入后其它客户端没动）：

- `discover_project.py enter`：**首个创建项目的入口客户端自动执行 launch**，把用户 goal
  原文转发给所有其他 enabled 客户端；用 `board/auto-dispatch.json` O_EXCL 标记保证只分发一次，
  后入场的客户端不会再次 fan-out。`input.auto_dispatch=false` 可关闭，
  `input.auto_dispatch_targets=[...]` 可限定目标。
- `input/desktop_base.py`：新增 `launch.restart_existing`——客户端已在运行但没带 CDP 时，
  先 taskkill 再带 `--remote-debugging-port` 重启（否则 probe 永远失败）。
- `input/cdp.py`：刚启动的 Electron 客户端 composer 尚未挂载时，注入现在会轮询等待
  （默认 20s），不再一次 `input-not-found` 直接 FAILED。
- 实测：DSH `enter` 后自动拉起 ZCode(9334)/WorkBuddy(9333) 并注入，Pi/WorkBuddy 均产生
  `agent.joined`；ZCode 模型思考较慢，注入后延迟入场（自动分发不阻塞等待）。

v1.13.9 WorkBuddy 注入恢复（用户实测：ZCode 进入、WorkBuddy 看不到输入）：

- WorkBuddy 的 Slate composer 会进入「DOM 有文本但 React 没启用发送按钮」的脏状态
  （多次失败注入后尤其明显），此时 Enter/点击都不会提交，但 broker 却报 SENT。
- adapters/workbuddy.py：注入前先确认工作区并点「新建任务」；注入后检查 composer 是否
  仍卡着（有文本且发送按钮 disabled），是则 `location.reload()` 重置（工作区选择在 SQLite
  里保留）、重新准备并重试一次。
- cdp.click_texts：下拉项改为优先点击最后一个 actionable 元素（li/menuitemradio），
  避免点到内层 span 导致工作区没真正选中。

v1.14 让位与续接（LLM 限流/欠费时任务不烂在手里）：

- **续租即检查点**：`claim_task.py renew --checkpoint-file` 把「延长租约」和「记录进度+上下文」
  绑在一起；不带检查点的 renew 会被标记（`checkpoint_missing`），连续 3 次直接
  `CHECKPOINT_REQUIRED` 拒绝。默认间隔 600s，比 1800s 的租约短 3 倍——人死了 10 分钟内就有人知道。
- **让位（yield）**：`handover.py yield --reason rate_limited|quota_exhausted|model_error`
  一次完成「写最终检查点 → 生成接手包 → 归档 claim → 任务回 ready」；没有检查点就拒绝让位
  （`HANDOVER_INCOMPLETE`），"抛任务"不等于"丢上下文"。
- **接手（take）**：`handover.py take` 领回任务并返回接手包：`resume_brief`（≤300 字）、
  `next_step`（带文件:行）、`workspace.dirty_files`、`do_not_redo`、`open_questions`——
  接手者按 `next_step` 直接续做，不重跑已完成的测试。
- **看门狗（watchdog）**：`swarm.py watchdog` 扫描检查点过期的活跃 claim，代其让位并标
  `yielded_by=system:watchdog`（余额耗尽时 Agent 连脚本都跑不了，必须有人代抛）。
- **防乒乓**：同任务 yield ≥2 次发 `task.at_risk`、再次让位返回 `YIELD_LIMIT_REACHED`；
  `rate_limited` 可用 `--resume-after` 保留原 Agent 的优先回抢权。
- 新事件：`task.checkpoint` / `task.yielded` / `task.resumed` / `task.at_risk` / `agent.fatigued`；
  新 schema：`checkpoint` / `handover`；新脚本 `scripts/handover.py`，协议见
  [protocols/handover.md](protocols/handover.md)；测试 +11（全量 524 项）。

v1.15.1 控制台插件联调修复（真实分发失败排查）：

- `_auto_dispatch_on_enter` 读错配置：`auto_dispatch` 开关实际在 input clients 配置，
  之前读的是 swarm 核心配置，导致 `auto_dispatch=false` 被忽略（控制台没勾 ZCode 仍被 DSH
  二次分发拉起）。已改为读取 `~/.agent-swarm/input/clients.json`。
- 控制台注入改为**显式 enter 命令**（不再只发 `/agent-swarm` 斜杠文本）：DSH/WorkBuddy/Pi
  都能确定执行；CLI（.CMD）在 Windows 改为单条命令行 spawn，修复 Pi 提示词被 shell 引号吞掉。
- 验证改为按「同一 canonical project」校验；支持 agent 重新入场的 heartbeat；避免 Pi 在旧项目
  的 stale 事件被误判 JOINED。
- `verify_timeout_seconds` 120s；DSH/WorkBuddy/Pi 实测三方 JOINED 同一项目。
- 控制台输入页保持挂载：切换 tab 不再丢失「分发中…」状态。

v1.15.2 恢复控制台注入内容为 `/agent-swarm <插件输入>`：

- v1.15.1 联调时临时把注入改成显式 `swarm.py enter ...` 调试命令；现恢复为用户要求的
  `/agent-swarm <插件里输入的目标>`，不再附加命令、路径、agent id 等调试文本。
- 保留 v1.15.1 的稳定性修复：canonical project 校验、re-entry heartbeat、Windows CLI
  单命令行 spawn、Pi `--model deepseek-flash`、`auto_dispatch` 读 input 配置、切 tab 不丢 busy。
- 实测：dsh + workbuddy + pi 收到完全一致的 `/agent-swarm 审查代码，只审查不修改`，
  三者 JOINED 同一项目 P-goal-0e07fe94bb37，status=COMPLETED（60.8s）。

v1.15.3 确定性输入冒烟（一条命令验证输入层）：

- `python scripts/swarm.py input smoke --json` 在一次性临时 home 内跑完
  init → setup/validate → launch dry-run（排除发起者）→ 模拟 goal 转发入群 →
  dispatch JOINED，并断言 `INPUT_WORKDIR_MISMATCH` / `INPUT_CONFIG_INVALID`
  两个护栏；全程不打开任何真实客户端。
- 安全闸：模拟 enter 前把 `input.auto_dispatch` 固定为 false，目标客户端的
  launch 命令替换为不存在的命令；成功默认删除临时 home，`--keep-home` 保留，
  `--report PATH` 写出完整 JSON 报告。
- 测试：`tests/test_input_smoke.py`（6 个用例）；用法、阶段与边界见
  [docs/input-smoke.md](docs/input-smoke.md)。真实 UIA/CDP 注入仍由
  `swarm.py input probe` / 控制台检查覆盖。

跨机器（共享网络盘）仍是**可选/预留能力**，本机模式不需要任何配置。

## 本机模式（默认，开箱即用）

前提：本机装好 skill（Python 3.9+，仅标准库）。**不需要设置任何环境变量。**

```bash
cd C:\Users\<user>\.agents\skills\agent-swarm
python scripts/swarm.py init             # 幂等；首次运行创建 ~/.agent-swarm
python scripts/swarm.py doctor           # 环境自检（home/schema/模板/可写性），必须 ok=true
python scripts/swarm.py home             # 默认共享目录：C:\Users\<user>\.agent-swarm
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
- 没活时 `--follow` 等（默认 600s），有活就随机领一个并加抖动，避免同时抢同一个任务。
- 领到后：`start` → 干活 → 共享上下文 → 交付 → 另一个 Agent 验收 → 再 `enter --follow` 领下一项。

你不需要：建项目、分配任务、指定执行者、维护依赖、通知其他客户端。

## 短共享上下文（v1.1）

每轮开工前收未读（读完游标自动前进，`--peek` 只读）；有可复用结论就发一条：

```bash
python scripts/board.py snapshot --project <P> --agent <A> --json
python scripts/board.py note --project <P> --agent <A> --type FAIL \
  --content "tests/test_x.py::test_retry fails on Windows: os.replace PermissionError" --json
python scripts/board.py note --project <P> --agent <A> --type PATCH_SUMMARY \
  --content "files=swarmlib.py | idea=retry replace | evidence=unittest 30 passed" \
  --delegation-id T-004 --json
python scripts/board.py grep --project <P> --words "(timeout|lease)&fencing" --types FAIL|FACT --json
python scripts/board.py unfold --project <P> --labels N-000123 --json
```

- `FAIL` 是最高价值条目：它阻止同伴重复浪费时间，并会失效同作者同 delegation 的最新 patch。
- 上限 100 字符（`PATCH_SUMMARY` 300），超长截断；长内容放 `--detail-file`。
- board 的 `CLAIM` 只是「我在做什么」的提示，**执行权仍只属于 `claim_task.py` 的 claim/lease/fencing**。

## 截止期三档（v1.1，可选）

```bash
python scripts/swarm.py deadline --project <P> --set 2026-11-01T08:00:00Z --agent <A> --json   # UTC
python scripts/swarm.py deadline --project <P> --json                                          # 只读
```

| 阶段 | 触发 | 行为 |
|---|---|---|
| `normal` | 剩余 > 2700s | 正常探索/实现 |
| `delivery` | 剩余 ≤ 2700s（长任务） | 停发新功能，只做集成/收尾；新建新功能任务被 `PHASE_RESTRICTED` 拒绝（`--allow-delivery-task` 可放行） |
| `final` | 剩余 ≤ 300s | 只允许 submit/verify/handoff/release；新 claim/create → `BUDGET_EXHAUSTED` |
| `expired` | 剩余 ≤ 0 | 只读 + 报告，禁止写 |

`enter` / `swarm.py status` 返回 `deadline`，`enter` 在 `wait_status=timeout` 时还返回 `nudge`
（`idle` / `delivery` / `final` 三档文案）。总时长 ≤2700s 的短任务 final 与 delivery 同为
300s，实际只经历 normal → final。不设 deadline 的项目行为完全不变。

## 项目完成与会话结束（v1.2）

```bash
# 结束前必须过硬门（未完成项目会 exit 5 SESSION_NOT_SAFE）
python scripts/swarm.py session-guard --project <P> --agent <A> --assert --json

# 完成项目（有未完成任务/活认领/待验交付会 exit 2 PROJECT_NOT_COMPLETE）
python scripts/discover_project.py update --project <P> --status completed \
  --agent <A> --reason "验收条件全部满足" --json

# 用户明确要求提前收尾（记录 forced 事件）：
python scripts/discover_project.py update --project <P> --status completed \
  --agent <A> --reason "用户要求收尾" --force --json
```

- **完成是共享判定**：任何客户端都不能因为「自己领的任务做完了」就置 completed 或结束会话；
  完成门会检查未完成任务、活认领、`submitted` 待验交付。
- **完成后只读**：其他客户端即使还没看到，也不可能再建任务/认领/提交（`PROJECT_COMPLETED`），
  所以「一边宣告完成、一边继续做」不会再发生。需要继续时由用户确认后 `update --status active`。
- **会话结束守卫**：`may_end=true` 只在项目 completed/archived 时出现；否则返回 `next_actions`
  （有活认领先 submit 或 handoff+release；有可领任务就继续 follow；项目停滞就接管/上报）。
- **先入后出**：`enter` 返回 `first_entrant`/`is_first_entrant`；第一个入群者（`created_by`）
  即使项目完成也要等 `active_peers` 退出/静默，`session-guard --assert` 才会放行；其他 Agent
  完成收尾后先退出，owner 最后收口并汇总报告。
- **停滞可见**：`swarm.py status` 的 `stalled_projects`、`orphaned_claims`；`enter` 的 `stalled`
  让后来者知道项目没人推进。

## 证据质量门（v1.1）

`validate_delivery.py check/submit/verify` 现在要求每条 `acceptance[].evidence`：

1. 非空、不是占位词（`TBD`/`pending`/`N/A`/`-`/`未验证`/`待定`…）；
2. 不含模糊措辞（`should work`/`looks right`/`看起来`/`应该可以`…）；
3. 带具体锚点：路径、`#L` 行锚、`::symbol`、`sha256`、`exit_code`、测试命令或带扩展名文件。

否则返回 `EVIDENCE_INVALID`（退出 2）且**不写盘**。验证者 `--by` 必须是已注册 Agent；
`tests[].result_path` 指向的文件必须存在。这条门禁来自 Agensh `board-service/verifier.py`
（它只做文本检查、不执行命令），本 skill 同样只校验形态——真实可复现仍以产物 hash 与
`tests[]` 的 `exit_code` 为准。

## 每个客户端用满子 Agent（扇出，核心能力）

蜂群 = N 个客户端 × 每客户端 M 个 Agent，而不是 N 个 Agent。协调者入场后：

```bash
# 1) 看容量和现有 Agent（默认每客户端 4 个，协调者算 1；stale 900s 不占槽位）
python scripts/swarm.py agents --project <P> --json

# 2) 看可领任务
python scripts/validate_task.py list --project <P> --ready-only --json

# 3) 用本客户端的子 Agent 能力派生 worker（数量 = min(slots_free, 可领任务数)）
#    初始任务 = 填好的 templates/worker/WORKER_PROMPT.md
#    worker: agent id A-<client>-<host>-wN，--role worker --parent-agent A-<client>-<host>
#            独立批次用 --task T-00N 指派；动态任务市场用 pull 模式

# 4) worker 自己的循环：enter --role worker --follow 60 --claim → board.py snapshot
#    → start → 干活 → renew → submit → 报告；连续 3 轮没活退出；LEASE_LOST 立即停写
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

**交付被 `EVIDENCE_INVALID` 拒了怎么办？**

把 `acceptance[].evidence` 改成能复核的锚点，例如 `artifacts/report.md#L10`、
`tests/unit.out: 12 tests passed`、`sha256:0123…`、`python -m unittest … (exit 0)`；
不要写「已通过/未验证/应该可以」。这是有意的硬门禁：验证者不替你跑命令，所以要给出可查位置。

## 验证本机可用

```bash
python scripts/swarm.py init                         # 幂等；首次运行创建 home
python scripts/swarm.py doctor                       # 全绿（15 schemas / 11 modules）
python scripts/swarm.py verify-share --concurrency 4 # 本机目录自检
python scripts/swarm.py input smoke --json           # 输入层冒烟（临时 home，不打开客户端）
python -m unittest discover -s tests -v              # 524 个契约测试（含监控/归属/评估/评审回归/dsh 吸收/goal identity）
```

测试覆盖：同目标汇合、先后入场、等活与 nudge、随机领活、并发认领（双进程）、接管、验收证据门、
截止期三档、短共享上下文（上限/替换/FAIL/游标/grep/unfold）、原子独占写、事件限速、
项目完成门/完成后只读/会话结束守卫/stalled 检测。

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
  同一 Agent 的并发容量检查与 `current_tasks` 追加在同一临界区内，双进程也不会超限。
- 完成只能由 `validate_delivery verify` 产生：验收条件、产物哈希、测试证据、证据质量逐项核对。
- 客户端退出后任务不被永久占用：租约过期，其他 Agent 报告 `takeover_ready`，检查交接记录后接管。
- claim/agent/lease 文件原子发布（temp + fsync + hard link），崩溃不会留下半截 JSON。

## 目录

| 组成 | 作用 |
|---|---|
| `SKILL.md` | 入口：`/agent-swarm` 响应流程、一键入场、循环与 nudge、九阶段路由、硬约束、截止期、上下文纪律 |
| `protocols/` | 可执行协议：目标分解、调研、任务市场、去重、实现、验收、恢复、信息素/探索、记忆、**共享 OV 记忆**、**短共享上下文**、worker 扇出、（预留）跨机器 |
| `scripts/` | 引擎：`enter --follow/--pick`、`board.py`（共享上下文）、`verify-share`、任务校验、原子认领、事件、交付验收（证据门）、评分、`swarm.py deadline`、`swarm_monitor.py`（只读监控/大屏/评估）（纯标准库） |
| `schemas/` | 13 份严格 JSON Schema（机器校验的唯一格式来源） |
| `templates/` | 新项目/任务/交付模板 + `worker/` 子 Agent 工作单与 prompt |
| `reference/` | CLI 全量参考、部署清单、子 Agent 适配表、**Agensh 优化映射报告**、监控用法、共享 OV 配置 |
| `tests/` | 524 个契约测试（含双进程并发、证据门、三档截止期、board 全功能、完成门/会话守卫、审批门单点化、monitor 归属/评估、两轮评审 P1/P2/P3 回归、dsh 机制吸收、文档漂移守卫、goal identity） |
| `examples/` | 真实脚本跑出来的入场实录、错峰入场实录、扇出实录、两 Agent 协作记录、事故复盘 |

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

## 监控与评估（只读）

```bash
python scripts/swarm_monitor.py sync                  # 采集到 <home>/monitor/swarm.db
python scripts/swarm_monitor.py serve --port 19333 --watch
# 打开 http://127.0.0.1:19333/ ：客户端/蜂群/Agent/任务池/归属/进度/时间线/评分卡
python scripts/swarm_monitor.py eval --window 24h --json
```

SQLite 只是派生索引，任务板仍是文件权威；监控不参与 claim/verify，挂了也不影响蜂群。
详见 [reference/monitor.md](reference/monitor.md)。

## 依赖

- Python 3.9+（**仅标准库**，无需 pip install；Windows/macOS/Linux）
- 无网络依赖、无 git 依赖（git 仅推荐用于产物版本管理）
- OpenViking 可选：**共享经验层**（一个蜂群一个 OV 服务/租户，所有客户端可见），
  只存经验/研究索引/轻量 presence，不参与任务调度；配置见
  [reference/openviking-shared-setup.md](reference/openviking-shared-setup.md)

## 设计来源

协议主体来自 agent-swarm 设计：环境痕迹协作 + 能力驱动动态分工 + 竞争式任务认领 + 有规则的
共识裁决 + 数字信息素与持续反馈。把「靠模型自觉」的部分（入场汇合、原子认领、状态机、版本、
验收、接管）改为脚本强制。

v1.1 参考 [microsoft/Agensh](https://github.com/microsoft/Agensh)（MIT）的以下机制并改造为纯文件实现：
短共享上下文板（`board-service/shared_lessons.py`、`verifier.py`、`gquery.py`、`unfold.py`）、
截止期三档提示（`prompts/idle*.txt`、`deadline_*.txt`、`pbench_run.sh`）、空闲 watchdog 语义、
原子归档校验（`agent/archive.py`）。Agensh 的服务端载体（MySQL 事件队列、mini-router/ACP 注入、
mid-turn 通知）**未采纳**，理由与替代方案见 [reference/optimization-report.md](reference/optimization-report.md)。

## 许可证

MIT License，见仓库根 [LICENSE](LICENSE)。© 2026 hansonjack。
