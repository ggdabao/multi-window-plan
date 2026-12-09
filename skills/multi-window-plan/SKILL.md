---
name: multi-window-plan
description: >-
  将已定稿的多模块/多 MR 开发方案拆分为并行与串行波次，并默认通过本机 Antigravity ConversationService
  自动创建独立 git worktree 与侧边栏新会话窗口开跑；支持零 token 后台监听实现串行 MR 自动接力，
  也可按需退回纯输出精简启动提示词（供手动新建原生 Worktree 会话）或生成独立只读终审窗口。
  适用于复杂方案拆 MR、多窗口并行/串行实施、以及本地提交后的隔离复审。
---

# 多窗口规划与自动编排（Multi-Window Plan）

本技能用于「总控规划窗口 → 多个独立执行窗口（各带 Codex 实施）→ 独立只读终审窗口」的三层流水线。

## 辅助脚本

```bash
P=<this skill dir>/scripts/launch-window.py
python3 "$P" spawn  --repo <repo> --branch <branch> --title "[MR1] ..." --prompt-file <prompt.md> \
                    [--base origin/master] [--worktree-dir <dir>] [--no-worktree] \
                    [--model inherit|<model-id>] [--tags plan:x,wave:1] \
                    [--state-file <state.json> --item-id mr1] [--dry-run]
python3 "$P" signal --state-file <state.json> --item-id mr1 --status done|blocked [--mr <url>] [--commit <sha>] [--note "..."]
python3 "$P" wait   --state-file <state.json> --item-id mr1[,mr2] [--wait-merge --repo <repo>] [--interval 15]
python3 "$P" status --state-file <state.json>
```

> 状态文件与自动建出的 worktree 默认放在仓库外 `~/.local/state/multi-window-plan/<plan-slug>/`，绝不污染业务仓库。脚本通过 `urllib` 显式绕过系统代理直连本机 `$ANTIGRAVITY_LS_ADDRESS`，不会踩代理超时坑。

## 标准流程

### 1. 先定波次与冲突矩阵（确认后再发车）

方案定稿后，向用户输出一张极简**波次调度表**（用编号便于拍板）：

| 波次 | 编号 | 模式 | 拟定分支 | 改动文件/目录边界 | 依赖前置 |
| --- | --- | --- | --- | --- | --- |

同时标明：
- **公共文档禁写**：多窗口并行期间，各执行窗口**严禁修改公共 Plan 文档**（只读引用），避免互相冲突；
- **向用户确认三件事**（带推荐选项）：
  1. 本波拉起方式：**A（默认）** 一键自动建最新 `origin/master` worktree 并拉起侧边栏新窗口；**B** 只吐精简提示词由用户手动建原生 Worktree 会话；
  2. 若含串行波次：是否开启**零 token 自动接力**（`MR1 提完 MR 立刻接力` / `等 MR1 合入 origin/master 再接力` / `等用户回总控敲“下一波”`）；
  3. 本次新窗口模型与 Codex 档位（**不固化档位**，按用户当前用量决定）：`spawn` 默认 `--model inherit`（自动读取当前总控窗口正在用的精确模型 + 思考深度，读不到时回退 `pro`）；若用户为某个/全部窗口指定不同模型或思考档（如 Neon High / Carbon High / Sonnet High），先运行 `agy models` 核对精确 ID 后按窗口分别传 `--model <id>`。

### 2. 生成高信噪比的新窗口启动 Prompt

每个 MR 的启动 Prompt 必须精炼、可直接执行，严格遵守 5 条约束：
1. **按需读文档**：只给主计划路径 + **精确行号或小节名**，明确注明「无需通读整份方案」；
2. **独立 Worktree 路径**：使用 `{{WORKTREE_DIR}}`（脚本会自动替换为新建目录），要求新窗口指挥官及 `codex-task.sh --cwd` 全程在该目录工作；
3. **硬红线与禁区**：写清文件边界、核心安全/兼容红线（不堆无用旧兼容）、并行期间禁改公共 Plan 文件；
4. **收尾与交接约定**：遵循 `/codex-handoff`，未获用户确认不擅自 commit/push/提 MR，提 MR 后附人话版改动说明且不盯 CI；若开启了自动接力，在末尾附一行 `signal` 命令（仅在用户明确确认“提 MR / 可以开始下一个”并完成收尾后执行）；
5. 末尾固定附一句：**「开工核对基线与源码后，如有冲突或口径不明先反问我。」**

### 3. 拉起新窗口（默认模式 A）

用户确认后：
1. 先将本波各 MR 的启动 Prompt 写入 `~/.local/state/multi-window-plan/<plan-slug>/prompts/<id>.md`；
2. 逐个调用 `python3 "$P" spawn ... --state-file <state.json> --item-id <id>`（建议先对首个跑一次 `--dry-run` 核对参数）；
   - 每个并行 MR 都会基于最新 `origin/master` 建出完全隔离的独立 git worktree 并立刻在侧边栏弹出带标题的新窗口开跑；
   - 如调用本机 `ConversationService` 遇权限/沙箱阻断，立即如实告知用户并无缝退回模式 B（直接输出已写好的精简 Prompt）。
3. 汇总返回本波每个窗口的标题、分支、worktree 路径与会话链接 `[标题](conversation://<id>)`。

### 4. 串行自动接力（按需开启，零 token 空转）

若用户选择了串行自动接力：
1. 总控窗口通过 `run_command`（`WaitMsBeforeAsync=500`）后台启动：
   `python3 "$P" wait --state-file <state.json> --item-id <上游id> [--wait-merge --repo <repo>]`
   然后立刻结束本轮等待系统自动唤醒（**绝不轮询，0 模型 token 消耗**）。
2. 当上游窗口写下 `done`（以及 `--wait-merge` 确认已合入 `origin/master`）后，`wait` 自动退出唤醒总控窗口；
3. 总控窗口核对状态无误，自动调用 `spawn` 拉起下一波新窗口并汇报（若上游返回 `blocked`，立刻停下向用户汇报）。
4. 若中途重启过 Antigravity 客户端导致后台 `wait` 中断，用户回总控说“继续下一波”时，直接 `status` 读取状态文件无缝续接。

### 5. 独立只读终审窗口（Clean-room Audit）

当某重要分支在本地提交完成、提 MR 前需要零历史包袱二审时，用 `spawn --no-worktree`（指向该分支已有 worktree）拉起一个独立终审窗口，Prompt 写清：
- 仅只读审核，不改代码不提交；
- 精确提交范围 `<base-sha>..HEAD`（不直接 diff 可能已前进的 `origin/master`）；
- 按需只读主计划对应红线行号；
- 结合 `codex-task.sh review --base <base-sha> --focus "..."` 输出有源码依据的 P0/P1/P2 与可否合入结论。

## 已知边界（务必对用户诚实）

- 通过 `spawn` 自动拉起并外挂 `git worktree` 的并行窗口，代码与分支 100% 隔离，但 Antigravity 客户端自带的右侧「Files Changed」面板默认绑定项目主目录而非外挂 worktree（不影响 WebUI 预览、聊天汇报、`git diff` 和 GitLab MR 查看）。若用户特别需要客户端原生 Files Changed 视图，退回模式 B 输出提示词手动新建原生 Worktree 会话即可。
- 已合入且不再使用的自动 worktree 不会擅自删除，待用户要求清理时再统一 `git worktree remove`。
