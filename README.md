# multi-window-plan

将已定稿的多模块 / 多 MR 开发方案拆分为并行与串行波次，通过本机 Antigravity `ConversationService` 自动创建独立 `git worktree` 并拉起侧边栏新会话窗口开跑；支持零 token 后台监听实现串行 MR 自动接力，也可退回输出精简启动提示词或拉起独立只读终审窗口。

## 核心特性

- **波次调度与公共文档防冲突**：先出波次调度表与目录边界，并行期间禁止各窗口修改公共 Plan 文档。
- **一键创建独立 Worktree + 侧边栏新窗口**：`spawn` 基于最新 `origin/master` 建出独立 git worktree（默认放在 `~/.local/state/multi-window-plan/<plan-slug>/`），自动将提示词中的 `{{WORKTREE_DIR}}` 替换为新建目录并弹出新会话窗口。
- **零 token 串行自动接力**：`wait` 后台监听上游窗口状态（支持 `signal` 标记 `done` 或 `--wait-merge` 等待合入 `origin/master`），完成后自动唤醒总控窗口拉起下一波。
- **独立只读终审窗口（Clean-room Audit）**：支持 `spawn --no-worktree` 对本地已提交分支拉起零历史包袱的只读二审窗口，配合 `codex-handoff` 输出有源码依据的 P0/P1/P2 结论。

## 安装

### 方式 1：使用 `skills` CLI

```bash
npx skills add ggdabao/multi-window-plan -g -a antigravity
```

### 方式 2：手动安装到 Antigravity 全局目录

```bash
git clone git@github.com:ggdabao/multi-window-plan.git
mkdir -p ~/.gemini/config/skills
cp -r multi-window-plan/skills/multi-window-plan ~/.gemini/config/skills/multi-window-plan
chmod +x ~/.gemini/config/skills/multi-window-plan/scripts/launch-window.py
python3 ~/.gemini/config/skills/multi-window-plan/scripts/launch-window.py --help
```

## 常用子命令

```bash
P=~/.gemini/config/skills/multi-window-plan/scripts/launch-window.py
python3 "$P" spawn  --repo <repo> --branch <branch> --title "[MR1] ..." --prompt-file <prompt.md> [--state-file <state.json> --item-id mr1] [--dry-run]
python3 "$P" signal --state-file <state.json> --item-id mr1 --status done|blocked [--mr <url>] [--commit <sha>]
python3 "$P" wait   --state-file <state.json> --item-id mr1 [--wait-merge --repo <repo>]
python3 "$P" status --state-file <state.json>
```

## 许可

[MIT License](LICENSE)
