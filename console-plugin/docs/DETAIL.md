# Agent Swarm 控制台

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
| agv | `--yes --dangerously-skip-permissions` | CLI agent 全权限（安装后按 `agv --help` 校准） |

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
| 列表 | 项目（状态/阶段/planner/未完成/认领中）、客户端 |
| 健康 | 每客户端：已安装、端口、输入面、可注入、原因码 |
| 日志 | 插件侧分发步骤（steps.jsonl）+ 项目共识事件（board/events） |
| 进化 | 分析最近 N 天 → 检测器信号；跑门禁（doctor + 全量测试）；分发预检 |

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
`INPUT_UNCERTAIN` 并保留步骤日志。`agent.joined.details.cwd` 与分发目录不一致时记
`WORKDIR_MISMATCH` 警告：部分客户端（ZCode / WorkBuddy）是自己的 agent 在 skills 目录里
执行 `enter`，`cwd` 反映的是那条命令的工作目录，不一定是会话目录；所以「目录是否切过去」
以 `prepare` 的 `expectText` 断言为准。

## 安装

把本目录作为 bundle 安装（DSH：**Plugins → Add plugin**，或 `plugin_manager`
`action: install_bundle`，`target` 传本目录绝对路径）。安装后**新开会话**生效。
入口在**右侧栏「自动化任务」下方**（`sidebar.panellist`，order 30）。
