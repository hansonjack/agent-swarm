# 独立的 DSH 测试实例（不碰 desktop 实例）

> 目的：在**隔离的 profile / 目录**里加载 `agent-swarm-console` 插件做验证，
> 绝不影响正在使用的 desktop 实例（`C:\Users\A\.dsh\profiles\desktop`）。

## 为什么需要隔离

- 插件安装是 **profile 级**的：装进 desktop profile 会立刻影响你当前所有会话；
- 控制台会注册首页入口与 HTTP 路由，未验证前不应进主实例；
- 测试实例使用独立端口，两个实例可同时存在。

## 启动

```powershell
cd D:\agentswarm\agent-swarm-console
pwsh -File .\test-instance\start-test-instance.ps1
```

脚本会：

1. 在 `D:\agentswarm\_build\dsh-test\` 下创建 `profile\`、`data\`、`logs\`；
2. 用与 desktop **完全相同**的 host 入口启动，但把 profile 换成测试目录；
3. 等待并打印测试实例的 Web GUI 地址（`http://127.0.0.1:<port>`）；
4. 日志写到 `logs\host.log`。

停止：

```powershell
pwsh -File .\test-instance\stop-test-instance.ps1
```

## 在测试实例里安装插件

打开脚本打印的地址，进入 **Plugins → Add plugin**，选择本目录：

```
D:\agentswarm\agent-swarm-console
```

安装后**新开一个会话**（插件在会话启动时加载），首页输入框下方应出现入口，
New Session 行还有一个「蜂群」快捷按钮。

## 验证清单

| 检查 | 期望 |
|---|---|
| 首页入口 | 输入框下方 / New Session 行出现「Agent Swarm 控制台」 |
| 展开面板 | 六个页签：输入 / 配置 / 列表 / 健康 / 日志 / 进化 |
| 列表 | 项目数与 `python scripts/swarm.py status --json` 一致 |
| 健康 | 每个客户端显示 已安装 / 端口 / 可注入 / 原因码 |
| 分发（预览） | 点「预览」得到 `DRY_RUN`，不碰任何客户端 |
| 分发（真实） | 只勾一个已装客户端，观察 `SENT → JOINED` 与步骤日志 |
| 日志 | 能看到插件侧 steps 与项目事件 |

## 安全边界

- 测试实例与 desktop 实例共享 `~/.agent-swarm`（那是技能的数据目录，只读用途）；
- 测试实例**不会**自动改 desktop profile；
- 卸载：在测试实例的 Plugins 页移除即可；删掉 `_build\dsh-test` 等于重建干净环境。

## 已知未验证

- host 是否允许在没有桌面壳的情况下只跑 Web（本脚本按 host 入口原样启动）；
- 测试实例的端口分配方式（脚本从日志里抓 URL，不硬编码）。
