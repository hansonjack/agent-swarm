# 共享上下文板协议（shared context board）

> 适用对象：所有 Agent。共享上下文板是**短 gist 层**：让同伴几行内看到「已验证事实 / 失败死路 /
> 正在做什么 / 候选修复」，而不是任务板、状态权威或记忆库。
> 机制来源：Agensh board-service gist 层移植（`shared_lessons.py` / `verifier.py` / `gquery.py` /
> `unfold.py`；映射与证据见研究笔记 §2/§4/§10.3）。
> 命令一律从 skill 根目录执行：`python scripts/board.py ...`。

## 1. 定位与边界

- **是**：跨 Agent、跨机器（共享盘）的短文本广播；读时从文件重放，无服务端、无缓存。
- **不是**：任务状态（以 `board/tasks/` 为准）、执行权（以 `board/claims/` + `claim_task.py` 为准）、
  事件日志（`board/events/`）、经验库（`pheromone` / OpenViking）。
- 写入后不可修改；`read`/`snapshot` 只重放**最近 2000 条**，更早历史只由 `grep` 检索。

## 2. 存储与不可变性

```text
<home>/projects/<P>/board/
├── notes/N-000001.json        # 一条一文件、不可变（O_EXCL 分配，永不覆盖）
├── notes/detail/N-000001.txt  # 可选旁路全文（不进 gist 渲染）
└── cursors/<agent_id>.json    # 每 Agent 未读游标（单调）
```

不要手工编辑/删除 note 文件：历史审计、`grep` 与被替换旧 PATCH 都依赖全量保留。

## 3. 五种类型与上限

| 类型 | 语义 | content 上限 | 过期 |
|---|---|---|---|
| `FACT` | 已验证的客观事实 | 100 | 无 |
| `OBSERVED` | 观察到/执行过的输出 | 100 | 无 |
| `FAIL` | 被证伪的假设、死路（最高价值） | 100 | 无 |
| `CLAIM` | 当前在做什么（**advisory，非执行权**） | 100 | 默认 3600s |
| `PATCH_SUMMARY` | 候选修复（结构化） | 300 | 无（可被 FAIL 失效） |

其它上限：`delegation_id` ≤128 字符；`grep` 词项 ≤50、`limit` 1..500；`unfold` 标签 ≤100。
超长内容**截断而不是报错**，输出带 `truncated:true` + `original_length`。

## 4. 何时用哪种类型

- 先写 `FAIL`：踩过的死路、被证伪的假设，能直接省掉同伴的重复劳动。
- `FACT` = 已验证且可复用的结论；`OBSERVED` = 本步真实输出（尚未验证成结论）。
- `CLAIM` =「我在做什么」，让同伴避让；**它不授予任何执行权**，真正认领必须 `claim_task.py claim`
  （`lease_until`/`fencing_token` 才权威）。建议 `--delegation-id T-###` 或在 content 前缀 `T-###`。
- `PATCH_SUMMARY` = 结构化候选修复，见 §5；不要在 FACT/FAIL 里塞长报告（用 `--detail-file`）。
- 内容 strip 后为空 → `SCHEMA_INVALID`(2)；`(none)/none/-/—` → `status:"ignored"`、exit 0、不落盘。

## 5. PATCH_SUMMARY 证据门禁（硬规则）

content 必须是 `files=… | idea=… | evidence=…` 三段（缺任一或值为空 → exit 2
`EVIDENCE_PLACEHOLDER`，**不落盘**）。`evidence` 不得是占位短语（大小写不敏感；精确命中或
「前缀 + 非字母边界」命中）：

```text
tbd, pending, not verified, unverified, should work, should pass,
looks right, looks correct, seems to work, to be verified, will verify, n/a
```

- **先截断后校验**：先按 300 截断，再找 `evidence=`；证据落在 300 字符之后会被截掉 → 拒绝。
- 渲染的 `[status=verified]` 是**软标记**：`evidence` 命中强证据词（`passed/passes/verified/
  confirmed/no longer/now returns/now produces`）且不含弱词（`pending/should/looks/seems/...`）才标。
  例如 `evidence=pendingness` 能过写入门禁（tail 以字母开头），但**不会**标 verified。
- 文本检查不执行命令：真实验证仍由交付层（`validate_delivery.py`、独立复核）负责。

## 6. delegation_id、PATCH 替换与 FAIL 失效

- 同 `--agent` + 同 `--delegation-id` 的新 `PATCH_SUMMARY` **替换旧条目的渲染位置**（旧文件仍在，
  `grep` 可见；`--json` 的 `replaced_ids` 记录被替换的 note id）。替换保留**首见时间**（渲染的
  `+rel` 与排序都用首见时间）。
- `FAIL` 只失效同 agent + 同 delegation 的**最新一条** PATCH：撤销 verified、标
  `[status=invalidated]`，并累计 `local_failures=N`；后续同 delegation 的新 PATCH 继承该计数。
- **delegation_id 用错（每条都换新 id）会同时禁用「替换」和「FAIL 失效」**——请按工作单元复用。

## 7. 命令速查

```bash
python scripts/board.py note --type FACT --content "…" [--delegation-id L] [--ttl 3600]
python scripts/board.py note --type PATCH_SUMMARY --delegation-id T-101 \
  --content "files=scripts/x.py | idea=… | evidence=python -m unittest, 37 passed" \
  --detail-file tests/x.out
python scripts/board.py read [--all]
python scripts/board.py snapshot [--peek]
python scripts/board.py ack --cursor 42
python scripts/board.py grep --words '(parser|lexer)&crash' [--types FAIL|FACT] \
  [--limit 500] [--since 2026-10-30]
python scripts/board.py unfold --labels N-000123,N-000124
```

所有命令支持 `--json`（单对象信封 `{ok, command, project_id, data}` / 失败 `{ok:false,error}`）。
`note`/`snapshot`/`ack` 的 `--agent` 必须已注册（`agents/<id>.json` 存在），否则 exit 4
`AGENT_NOT_FOUND`；`read`/`grep`/`unfold` 可匿名。

## 8. 游标语义

- `snapshot` = **取时推进**：同一 per-agent 锁内完成「读游标 → 选未读 → 写游标」；`--peek` 只读不写。
- 游标推进到**本轮扫描到的最大 raw note id**（不是选中条目的最大 id），因此全是过期 CLAIM 时也会推进，
  不会反复重投；游标只增不减。
- `read` 不推进游标；`ack --cursor N` 手动单调推进（倒退返回 `advanced:false`，exit 0）。
- 游标损坏/notes 目录不可读/单条坏文件 → `board_degraded:true` + 明确文案；
  **这表示视图 UNKNOWN，不代表「无未读」**，不得据此宣称没有新消息。

## 9. grep 与 unfold

- `grep` 全历史（不受 2000 窗口限制）：`&` 优先级高于 `|`，`()` 分组；词项内空格是字面量
  （`null pointer` 匹配连写空格）；匹配为 `term.lower() in content.lower()` 字面量子串。
- `--types` 是扁平集合（`|`/`,` 分隔，不允许括号）。`words` 与 `types` 都空 → `QUERY_INVALID`(2)。
- 输出 `total`（真实命中数）/`returned`/`truncated`；`--limit` 越界夹取并给 `limit_clamped:true`。
- `unfold` 只展开 detail 文件：≤100 个标签（超出进 `dropped_over_cap`，不报错），缺 detail 的进
  `unknown`；展开**只对本次 step 可见、不回流共享板**——重要内容请自己再发一条 note。

## 10. 失败语义与退出码

| 场景 | 退出码 / 错误码 |
|---|---|
| 类型非法、内容为空、参数非法、PATCH 证据占位 | 2 `SCHEMA_INVALID` / `USAGE` / `EVIDENCE_PLACEHOLDER` |
| grep 语法错、词项>50、类型非法、words+types 都空 | 2 `QUERY_INVALID` |
| 锁超时 | 3 `LOCK_TIMEOUT` |
| 项目不存在、Agent 未注册、detail 文件不存在 | 4 `PROJECT_NOT_FOUND` / `AGENT_NOT_FOUND` / `NOT_FOUND` |
| 内部错误（IO 等） | 6 `INTERNAL` |
| 坏 note 文件 / 坏游标 | exit 0 + `skipped_files` / `board_degraded:true`（降级，不报错） |

## 11. 与其它机制的区别

| 机制 | 回答的问题 | 权威性 |
|---|---|---|
| 共享上下文板 `board/notes` | 「同伴现在知道什么、踩过什么坑」 | 短文本广播，读时重放 |
| 事件 `board/events` | 「发生过什么」 | append-only 审计，有限速 |
| `pheromone` | 「哪条路径值得复用/避开」 | 打分信号，带衰减 |
| 任务/认领 `board/tasks`、`board/claims` | 「谁在做什么、能否执行」 | **状态与执行权权威** |
| 共享 OpenViking | 「跨客户端经验」 | 同一 OV 服务/租户；advisory |
| `board/notes` 的 CLAIM | 「我打算做什么」 | **advisory，仅展示** |

## 12. 身份与安全边界

`--agent` 是**自报身份**，不是认证/审计：文件系统权限是唯一边界。不要在 note/detail 里写凭证、
token、隐私或绝对路径；跨机结论必须能在共享盘找到证据。

## 13. 反模式

1. 把 board CLAIM 当认领：不调 `claim_task.py` 就以为任务归你（别人会接管）。
2. 把长报告/日志塞进 content：用 `--detail-file`，gist 只留一行结论。
3. 每条 PATCH 换新 `delegation-id`：替换与 FAIL 失效全失效，板上堆满旧候选。
4. 占位证据（`pending`/`should pass`）：被门禁拒绝，别浪费时间。
5. 用 grep 找不到就断言「没有」：先确认 `board_degraded`/`skipped_files`。
6. 把 `snapshot` 的 `board_degraded` 当「无未读」：它是 UNKNOWN。
7. 手工改/删 note 文件：破坏审计与 grep 历史；用 `ack`/`unfold`，不删数据。
8. 用 note 代替交付证据：真实验证仍要进 `delivery/` + `tests/`（见 [verification.md](verification.md)）。

## 14. 检查清单

- [ ] 发布前选对类型；失败经验优先写 `FAIL`（含内容与结论）。
- [ ] `PATCH_SUMMARY` 三段齐全、evidence 是**真实命令输出**（不是占位词）。
- [ ] 同一工作单元复用同一个 `--delegation-id`（通常是 `T-###`）。
- [ ] 长文本走 `--detail-file`，并在 content 里留一句可检索的结论。
- [ ] 开工前 `snapshot` 收未读、`read` 看当前态；读后如需跳读用 `ack --cursor`。
- [ ] 看到 `board_degraded`/`skipped_files` 时按 UNKNOWN 处理并报告，不谎称无未读。
- [ ] 不把 CLAIM 当执行权、不把 note 当交付证据、不写凭证/绝对路径。
