# 蜂群

给 `agent-swarm` 技能用的 DSH 控制台插件。职责边界（见
`agent-swarm-console-final-design-20261118.md`）：

- **插件（本包）**：工作目录选择、打开客户端、注入用户原文、把选中的目录自动切到各客户端、
  写各客户端 `skills/`、配置、列表、健康、日志、进化编排。
- **技能（Python）**：入场、竞选、规划、任务板、认领、交付、验收、完成门、不变量工具、进化提案。
  技能的 `~/.agent-swarm/projects/*` 对本插件**只读**。

## 工作目录：一处选择，自动注入每个客户端

输入页的**输入框上方**是目录选择器（对齐 DSH 输入框的工作区选择）：

1. 点 `📁 选择工作目录`（或已选目录名）→ 宿主弹**原生文件夹对话框**（`POST /pick-folder`）；
2. 选中的绝对路径回填到输入框上方，并写入 `localStorage`（关掉面板再打开还在）；
3. 点「分发」时，这个路径会作为 `workdir` 传给每个客户端，由配置里的 `prepare` 步骤**在该客户端自己的
   UI 里选中同一目录**，然后才注入 `/agent-swarm <目标>`。

目录名用 `path.basename`（`{workdirBase}` 占位符）在客户端里做匹配，所以同一个目录在
ZCode「项目」、WorkBuddy「分组」、豆包「项目」里都用同一个名字。

## prepare：每个客户端一段声明式步骤

`clients.json` 的每个 cdp 客户端有 `prepare` 数组，动作由 `host/drivers.js` 实现，
**代码里不出现客户端名字**：

| 动作 | 作用 |
|---|---|
| `clickText` | 按文本点击（默认 DOM 点击；`real: true` 走真实鼠标事件，`container`/`minX`/`retry` 可调） |
| `clickSelector` / `fillSelector` | 选择器点击 / 填值（`{workdir}`、`{workdirBase}` 占位符） |
| `openMenu` | 幂等地展开弹层（点开→校验 `readyText`→没开就再点一次） |
| `nativeFolder` | 用 Win32（`fill-folder-dialog.ps1`）填写并确认客户端刚弹出的「选择文件夹」原生对话框 |
| `expectText` | 收口断言：客户端界面里真的出现了这个目录名 |
| `waitText` / `waitTextGone` / `wait` / `press` / `eval` / `hostScript` | 辅助 |

已实测通过的三条：

| 客户端 | 步骤（摘要） | 结果 |
|---|---|---|
| WorkBuddy | 新建任务 → `.cr-workspace-picker` → 选同名分组（没有则「选择本地文件夹」+ 原生对话框） | chip = `wsp-test`，agent 入场 `cwd = D:\agentswarm\_build\wsp-test` |
| 豆包 | 点芯片左侧控件（`beforeText: 全部允许`）→ 选同名项目 / 「通过本地文件夹创建项目」→ 原生对话框 → 创建 | chip = `wsp-test`，agent 入场 `cwd = D:\agentswarm\_build\wsp-test` |
| ZCode | 新建任务 → 工作区 chip → 项目列表选同名项目；没有则「创建项目」→ 填项目名称 → 源文件夹「选择文件夹」→ 原生对话框 → 「创建项目」→「**信任文件夹并创建**」→ **最后**再设权限：权限芯片 → 「完全访问」→ 勾「**我已了解风险**」→「**确认启用**」 | chip = 目录名；权限芯片 = 完全访问（独立探针复核） |
| WorkBuddy | 新建任务 → `.cr-workspace-picker` → 选同名分组（没有则「选择本地文件夹」+ 原生对话框）→ 权限 `.cr-permission-setting` = 允许完全访问 | chip = `wsp-test`，agent 入场 `cwd = D:\agentswarm\_build\wsp-test` |
| 豆包 | 点芯片左侧控件（`beforeText: 全部允许`）→ 选同名项目 / 「通过本地文件夹创建项目」→ 原生对话框 → 创建 → 权限菜单选「全部允许」 | chip = `wsp-test`，agent 入场 `cwd = D:\agentswarm\_build\wsp-test` |

### 权限（一律完全访问）

**CLI 客户端一律以「全部权限」启动**：每个 CLI 的开关不同，所以写在该客户端的 `permission.args`，
`injectViaCli` 在 spawn 时自动追加：

| 客户端 | 追加参数 | 含义 |
|---|---|---|
| claude_code | `--dangerously-skip-permissions` | 绕过所有权限确认 |
| pi | `--approve` | 信任项目本地文件 |
| codex | `--dangerously-bypass-approvals-and-sandbox` | 跳过审批与沙箱 |
| opencode | `--auto` | 自动放行 |
| agy | `--yes --dangerously-skip-permissions` | CLI agent 全权限（安装后按 `agy --help` 校准） |

CDP 客户端（ZCode / WorkBuddy / 豆包）走 UI 里的权限控件：

| 客户端 | 控件 | 选项 | 落点 / 坑 |
|---|---|---|---|
| ZCode | 输入框工具栏权限芯片（标签随状态变化） | 计划模式 / 变更前确认 / 自主模式 / 完全访问 | 点「完全访问」会弹风险确认：`[role=checkbox]`「我已了解风险」**未勾选时「确认启用」是 disabled**，必须勾选后再点；**建/选项目会把权限重置回默认**，所以权限必须放在项目步骤之后 |
| WorkBuddy | `.cr-permission-setting` | 仅「允许完全访问」 | 默认即为完全访问 |
| 豆包 | 工具栏「全部允许」 | 始终询问 / 按需确认 / 全部允许 | 选「全部允许」 |

验证方式：`steps/<trace>.jsonl` 里的 `prepare:expectText 完全访问` 是**配方自证**，另外用独立探针读控件真实文案复核
（ZCode 芯片、WorkBuddy `.cr-permission-setting`、豆包 权限按钮），两者一致才认为切换成功。
- 原生对话框靠 Win32 消息驱动（`EnumWindows` + `WM_SETTEXT` + `BM_CLICK`）。Electron 的
  「选择文件夹」是 Shell 的 Common Item Dialog，客户端主进程模态时 UIA 拿不到它，所以这里不用 UIA。
- `.ps1` 必须存成 **UTF-8 with BOM**：Windows PowerShell 5.1 读无 BOM 的 `.ps1` 会按 ANSI 解码，
  中文直接变成乱码并导致解析失败。
- 分发是串行 + 带校验窗口的，三个 CDP 客户端一次分发大约 2–3 分钟；面板的结果表要等
  `POST /dispatch` 返回才渲染，期间只有 `steps/<trace>.jsonl` 能看到进度。

## 六个页签

| 页签 | 内容 |
|---|---|
| 输入 | 目录选择器 + 目标 + 客户端勾选 → 分发；六态（DRY_RUN / SENT / JOINED / INPUT_UNCERTAIN / FAILED / SKIPPED）+ 证据 + `cwd` |
| 配置 | 十个客户端的勾选（= 自动分发）、方法（cdp / dsh-native / cli）、端口、可执行路径；保存前校验、原子写 |
| 列表 | 项目（**目标原文** / 状态 / 阶段 / planner / 未完成 / 认领中 / 更新时间）、客户端；**点击项目进入任务详情**：任务标题 → 分派（created_by）→ 处理（交付/认领）→ 验证（verified_by，独立验证标记），点任务展开目标/验收/交付物/认领历史/事件 |
| 健康 | 每客户端：已安装、端口、输入面、可注入、原因码 |
| 日志 | 插件侧分发步骤（steps.jsonl）+ 项目共识事件（board/events） |
| 进化 | 分析最近 N 天 → 检测器信号；跑门禁（doctor + 全量测试）；分发预检 |

## 时间显示

技能侧落盘的所有时间戳都是 **UTC ISO-8601（...Z）**。面板一律按**本机时区**显示，
统一格式 `YYYY-MM-DD HH:mm:ss`：

- `fmtTime(value)`：单元格/字段级时间（`2026-11-19T10:51:00Z` → `2026-11-19 18:51:00`）
- `fmtClock(value)`：只要时分秒（进度/自检这类当天信息）
- `fmtText(text)`：事件摘要里**内嵌**的 UTC 时间也一起换掉
  （例：`renewed T-003 until 2026-11-19T11:27:13Z` → `... until 2026-11-19 19:27:13`）

无时区信息的裸时间（`2026-11-19 10:51` 这类 MySQL 风格）按 UTC 解释（技能侧就是这么写的）。

覆盖范围：列表页（入场/最近活动/更新）、项目详情（创建/更新/任务更新/事件）、
日志页（分发步骤 + 项目事件）、竞选页（发起时间/投票时间/事件）、健康页（自检时间）。

## 分发进度（输入框下方实时清单）

分发是**异步**的：面板 `POST /dispatch { async: true }` 拿到 `trace_id` 就返回，
随后每 700ms 轮询 `GET /dispatch/progress?trace=`，把每个客户端的状态画成清单。

状态机（宿主内存记录，保留最近 20 次）：

| 状态 | 含义 | 由谁打点 |
|---|---|---|
| `queued` | 排队中 | dispatch 开始时 |
| `cli-check` | 检查 CLI 能否运行 | CLI 闸门 |
| `opening` | 正在打开客户端 | `injectViaCdp` 的 `onPhase('open')` |
| `preparing` | 界面就绪，准备目录/权限 | `onPhase('ready')`（dsh-native 建好会话时同样报） |
| `sent` | 已发送（含 pid） | `onPhase('submitted')` / `onPhase('spawned')` |
| `waiting` | 已发送，等待入群 | verify 阶段开始 |
| `joined` | 已入群（含 project_id / event_id） | verify 命中或对账通过 |
| `uncertain` | 未确认（超时 / 不在项目参与者里） | verify 超时 / 对账降级 |
| `failed` | 失败（带原因） | 各阶段错误 |

要点：

- 异步分支在**调用 dispatch 之前**就建进度记录，这样「没选目录 / 目标为空」这种
  立刻失败也会出现在清单里（而不是让面板一直转圈）
- 面板也会本地先拦一次「没选工作目录」，提示更快
- 进度接口连续 5 次查不到 → 提示「宿主没有这次分发的进度记录，请重启 DSH」

## 静默：不弹 cmd 窗口

所有子进程都必须 `windowsHide: true`，否则 Windows 上会一闪而过一个黑窗
（`shell: true` 会经 `cmd.exe`，最容易闪）。审计后修掉的三处：

| 位置 | 场景 |
|---|---|
| `host/console.js` skill 检查的 `spawn(..., { shell: true })` | 环境健康 / act 跑技能脚本（主因） |
| `host/console.js` `spawn('git', ...)` | 进化页读 git 历史 |
| `host/drivers.js` `pickFolder` 的 PowerShell | 旧的原生目录对话框 |

唯一保留 `windowsHide: false` 的是 `launchApp` —— 那是要你看得见桌面客户端窗口。

## 性能

面板首屏**不等 CLI 自检**（首跑要 30~40s，会卡住整页）：

| 面板调用 | 之前 | 现在 |
|---|---|---|
| `GET /clients`（首屏） | **39962ms** | 改成 `?cli_check=0` → **811ms** |
| `GET /config` | 5ms | 4ms |
| `GET /cli/checks`（读上次自检证据） | — | 2ms |

配套改动：

- **cli_check=0**：只做「装没装 / 端口通不通」探测，不跑 CLI；配置页与健康页首屏都用它
- **SWR 缓存**：带自检的 `/clients` 有旧结果就先返回、后台刷新（第二次 39962ms → 821ms）；
  同一客户端的并发请求共用一次进程
- **并行探测**：10 个客户端并行 probe（含 3 个 CDP attach），不再串行
- **健康页**：首屏用 `/cli/checks` 显示上次落盘证据 + 时间戳；「跑 CLI 自检」按钮才真跑
- **事件扫描**：`recentJoins` 只读「不早于 since 那天」的事件文件 + `(path,mtime,size)` 缓存

实测：点「配置」到 10 行客户端渲染完成 **51ms**。

## API 安全

两个入口：

| 入口 | 用途 | 鉴权 |
|---|---|---|
| `/agent-swarm-console/api/*`（同源，挂在 DSH webServer 上） | 面板正常调用 | 跟着 DSH 自己的会话鉴权 |
| `http://127.0.0.1:18777-18780/agent-swarm-console/api/*`（loopback） | 旧宿主 / 本机脚本 | 见下 |

loopback 的护栏：

- **不返回任何 CORS 头**：跨站网页既拿不到响应，预检也过不去
- **拒绝跨站 Origin**（只允许无 Origin 或 `127.0.0.1/localhost` 来源）→ `403 FORBIDDEN_ORIGIN`
- **POST 必须 `content-type: application/json`**（`text/plain` 这类"简单请求"绕不过预检）→ `415`
- **请求体上限 1MB** → `413`（先回响应再断连，调用方拿得到明确状态码）
- 坏 JSON → `400 USAGE`，不会静默当成空对象

目的：任意网页都不能通过 `POST /dispatch` 驱动本机客户端。

## 数据位置

```
~/.dsh/agent-swarm-console/          # 插件自己的数据（不进技能 home）
├── clients.json                     # 客户端配置（唯一清单，含 prepare）
├── steps/<trace>.jsonl              # 每次分发的逐步日志（含 prepare 每步结果）
└── evolution/<id>.json              # 检测报告
```

## 三种输入通道

- `cdp`：启动客户端时带 `--remote-debugging-port`，用 `/json/list` 选页面，
  `Input.insertText` 输入（走编辑器管线），再点真实发送按钮，Enter 兜底。
  必须清 `ELECTRON_RUN_AS_NODE`（否则 Electron 客户端启动即退）。
- `dsh-native`：DSH 自己的会话——工作区 → 新建会话 → prompt（不驱动自己的网页）。
- `cli`：`pi` / `claude` / `codex` / `opencode` 直接起进程并传 `--prompt`（`cwd = workdir`）。

每次 CDP 调用都有超时（连接 10s、调用 20s、原生对话框 25s），单个客户端卡住不会把整次分发拖死。

## 成功判据

**`SENT ≠ JOINED`**。只有项目事件里出现该客户端的 `agent.joined` 才标绿；否则
`INPUT_UNCERTAIN` 并保留步骤日志。

判定顺序（三道闸，缺一不可）：

1. **事件匹配**：`agent.joined` 的 `client` 与目标客户端同名（下划线/连字符等价、大小写不敏感），
   且落在同一个 canonical 项目里。
2. **推断归属（谨慎）**：找不到同名事件时，若项目里出现「本次分发之后新注册的 agent」，
   标 `JOINED + attribution=inferred + CLIENT_NAME_MISMATCH` 并记录它真实自称的 client。
   注意：项目里**原有的** agent 重新心跳（re-entered）不算新入群 —— 否则没派的客户端会被
   错误推断成别人。一条事件只能被一个客户端认领。
3. **对账**：分发结束前读项目真实参与者 `agents/*.json`，`JOINED` 但不在参与者里的
   降级为 `INPUT_UNCERTAIN (NOT_IN_PROJECT)` 并写 `verify-reconcile` 步骤。

`cwd` 说明：客户端都是在各自 `skills/agent-swarm` 目录里执行 `enter`，这种 `cwd`
记 `cwd_kind=skill-dir`、**不告警**；只有落在别的真实项目目录才记 `WORKDIR_MISMATCH`。
「目录是否切过去」以 `prepare` 的 `expectText` 断言为准。

## 安装

把本目录作为 bundle 安装（DSH：**Plugins → Add plugin**，或 `plugin_manager`
`action: install_bundle`，`target` 传本目录绝对路径）。安装后**新开会话**生效。
入口在**右侧栏「自动化任务」下方**，名字是 **蜂群**（`sidebar.panellist`，order 30，入口名 **蜂群**）。

## CLI 客户端：后台静默运行 + 「先验证再启用」

### 1. 后台静默（不弹 cmd 窗口）

Windows 上 `shell: true` 会经 `cmd.exe` 启动，父进程无控制台时容易弹出黑窗。现在改为：

| 客户端形态 | 解析结果 | 启动方式 |
|---|---|---|
| npm shim + node 脚本（pi） | `node.exe <cli.js>` | 直连 node.exe，**不走 cmd** |
| npm shim + 真 exe（claude / opencode） | `...\bin\xxx.exe` | 直连 exe |
| PATH 里就是 exe（agy） | `agy.exe` | 直连 exe |
| 兜底 | 原命令 | cmd 单命令行 + `windowsHide` |

spawn 统一 `detached: true` + `windowsHide: true`，stdio 重定向到
`~/.dsh/agent-swarm-console/cli-logs/<trace>-<client>.log`（可溯源，不再 stdio:ignore 丢输出）。

实测：pi / opencode 子进程枚举可见窗口均为 0（ConsoleWindowClass 无）。

### 2. 两段式自检（「先确保能正常运行，才能使用」）

| 阶段 | 做法 | 证明什么 |
|---|---|---|
| version | 跑 `--version`，要求 exit 0 且有输出 | 二进制可执行 |
| smoke | 真跑最小 prompt：`请执行命令 echo AGENT_SWARM_CLI_OK，然后只回复输出`，要求 stdout 含哨兵值 | 认证 / 模型 / **工具执行**链路可用 |

分发闸门：CLI 客户端必须有 1 小时内 `ok=true` 的两段记录，否则 `FAILED / CLI_NOT_VERIFIED`
（`CLI_NOT_INSTALLED` 表示命令都解析不到）。记录在 `cli-checks.json`。

### 3. 本机实测结论（2026-11-19）

| 客户端 | version | smoke | 真实入群 | 结论 |
|---|---|---|---|---|
| pi | 1.4.0 | 哨兵通过 | JOINED | ✅ 启用 |
| opencode | v2.3.2 | 哨兵通过 | JOINED | ✅ 启用 |
| claude_code | 2.1.314 | 哨兵通过 | JOINED（34.5s） | ✅ 启用（`verify_seconds=420`） |
| agy | 1.5.12 | 哨兵通过 | JOINED | ✅ 启用（走用户自己的 shim） |
| codex | — | 未安装 | — | ⛔ 关闭 |

**教训**：`agy --version` 退出码 0，但真跑 prompt 才暴露缺 key——只验版本号会误判「能跑」。

### 3.1 agy 为什么用 shim-cmd（不实现任何代理）

用户 PATH 里 `agy` 指向自己写的 wrapper（`%LOCALAPPDATA%\agy\shim\agy.cmd`），
wrapper 内部 `set` 好代理相关环境变量后再调用真 `agy.exe`。
本项目**不实现、不复制**它的代理逻辑，只是「照用户的命令跑」：

- 解析时优先看 `<command>.cmd`；若该 .cmd 含**字面量** `set "NAME=VALUE"`
  （npm shim 只有 `%~dp0` 派生赋值，会被排除）→ 判定为 env 注入型 wrapper，
  整条交给 `cmd /d /s /c <shim>` 执行（plan=`shim-cmd`），让它自己的环境生效。
- PATH 从注册表重新读取（`HKLM\...\Environment` + `HKCU\Environment`），
  避免 DSH 进程启动早、PATH 是旧快照（本例里旧快照只有 `bin`，新 PATH 里 `shim` 在前）。

实测：agy `--version`=1.5.12，哨兵 smoke 通过，真实分发 JOINED，子进程可见窗口 0。


### 3.2 claude_code 为什么曾表现为「挂起」（已查明并修复）

**结论：claude 没有挂起，它在正常按技能干活，只是慢；另有两点我们自己的判定错误。**

用 `--output-format stream-json --verbose` 抓到的真实执行序列（90s 内 1409 条事件）：

1. `swarm.py init` → ok
2. `swarm.py doctor` → ok
3. 写 `goal.txt`（用户原文）
4. `hostname` → DESKTOP-2BHCMHJ
5. `discover_project.py enter --agent A-claude-code-DESKTOP-2BHCMHJ` → `SEMANTIC_INVALID`（agent id 不许大写）
6. grep `AGENT_ID_RE` → 改小写重试 → 继续

技能已装在 `~/.claude/skills/agent-swarm`（`-p "列出可用 skill"` 的输出里能看到 agent-swarm），
调用链正常。我们曾把它记成「挂起」，实际是三个问题叠加：

| 问题 | 现象 | 修复 |
|---|---|---|
| 校验窗口太短 | claude 2~4 分钟才入群，我们在 120s 就判 INPUT_UNCERTAIN | 支持每客户端 `verify_seconds`，claude=420 |
| client 名不匹配 | 它报名 `claude-code`（连字符），配置 id 是 `claude_code`（下划线），直配永远不等 | `normalizeClientId()`：小写 + `_`/`-` 等价后比较 |
| 把告警当故障 | stderr 的 `[claude-code:unrecognized_model]`（走 deepseek 中转的名字）被自检判成不可用 | 从不可用标记里移除；可用性只看 smoke 哨兵是否真执行 |

修复后实测：claude_code 分发 **34.5s JOINED**，闸门 ok，子进程无可见窗口。

⚠ 已知差异（不影响入群）：claude 入群时上报的 cwd 是技能目录
（它按技能要求 `cd` 到 skill root 跑 python），因此出现 `WORKDIR_MISMATCH` 告警。
这是客户端行为差异，不是分发失败；分发本身的工作目录是正确传下去的。
### 4. 客户端身份注入

Agent 会自己编 client 名（实测 opencode 曾自称 `zcode`，导致入群归属错、校验超时）。
启动 CLI 时注入：

- `AGENT_SWARM_CLIENT=<client id>`
- `AGENT_SWARM_AGENT=A-<client>-cli`

技能侧把这两个环境变量当作 `--client` / `--agent` 的默认值。若仍出现自称不一致，
校验循环会记 `JOINED + attribution=inferred + warning=CLIENT_NAME_MISMATCH + declared_client`，
不静默丢成超时、也不谎报。
