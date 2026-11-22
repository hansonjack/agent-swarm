# 共享 OpenViking 部署与逐客户端配置（v1.6 Shared OV Mode）

目标：**一个蜂群共用一个 OpenViking**。所有客户端的 Agent 看到同一份经验/知识/索引；
任务板仍以共享盘为权威（OV 不是任务板/锁，见 `protocols/openviking-swarm.md`）。

## 1. 现状（本机实测）

| 项 | 值 |
|---|---|
| OV 服务 | 单实例，监听 `0.0.0.0:1933`（本机 `127.0.0.1:1933`） |
| 数据目录 | `D:\openviking\data`（单 workspace，不是每个客户端一份） |
| 认证 | `api_key`（租户 key） |
| 配置文件 | 服务端 `~/.openviking/ov.conf`；客户端凭据 `~/.openviking/ovcli.conf` |
| 已连接客户端 | DSH（`@openviking/dsh-memory-plugin`）、Pi（`~/.pi/agent/mcp.json`）、Zcode（`~/.zcode/cli/config.json`）、WorkBuddy（`~/.workbuddy/mcp.json`）、Claude Code（user scope，`claude mcp list` 已 Connected）、Codex（`~/.codex/config.toml`，stdio proxy 已验证 24 个工具） |
| 待确认客户端 | 豆包（未发现 MCP 配置入口；支持则按 3.7 添加，不支持则仅共享盘协作） |

> **结论**：本机服务端本来就是"一个 OV"；之前 skill 写成"本地私有记忆"是设计错误（v1.6 已改）。
> 真正需要修的是：让**每个客户端**都连这一个 OV，并用**显式资源命名空间**共享经验。

## 2. 统一连接参数

| 参数 | 值 |
|---|---|
| MCP URL | 本机：`http://127.0.0.1:1933/mcp`；跨机：`http://<OV主机内网IP>:1933/mcp` |
| Header | `Authorization: Bearer <租户 API key>` |
| 租户 key | 见 `~/.openviking/ovcli.conf` 的 `api_key`（各客户端必须用**同一个**） |
| 共享命名空间 | `viking://resources/agent-swarm/` |

不要用 root key 分发给客户端；不要每台机器启动第二个 OV。

## 3. 逐客户端配置

### 3.1 DSH（已配置）

`@openviking/dsh-memory-plugin` 读取 `~/.openviking/ovcli.conf`；默认
`recallPeerScope=all`（跨 peer 召回）。无需改动。
验证：在 DSH 里直接调用 OV 工具 `write`/`read` 共享命名空间。

### 3.2 Pi Code Agent（已配置）

`~/.pi/agent/mcp.json`：

```json
{
  "mcpServers": {
    "openviking": {
      "url": "http://127.0.0.1:1933/mcp",
      "headers": { "Authorization": "Bearer <租户 API key>" },
      "exposure": "direct"
    }
  }
}
```

跨机只改 `url` 的 host。

### 3.3 Zcode（已配置）

`~/.zcode/cli/config.json` 的 `mcpServers.openviking`：

```json
{
  "type": "http",
  "url": "http://127.0.0.1:1933/mcp",
  "headers": { "Authorization": "Bearer <租户 API key>" }
}
```

### 3.4 Claude Code（新增）

```powershell
claude mcp add --transport http openviking `
  http://127.0.0.1:1933/mcp `
  -H "Authorization: Bearer <租户 API key>" `
  -s user
claude mcp list    # 应出现 openviking
```

### 3.5 Codex（新增）

`~/.codex/config.toml` 追加（用 OV 自带 stdio proxy，避免不同 Codex 版本的 HTTP header 差异）：

```toml
[mcp_servers.openviking]
command = "C:\\nvm4w\\nodejs\\node.exe"
args = [
  "C:\\Users\\<user>\\.dsh\\profiles\\desktop\\node_modules\\@openviking\\dsh-memory-plugin\\servers\\mcp-proxy.mjs",
]

[mcp_servers.openviking.env]
OPENVIKING_URL = "http://127.0.0.1:1933"
OPENVIKING_MCP_URL = "http://127.0.0.1:1933/mcp"
OPENVIKING_API_KEY = "<租户 API key>"
OPENVIKING_CREDENTIAL_SOURCE = "env"
OPENVIKING_RECALL_PEER_SCOPE = "all"
```

> 首次配置后在 Codex 里让 Agent 调用一次 OV 工具，确认能看到共享命名空间。
> 若你的 Codex 版本支持 HTTP MCP，也可改用 `url = "http://127.0.0.1:1933/mcp"` + header 配置。

### 3.6 WorkBuddy（已配置）

`~/.workbuddy/mcp.json` 已有 `openviking`（`type: streamableHttp`，URL `http://127.0.0.1:1933/mcp`，
Bearer 默认租户 key）。无需改动；跨机只改 URL。若该文件被重写，按下列结构补回：

```json
{
  "mcpServers": {
    "openviking": {
      "type": "streamableHttp",
      "url": "http://127.0.0.1:1933/mcp",
      "headers": { "Authorization": "Bearer <租户 API key>" },
      "disabled": false
    }
  }
}
```

### 3.7 豆包（待确认）

豆包桌面端目前未发现 MCP 配置入口。若版本支持 MCP，按 3.2 的 JSON 添加；否则它只能通过共享盘
（任务板/research/decisions/交付）参与，**无法共享 OV**，需在部署清单里明确标注。
不要为它单独起本地 OV（会产生第二套记忆）。

## 4. 跨机器

1. OV 服务已经监听 `0.0.0.0:1933`；在 OV 主机上放行防火墙 1933（仅内网/VPN）。
2. 其他机器的客户端把 URL 改为 `http://<OV主机IP>:1933/mcp`，key 不变。
3. 用 `scripts/ov_check.py --url http://<OV主机IP>:1933 --json` 验证连通/认证/共享根。
4. 只允许可信内网访问；api_key 泄露等于记忆库泄露。

## 5. 验证共享是否生效（逐客户端）

1. 客户端 A（任一）用其 OV 工具写：
   `viking://resources/agent-swarm/_ov-check/<agent>.json`（内容含 agent_id、时间、client）。
2. 客户端 B 用其 OV 工具 `read`/`list` 同一路径；能看到 A 的条目 → 共享成功。
3. 任一机器跑：

```bash
python scripts/ov_check.py --json
# 输出 endpoint/auth/user/shared_root/entries；exit 0 = 通过，2 = 失败
```

4. 若 B 看不到 A：先检查 URL/key 是否一致，再检查 A 是否写到了 `viking://resources/` 而不是
   客户端私有记忆；最后检查 OV 服务日志/权限。

## 6. 经验写入约定（防噪音）

- 共享 OV 只写：`README.md`、`presence/`、`experience/`、`research-index.md`、`decisions/` 摘要。
- 不写：任务状态、claim/租约、进度、密钥、长文正文（长文放共享盘）。
- 每条经验必须带共享盘证据路径 + 适用版本/环境 + 失效条件。
- 一个项目同质经验只保留一条，更新而不是堆叠。

## 7. 故障排查

| 现象 | 检查 |
|---|---|
| 某客户端看不到 OV 工具 | MCP 配置是否被该客户端加载；重启客户端；`claude mcp list` 等 |
| 能看到工具但搜不到别人的记忆 | URL/key 是否同一租户；是否只查了 peer 私有记忆；改用显式 `viking://resources/agent-swarm/` |
| 401/403 | key 错误或用了 root key；从 `ovcli.conf` 重新取 |
| 跨机连不上 | OV 主机 IP/防火墙/监听地址；`curl http://<ip>:1933/health` |
| 写入成功但另一客户端看不到 | 写入路径不是共享命名空间；或该客户端连到了另一个 OV |
| 经验过时被复用 | 检查条目日期/版本/失效条件；复用前回共享盘验证 |

## 8. 控制台健康检查与本地优先（v1.7）

- **本地优先**：本机 OV 若是 `auth_mode=dev`（`D:\openviking\ov.conf`），**无需 API key**；
  `ovcli.conf` 的 `api_key` 可为空。`ov_check.py` 已支持 dev（只有拿到 key 才带 Authorization）。
- **不要用云端 controlplane**：DSH 全局若挂了 `openviking-controlplane`（火山按量计费 +
  `AGENTPLAN_API_KEY`），余额不足会 **402**。蜂群必须用本地共享 OV（`127.0.0.1:1933/mcp`）。
  控制台健康页会检测并告警云端 controlplane；是否停用它由用户决定（属 DSH 全局配置）。
- **控制台健康页「共享 OpenViking」区块**（host `openviking.js`）：
  - `GET /agent-swarm-console/api/openviking/health`：本地 OV 探活 + 共享根项目数 + 逐客户端接入审计（local/cloud/missing）。
  - `POST /agent-swarm-console/api/openviking/setup`：给缺失客户端一键写入本地共享 OV 的 HTTP MCP 配置（合并、自动备份）。
  - 逐客户端审计覆盖 dsh（memory-plugin）/zcode（stdio proxy）/claude_code（插件/MCP）/pi/workbuddy（mcp.json）/codex（config.toml）。
- **共享生效判定**：所有客户端 status=local 且同一 URL；经验写 `viking://resources/agent-swarm/<goal_key>/`
  才跨客户端可见（见 §5 与 `protocols/openviking-swarm.md`）。

## 9. 各客户端 MCP 接入方式（实测调研，v1.8）

插件 `setupClients`/`autoSetupSharedOv` 自动按下表配置（启动 + 分发前，幂等、写前备份）：

| 客户端 | 接入方式 | 配置位置 / 命令 |
|---|---|---|
| dsh | memory-plugin（读 ovcli.conf） | `@openviking/dsh-memory-plugin`，本地无需改 |
| zcode | stdio proxy（读 ovcli.conf） | `~/.zcode/cli/config.json` `mcp.servers.openviking` |
| claude_code | HTTP MCP / 插件 | `~/.claude.json` `mcpServers.openviking`（type:http） |
| pi | HTTP MCP | `~/.pi/agent/mcp.json` `mcpServers.openviking` |
| workbuddy | streamableHttp | `~/.workbuddy/mcp.json` `mcpServers.openviking` |
| codex | HTTP MCP | `~/.codex/config.toml` `[mcp_servers.openviking]` url |
| qoder | HTTP MCP | `~/.qoder/settings.json` `mcpServers.openviking`（type:http） |
| opencode | remote MCP | `~/.config/opencode/opencode.json` `mcp.openviking`（type:remote） |
| agy | CLI 管理 | `agy mcp add --type http openviking http://127.0.0.1:1933/mcp`（审计用 `agy mcp list`） |
| codebuddy | — | **本机未安装**（无命令/进程/配置目录）；安装后按 CodeBuddy MCP 文档补 |
| doubao | — | **豆包桌面版是消费级助手，无 MCP 配置入口**（联网查证 + `public_config.json` 仅 text_picker）；仅共享盘协作 |

> agy 的 MCP 由其 CLI 管理（`agy mcp add/remove/list`），不直接写配置文件；插件经 shell 调 `agy.cmd`。
> codebuddy/doubao 无法接 OV 时，仍通过共享盘（任务板/research/decisions/交付）参与协作，不影响蜂群运转。


