# console-plugin（Agent Swarm 控制台 · DSH 插件）

这是 `agent-swarm` 技能的 DSH 控制台插件：**输入框上方选一个工作目录 + 完全访问权限，一次「分发」把
`/agent-swarm <目标>` 注入到每个客户端**（ZCode / WorkBuddy / 豆包 / DSH 自身 / CLI 客户端），
并记录每一步证据（`~/.dsh/agent-swarm-console/steps/<trace>.jsonl`）。

> 主开发目录是 `D:\agentswarm\agent-swarm-console`，本目录是同步进来的副本（两边改完记得重新同步）。

## 安装

在 DSH 里把本目录作为 bundle 安装：

```bash
# 或者用 DSH 的 Plugins → Add plugin，选本目录
```

- 入口：**右侧栏「自动化任务」下方 → Agent Swarm 控制台**
- 宿主 API：`http://127.0.0.1:18777`（被占用时依次回退到 18778/18779/18780，客户端按同顺序探测）
- bundle 在进程启动时加载，**装完/改完需要重启一次 DSH**

## 能力

| 能力 | 说明 |
|---|---|
| 目录选择 | 输入框上方的 📁 目录选择器 → 宿主弹原生文件夹对话框；结果写 localStorage |
| 目录硬校验 | 空 / 相对路径 / 像目标文本 / 不存在 → `USAGE` 拒绝，绝不把目标文本当目录 |
| 自动注入目录 | 各客户端 `prepare` 配方按自己的 UI 控件选中同一目录（ZCode 项目 / WorkBuddy 分组 / 豆包项目 / DSH 工作区） |
| 完全访问 | ZCode（风险弹窗：勾「我已了解风险」→「确认启用」）、WorkBuddy（「确认允许完全访问？」→ 勾选 → 允许）、豆包（菜单选「全部允许」）、DSH（`permissionPresets.set(session, 'danger-full-access')`） |
| CLI 全权限 | claude / pi / codex / opencode / agy 各自的 `permission.args` 在 spawn 时追加 |
| 六页签 | 输入 / 配置 / 列表 / 健康 / 日志 / 进化 |
| 项目任务详情 | 列表页多一列「目标（插件输入）」；点击项目进入任务详情，按 **分派 → 处理 → 验证** 展示每个任务（含标题、独立验证标记、交付物与事件） |

## 实测状态（2026-11-18）

- 目录 + 完全访问 + `agent.joined`：**ZCode ✅ / WorkBuddy ✅ / 豆包 ✅**（`agent.joined.details.cwd` 为插件所选目录）
- **DSH 自身**：宿主原生建工作区 → 建会话 → attach → 设 `danger-full-access` → 发目标 → JOINED ✅
- 已知残留：ZCode 开头的「新建任务」偶发点空 → 会如实 `PREPARE_FAILED`（不会带着旧权限发送）

## 文档

- 详细设计/踩坑：[`docs/DETAIL.md`](docs/DETAIL.md)
- 图标预览：[`docs/icon-preview.html`](docs/icon-preview.html)
- 隔离测试实例脚本：[`test-instance/`](test-instance/)
