# 评审修复记录（v1.9.0）

> 依据：两份独立评审
> - `D:\agentswarm\reviews\workbuddy-review-20261102T1159+0800.md`（7.8/10）
> - `D:\agentswarm\review-report-20261102T120717+0800-zcode.md`（10 P1）
>
> 基线：`d8e7b73`（v1.7.1）→ 修复后 **v1.9.0**（tag `v1.9.0`）。全量 **391 个测试 OK**。

## 1. P1（全部修复）

| 来源 | ID | 问题 | 修复 |
|---|---|---|---|
| Z | SW-1 | `write_json_versioned` 非原子 CAS/无锁 | path 级 version 锁内 read→CAS→write；并发测试 |
| Z | SW-2 | project/agent/task/claim/approval id 未校验，路径穿越 | `require_id()` 全边界校验；旧 id 兼容 |
| Z | F-01 | 非 ASCII slugify 塌缩/OR 复用误合并 | 非 ASCII 稳定哈希；复用改精确 name/goal |
| Z | F-02 | goal 归一化顺序缺陷 | 先 `\`→`/` 再剥前缀；包装变体同 goal_key |
| Z | F-03 | 完成门/只读锁外预检 | create/claim/split/delivery 锁内重读 PROJECT 复查 |
| Z | F1-D | verify/reject 不复查状态可翻转 | 锁内复查 delivery/task；`DELIVERY_STATE_CONFLICT` |
| Z | F2-D | gate-claim 触发自家 lint | lint 认可 gate claim；answer 归档释放 claim |
| Z | M1 | 大屏存储型 XSS | 去内联 JSON，行索引+缓存；esc 单引号 |
| Z | D1 | README schemas/modules 计数错 | 12/10 |
| Z | D2 | worker 模板缺 goal 参数 | 补 `--goal-text "{{GOAL_TEXT}}"` |
| W | P1-1 | 监控 v1 库只改版本不迁移 | 版本比对 + 保留 eval_runs 的重建迁移 |
| W | P1-2 | monitor 仅 4 用例 | 19 用例（serve/token/limit/迁移/prune/空数据等） |

## 2. P2/P3（全部处理）

| 来源 | ID | 修复 |
|---|---|---|
| Z | SW-3 | 锁 owner.json 加 host/pid/nonce；同机活进程不回收；回收/释放前 nonce 校验 |
| Z | SW-4 | `next_claim_seq` 不再吞异常；非整数 seq 显式 `SCHEMA_INVALID` |
| Z | SW-5 | 文件共享冲突重试参数化（默认 10s），耗尽抛 `FILE_BUSY`(3) 而非裸 INTERNAL |
| Z | SW-6 | 事件追加进程内增量索引（size+mtime+tail hash），热路径不全量解析 |
| Z | BD-1 | 孤儿 detail 文件自动清理/复用 id，跳号而非 INTERNAL |
| Z | BD-2 | snapshot 全窗口 replay 后切未读，与 read 一致 |
| Z | F-04 | goal-file 统一读取器（JSON 取 statement / 纯文本逐字）；非 UTF-8 exit 2 |
| Z | F-05 | `projects/.creating` O_EXCL 标记 + PROJECT 原子发布；空/陈旧/损坏标记可恢复 |
| Z | F-06 | verify-share 增加硬链接 critical；无硬链接 exit 2 并注明降级 |
| Z | F-07 | follow 每轮重读 PROJECT/任务/claim；completed/archived 停止 |
| Z | F-08 | claim_errors 按 (task,code) 去重、上限 10 |
| Z | F3 | verify 先写 completed 任务再归档/删 claim；失败可重试；清理失败仅 warning |
| Z | F4 | split 统一 project→task 锁序；锁内重验 claim；父 CAS 失败回滚子任务 |
| Z | F7 | dedup 豁免限 type=verification 且锚定候选；dedup/budget 锁内 |
| Z | F8 | 裸 `/` 不算锚；拒 TODO/待办/probably/感觉没问题/非零 exit；修子串误伤；估且→姑且 |
| Z | F11 | tests 必须可复现 command+exit 0；高风险独立验证；低/中危默认禁自验（`--allow-self-verify` 留痕） |
| Z | F12 | 链式措辞统一（编号/then/之后/`;`），去“同时”误杀 |
| Z | F13 | start `--allow-non-atomic` 必须 `--reason`，写 notes+事件 details |
| Z | M2 | 非 loopback 无 token 拒绝启动（`--allow-insecure` 才警告）；token 常数时间；query token 警告 |
| Z | M3 | sync 对账 prune 删除实体/项目；删除事件文件 verify 记 stale 不永久失败 |
| Z | M4 | HTTP TTL 缓存、单连接组装、verify quick/full、去 N+1；新增 `/api/verify` |
| Z | M5 | 闸门三态 pass/fail/na；空数据 `score=null`；无提交不再合成 50 分 |
| W | P2-1 | rebuild 保留 `eval_runs` |
| W | P2-5 | 监控方案并入 `agent-swarm/docs/`；SKILL description 补 v1.7–v1.9 |
| W | P2-6 | `bench --events N` 基线；未达标项如实写入文档 |
| W | P2-7 | `tests/run_fast.py` 快测子集（全量仍 discover） |
| W | P3-1..7 | 只读 PRAGMA/query_only、bind 警告、limit 400、git_commit、动态版本测试、`_build` 清理、esc |
| Z | D3–D9 | OV 共享表述、示例 candidates/handoff、max-concurrency 默认、版本一致性、cli-reference 补 enter/duplicates |
| Z | R2 | `_build/CONTRACT.md` 追加 A19（v1.1–v1.9 能力/错误码/冻结声明） |
| Z | R3 | dist 由 HEAD 重建；R5 `__pycache__` 清理 |

## 3. 明确保留的风险（不是遗漏，是边界）

1. **SW-6 是进程内索引**：短命 CLI 每次仍付一次冷扫；持久化 cursor 属后续。
2. **跨机锁 stale**：UNC 共享盘无法 pid 判活，只能 mtime（与修复前同级）。
3. **F11 无用户签名锚点**：`--allow-self-verify` 仍是显式标志位；强身份需协议层签名。
4. **F8 仍是启发式**：叙事型证据边界可能误伤/漏判。
5. **F3 claim 清理 I/O 失败**：任务已 completed，claim 文件残留会由 lint `ORPHAN_CLAIM` 标出，需人工/后续清。
6. **F4 子任务回滚删除失败**：可能留孤儿文件，错误上抛、lint 可发现。
7. **verify-share hardlink 变为 critical**：无硬链接 FS（部分 FAT/SMB）会 exit 2；这是有意的安全收紧。
8. **监控性能**：bench 10 万事件 sync 5.0–5.5s、overview 冷 379ms，未达方案原目标 `<1s/<100ms`；缓存命中 ~0ms，已如实记录。
9. **P2-4 仅完成 helper 抽取**：`cmd_enter` 489→325 行，CLI 装饰器级重构未做（跨 5 个 CLI，风险高）。

## 4. 验证

```bash
python -m unittest discover -s tests           # 391 tests OK
python -m unittest discover -s tests -p test_review_hardening.py   # 27
python -m unittest discover -s tests -p test_review_flow.py        # 17
python -m unittest discover -s tests -p test_review_delivery.py    # 7
python -m unittest discover -s tests -p test_monitor.py            # 19
python scripts/swarm.py doctor --json
python scripts/swarm_monitor.py bench --events 100000 --json
```
