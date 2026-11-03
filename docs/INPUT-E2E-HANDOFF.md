# Input 自动化测试交接（其他电脑）

分支：`main`  
最新提交：`043c7a5`（远程已确认）

## 拉取

```bash
git clone https://gitee.com/hansonjack/agent-swarm.git
cd agent-swarm
git log -1 --oneline
```

已有仓库：

```bash
git pull origin main
```

## 已真实验证

| 客户端 | 类型 | 验证结果 |
|---|---|---|
| Claude Code | CLI | JOINED，项目 `P-goal-274c15692fec` |
| Pi | CLI | JOINED，同一项目 |
| ZCode | 桌面 UI | JOINED，同一项目，目录 `D:\agentswarm\_build\workdir_project` |
| WorkBuddy | 桌面 UI | JOINED，同一项目，同一目录 |

ZCode/WorkBuddy 均实际执行了：
- 在客户端 UI 选择/创建项目目录；
- 权限选择 **完全访问 / 允许完全访问**；
- 输入 join 命令并提交；
- 写入 ack，broker 判定 `JOINED`。
- 错误目录会返回 `INPUT_WORKDIR_MISMATCH`。

全量测试：**445 tests OK**。

## 其他电脑测试步骤

1. 安装/登录要测的客户端；
2. 每个客户端先打开项目并选择**当前输入对应的项目目录**；
3. 每个客户端权限切到**完全访问**；
4. 初始化/校验：
   ```bash
   python scripts/init_swarm.py init
   python scripts/swarm.py input validate --json
   ```
5. 入口客户端 launch：
   ```bash
   python scripts/swarm.py launch --goal-file goal.txt \
     --client dsh --agent A-dsh-host \
     --working-directory "<当前项目目录>" --json
   ```
6. 被邀请客户端执行：
   ```bash
   python scripts/swarm.py input join --launch L-... \
     --agent A-<client>-host --client <client> \
     --working-directory "<同一目录>" --json
   ```
7. 检查：
   ```bash
   python scripts/swarm.py input status --launch L-...
   ```
   只有 ack/`JOINED` 才算成功；输入框清空、进程启动不算。

## 尚未完成真实测试

- DSH：Web/Electron，建议 CDP 或浏览器自动化；
- 豆包、智谱 AutoClaw、千问办公、Codex：当前机器未安装；
- OpenCode：已检测到 CLI，但需要先登录/认证（`Missing Authentication header`）。

## Chromium/Electron 客户端可选用 CDP

客户端以 `--remote-debugging-port=<port>` 启动后：

```json
"input": {
  "method": "cdp",
  "cdp_port": 9333,
  "cdp_title_regex": "WorkBuddy"
}
```

可选依赖：`websocket-client`。CDP 注入已在真实 Chromium 测试页验证。

## 重要注意

- agent id 只能用字母/数字/连字符；`claude_code` 这类 client id 不要直接拼进 agent id，
  用 `A-claude-...`。
- `launch` 和 `join` 的 `--working-directory` 必须一致；
- 桌面权限确认必须选“完全访问”，否则会每步弹确认或阻塞；
- 不要把未安装/未登录/无权限的客户端标记为 JOINED。
