# 输入自动化冒烟（input smoke）

> 一条命令证明输入自动化层的 init / setup / validate / launch / 模拟入群 / dispatch
> 链路可用，且不打开任何真实客户端。
> 命令：`python scripts/swarm.py input smoke --json`。

`input smoke` 在系统临时目录里自建一个一次性 swarm home，不读写
`~/.agent-swarm`，因此裸机（还没执行过 `init`）也能直接运行，不需要传 `--home`。

## 快速开始

```bash
# 最常用：成功时 exit 0，失败时 exit 2
python scripts/swarm.py input smoke --json

# 同时写出完整 JSON 报告（当前实现会一并保留临时 home，便于对照排查）
python scripts/swarm.py input smoke --json --report /tmp/input-smoke.json

# 保留临时 home，供人工检查
python scripts/swarm.py input smoke --json --keep-home

# 每条子命令的超时，默认 60 秒
python scripts/swarm.py input smoke --json --timeout 120
```

| 参数 | 作用 |
|---|---|
| `--json` | 输出单个 JSON 信封，`command=swarm.input.smoke`，报告在 `data` |
| `--report PATH` | 把完整报告写到 PATH；当前实现同时保留临时 home |
| `--keep-home` | 保留临时 home（默认成功时删除；失败时总是保留） |
| `--timeout SECONDS` | 每条子命令的超时秒数，默认 60 |

## 覆盖的 10 个阶段

| 序号 | 阶段 | 断言 |
|---|---|---|
| 1 | `init` | 临时 home 内执行 `init_swarm.py init --no-input-setup`，exit 0 |
| 2 | `input_setup` | `input setup --enable dsh,claude_code` 成功，两个客户端 enabled |
| 3 | `input_auto_dispatch_off` | 把临时配置的 `input.auto_dispatch` 写为 false 并读回确认；阻止模拟 enter 向真实 dsh 分发 |
| 4 | `input_sandbox` | 把目标客户端 claude_code 的 launch 命令替换为不存在的命令（第二道保险） |
| 5 | `input_validate` | `input validate` 通过（10 个客户端配置合法） |
| 6 | `launch_dry_run` | `launch --dry-run` 排除发起者 dsh，claude_code 状态为 DRY_RUN |
| 7 | `simulated_enter` | 以 claude_code 正常执行 `discover_project.py enter`（真实的 goal 转发路径），且没有 auto_dispatch 结果 |
| 8 | `dispatch_no_verify` | `input dispatch --no-verify` 后 claude_code 为 JOINED、status=COMPLETED、joined 列表包含 claude_code |
| 9 | `guard_workdir_mismatch` | `input join` 使用错误工作目录，必须 exit 3 且 `INPUT_WORKDIR_MISMATCH` |
| 10 | `guard_unknown_adapter` | 把 adapter 改成未知值，`input validate` 必须 exit 2 且 `INPUT_CONFIG_INVALID` |

第 3 阶段是必要的安全闸：新生成的 `clients.json` 不写 `input.auto_dispatch`，
而 enter 把缺失值当作开启；不先关掉的话，第 7 阶段的模拟入群会向另一个
enabled 客户端（dsh）走真实桌面适配器分发。第 4 阶段是第二道保险：即使开关
回归，目标客户端的 launch 命令也只会是 `__input_smoke_no_such_client__`。

## 退出码

| 命令 | 成功 | 失败 |
|---|---|---|
| `python scripts/swarm.py input smoke` | 0 | 2（`INPUT_SMOKE_FAILED`，`error.details.failing_stage` / `failing_stages` / `report`） |
| `python scripts/input/smoke.py`（独立运行） | 0 | 1 |

第 9、10 阶段内部会分别看到 exit 3 / exit 2，这是被测命令的预期拒绝结果；
冒烟把它们记为 PASS，整体仍然 exit 0。

## 报告字段

顶层字段：

| 字段 | 含义 |
|---|---|
| `ok` | 全部阶段通过为 true |
| `home` | 一次性临时 home 的绝对路径 |
| `home_preserved` / `home_deleted` | 报告生成时 home 是否还在 / 是否已删除 |
| `cleanup` | `deleted`、`kept`、`preserved_after_failure` 或 `delete_failed` |
| `keep_home` | 调用方是否要求保留 |
| `goal` | 模拟入群使用的 goal 文本 |
| `project_id` / `launch_id` | 临时项目与 launch 的 id |
| `joined` / `states` | dispatch 的 JOINED 列表与逐客户端状态 |
| `duration_seconds` | 总耗时 |
| `stages` | 逐阶段结果数组 |

每个 stage 至少包含 `name`、`ok`、`duration_seconds`、`exit_code`、`error_code`；
阶段相关字段按需出现，例如 `home`、`home_created`、`config_created`、`enabled`、
`auto_dispatch`、`client`、`command`、`clients`、`states`、`initiator_excluded`、
`target_state`、`action`、`needs_plan`、`expected_exit_code`、`expected_error_code`。

## 它证明了什么，不证明什么

**证明**：launch 描述符、initiator 排除、配置校验、goal 转发式的模拟入群、
broker 的 JOINED 判定、dispatch 完成状态，以及两个负向护栏。

**不证明**：真实桌面客户端的 UIA/CDP 注入、窗口选择器是否匹配、真实客户端的
AI 是否真的执行了 `input join`。这些仍由独立 live 检查覆盖：

- `python scripts/swarm.py input probe --client <client>`：探测窗口/命令/CDP 能力；
- `python scripts/swarm.py input status --launch <launch_id>`：查看真实分发的逐客户端状态；
- 真实分发使用 `python scripts/swarm.py launch ...`（或控制台的一次输入自动分发），
  详见 `docs/INPUT-E2E-HANDOFF.md` 与 `.research/input-e2e-report-20261103.md`。

## 约束与回归

- 仅使用 Python 标准库；不依赖 uiautomation/CDP/网络。
- 不打开真实客户端，不接触真实 home；临时 home 位于系统临时目录。
- 回归：`python -m pytest tests/test_input_smoke.py -q`（6 个测试），
  以及仓库 AGENTS.md 要求的全量 pytest、插件 node 测试与 `swarm.py doctor --json`。
