# agent-swarm 项目协作规则

> 本文件是本仓库的硬性发布纪律。任何改动（代码/配置/技能副本）必须满足以下全部条款，
> 不允许「改完就跑」或只跑子集测试。

## 一、每次改动后的强制全量回归（缺一不可）

1. **全量 pytest**：`python -m pytest tests -q`（全部测试文件，不是子集）。
   任何失败必须修复或明确说明原因，禁止跳过。
2. **插件 JS 单测**：`node --test console-plugin/test/*.test.mjs`（配置归一、重试策略等）。
3. **doctor**：`python scripts/swarm.py doctor --json` 必须 `ok: true`
   （`skill_copy_current` 是 warning，但必须人工确认 5 份副本与仓库一致）。
4. **文档计数**：`README.md` 里的测试数必须等于 `pytest --collect-only -q` 的实际数。
5. **无测试残留**：`git status --porcelain` 必须干净（除本次要提交的文件）；
   测试不得在仓库根目录或用户目录留下 draft/log/临时文件。

## 二、配置必须真正生效（防「改了代码但配置没生效」）

插件配置是**持久化**的（`clients.json`），代码默认值 ≠ 实际生效值。

- 修改任何客户端默认行为（prepare 步骤、launch 参数、超时、重试次数）时：
  - **必须**把该字段改为「代码所有」（归一化时忽略持久化值），或
  - 递增 `CONFIG_VERSION` 并在迁移中丢弃旧持久化字段。
- 发版前必须通过 API 实测生效配置：
  - `GET /agent-swarm-console/api/config` 返回的 `clients.*` 包含新字段/新值；
  - 例：zcode/workbuddy 的 `prepare` 必须来自代码默认（含 `optional: true`）；
  - 例：`retry_attempts` 必须出现在 cdp 客户端上。
- 出现「代码改了但线上还是旧行为」时，先查持久化配置是否覆盖，再改代码。

## 三、新代码必须真正生效（分三层验证）

| 层 | 生效方式 | 验证方法 |
|---|---|---|
| Python 技能 | 同步 5 份技能副本后，下一条命令即生效 | `doctor` 副本一致；跑真实命令验证行为 |
| Host 插件（console-plugin/host） | **必须重启 DSH 宿主** | 进程启动时间 > 部署文件 mtime；API 新字段存在（如 `/ticker` 的 `last_status_ms`、`/dispatch/progress` 的 retry 字段） |
| Client 插件（client.js） | 页面刷新后生效 | 面板截图核对 |

未重启宿主的改动一律视为「未生效」，不得声称完成。

## 四、真实分发必须全过程视觉跟踪

每次声称「分发可用」前，必须对一个真实 goal 完成：

1. 派发前：输入页截图（目录、客户端 pill）；
2. 派发中：分发进度截图（每个客户端状态/耗时/重试次数）；
3. 派发后：项目列表截图（项目创建、参与人数）；
4. 竞选：竞选区块截图（轮次、参选者、票数、评分明细）；
5. 任务：任务表截图（分派/处理/验证）；
6. 收尾：无残留进程、`git status` 干净。

截图/日志必须给出可复现路径。

## 五、问题记录

实盘发现的问题记入本地监控记录 `<repo>/.monitor/findings.md`（带时间戳与证据），
修复后在 commit message 中引用问题编号与验证结果。
