# 并行写隔离（worktree-isolation，策略 C §5.6 · P2 可选）

> 适用对象：认领 **implementation** 任务、且工作目录是 **git 仓库**的 worker / 协调者。
> 目的：多个 agent 并行改同一仓库时不互踩（工作区文件冲突 / 分支污染）。
> 依据：`../protocols/worker-fanout.md`、`dsh-superagent-mapping.md`（worktree 评估）。
> **可选**：不满足前提就走轻量路线（`artifacts/<task>/` + 交接 patch），绝不给只读任务加 worktree。

## 1. 何时用 worktree（全部满足才用）

1. 任务 `type == "implementation"`（要写代码/改文件）；
2. 工作目录是 git 仓库（`git rev-parse --is-inside-work-tree` 成功）；
3. 任务会**修改仓库内受版本控制的源文件**（不是只读分析、不是只写 `artifacts/`）。

不满足任一条 → **不用 worktree**，走第 4 节轻量路线。研究/设计/测试/验证/文档类任务默认轻量路线。

## 2. per-task worktree + 分支（worker）

```bash
# 在仓库根（workdir）为当前任务建独立 worktree + 分支；分支名带 task_id 防冲突。
BR="swarm/<TASK_ID>-<AGENT_SLUG>"
WT="<repo>/.swarm-worktrees/<TASK_ID>"
git worktree add -b "$BR" "$WT" HEAD
cd "$WT"
# 在 worktree 里改代码、跑测试；产物/证据仍写共享盘 <project>/artifacts/<TASK_ID>/ 与 tests/。
git add -A && git commit -m "<TASK_ID>: <一句话>"
# 交付里记录分支名 + commit sha，供协调者合并。
```

- 一个任务一个 worktree + 分支；**不同任务不共用分支**。
- 只在建好的 worktree 里写源文件；不要直接改主工作区（`workdir` 根）的受控文件。
- 交付 `artifacts[].path` 指向共享盘证据；另在交付 `summary`/`known_limits` 写明 `branch` 与 `commit`。

## 3. 合并（协调者）

- 协调者验收通过后，把各任务分支合并回主分支（`git merge --no-ff swarm/<task>-...`），解决冲突后提交。
- 合并顺序按任务依赖；有冲突时优先保留已验证交付的改动，冲突细节写决策记录。
- 合并完成、任务 completed 后清理 worktree：`git worktree remove "$WT"` + 删分支。
- **禁止** force-push 共享分支、禁止直接在主分支上并行写。

## 4. 轻量路线（非 git / 只读 / 不满足前提）

- 产物写 `<project>/artifacts/<TASK_ID>/` 命名空间（每任务独立子目录，天然不互踩）。
- 需要把改动交回仓库时：生成 **patch**（`git diff > <project>/artifacts/<TASK_ID>/change.patch`，
  非 git 则直接交付文件清单 + sha256），写进交付；由协调者/后续 implementation 任务统一应用。
- 只读任务（research/verification 等）**只读源文件、只写 artifacts/**，不建 worktree、不改源文件。

## 5. 硬规则 / 反模式

1. 不给只读任务建 worktree（纯开销）。
2. 不在主工作区并行写受控源文件（会互踩）；要并行写就走 worktree 或 patch 交接。
3. 不 force-push / 不直写共享主分支。
4. worktree 是**本地隔离**，不是交付权威：交付/验证仍以共享盘 `delivery/` + `validate_delivery.py` 为准。
5. 崩溃遗留的 worktree/分支由协调者按任务终态清理（completed→合并清理；failed/dropped→移除），不留幽灵分支。
