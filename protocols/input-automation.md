# 跨客户端输入自动化（v1.13）

> 设计稿见根目录 `input-ui-automation-design-20261103.md`。本协议只描述可执行入口；
> 任务板/选举/交付协议不变。

## 1. 配置

安装后第一次 `init_swarm.py init` 在交互终端会提示选择客户端；配置写入：

```text
~/.agent-swarm/input/clients.json
```

非交互配置：

```bash
python scripts/swarm.py input setup --enable dsh,zcode,codex --yes
python scripts/swarm.py input validate
```

之后可手工增删/禁用 `clients` 中的客户端；下次 launch 直接读取，无需重启。

## 2. 入口客户端

入口客户端先按正常流程 `enter`，然后创建 launch。**桌面客户端必须先在客户端 UI 选择与
`--working-directory` 一致的项目目录，并把权限切到“完全访问”**；否则 Agent 可能在错误
目录或每次命令都弹权限确认。

```bash
python scripts/swarm.py launch --goal-file <goal.txt> \
  --client <client> --agent A-<client>-<host> --project <P> \
  --working-directory "<项目工作目录>" --json
```

- 排除 initiator，只向配置中 `enabled: true` 的目标分发；
- 首个创建项目的 `enter` 会自动分发（配置 `input.auto_dispatch`，默认开），
  用 `board/auto-dispatch.json` 保证每个项目只分发一次；`auto_dispatch_targets` 可限定目标；
- 桌面目标：注入 `/agent-swarm <用户原始 goal 文本>`（与用户手输内容一致）；
- 客户端已在运行但无 CDP 时，`launch.launch_missing` + `launch.restart_existing`
  会先重启再注入；composer 未挂载时注入会轮询等待；
- CLI 目标：后台启动并传同一段 goal；
- `--working-directory` 生成到 launch；CI/桌面进程/join 都使用同一目录；
- 输出含每个客户端状态：`SENT / JOINED / INPUT_UNCERTAIN / FAILED / SKIP_UNSUPPORTED`。

## 3. 被邀请客户端

收到 `/agent-swarm <goal>` 后按正常技能流程 `enter` 同一 goal（确定性 goal_key）即可；
broker 以项目里的 `agent.joined` 事件（client 匹配、时间晚于 launch 创建）判定 JOINED。
兼容旧流程：客户端也可以显式执行下面的 join 命令写 ack：

```bash
python scripts/swarm.py input join --launch L-... \
  --agent A-<client>-<host> --client <client> \
  --working-directory "<launch 的工作目录>" --json
```

它会读取 launch 的 `goal.txt`，调用现有 `enter --goal-file` 加入同一项目，并写 join ack。
`--working-directory` 必须与 launch 一致；否则返回 `INPUT_WORKDIR_MISMATCH`。
**成功判据是 join ack 或项目 `agent.joined` 事件二者之一**；UI 输入框清空/进程启动都不算。

## 4. 查看/排障

```bash
python scripts/swarm.py input list
python scripts/swarm.py input probe --client dsh
python scripts/swarm.py input status
python scripts/swarm.py input dispatch --launch L-... --dry-run
```

桌面 UI Automation 依赖可选 `uiautomation`；缺失时桌面 adapter 返回
`SKIP_UNSUPPORTED`，不会阻塞 CLI 或其他客户端。不要手工重复注入已 JOINED 的客户端。

### Chromium/Electron 客户端：CDP 模式

对于 UIA 只暴露 `RootWebArea` 的客户端（Electron/Chromium），可让客户端以
`--remote-debugging-port=<port>` 启动，然后配置：

```json
"input": {
  "method": "cdp",
  "cdp_port": 9333,
  "cdp_title_regex": "WorkBuddy"
}
```

CDP 模式可选依赖 `websocket-client`；它通过 DOM 找到 textarea/contenteditable，
设置输入并点击发送。没有 remote debugging 端口时会明确返回
`INPUT_CDP_UNAVAILABLE`/`SKIP_UNSUPPORTED`，不会假装成功。

## 5. 安全

- 只使用本机配置中的 allowlist；
- 不把完整目标写入剪贴板/日志（只传 launch id）；
- 不绕过登录/验证码/权限/付费弹窗；
- 窗口身份不匹配时拒绝注入；
- 失败隔离，单个客户端失败不取消整体。

## 6. 按客户端配置示例（实测 2026-11-03）

桌面客户端统一先“完全退出 → 默认（已登录）profile + 调试端口重启”，并清掉
`ELECTRON_RUN_AS_NODE`（DSH 会注入，Electron 会启动即退出）。现成启动器：
`%USERPROFILE%\agent-swarm-launchers\restart-*-cdp.cmd`。

```json
"workbuddy": {"input": {"method": "cdp", "cdp_port": 9333, "cdp_title_regex": "WorkBuddy"}},
"zcode":     {"input": {"method": "cdp", "cdp_port": 9334, "cdp_title_regex": "ZCode"}},
"doubao": {
  "input": {
    "method": "cdp", "cdp_port": 9335,
    "cdp_title_regex": "豆包|Doubao", "cdp_url_regex": "doubao-chat",
    "pre_click_texts": ["工作"],
    "prompt_template": "请使用 agent-swarm 技能加入蜂群：读取 D:\\agent-swarm\\SKILL.md，执行 python scripts/swarm.py input join --launch {launch_id} --agent A-doubao-jack --client doubao --working-directory \"{working_directory}\" --json，完成后回复 OK。"
  }
},
"zhipu_autoclaw": {"input": {"method": "cdp", "cdp_port": 9336, "cdp_title_regex": "AutoClaw|zwork"}},
"pi": {"launch": {"command": "pi", "arguments": ["--model", "deepseek-flash", "-p", "{entry}", "--approve"], "stdin": false}}
```

注意：

- 豆包是聊天客户端：要人工选「工作」模式和**工作目录**；`pre_click_texts` 只负责点「工作」。
  提示词必须自然语言点名技能（它不解析 `/agent-swarm --join`）。
- Pi 的默认 provider 可能与其 print 模式凭证不一致（曾 401）；用 `--model deepseek-flash`
  显式指定你实际可用的模型。DeepSeek 503 是上游临时错误，重试即可。
- AutoClaw 的技能路径独立：
  `%APPDATA%\AutoClaw-official\accounts\<id>\runtime\zwork-agent\skills\agent-swarm`。
- 历史 skill 备份不要放在任何 skills 目录内，否则会被当成另一个 skill 加载（ZCode 实测）。
