# Git 工作流

授权范围见 [AGENTS.md 的 Git 工作流与长期授权](../AGENTS.md#git-工作流与长期授权)。
只读咨询不要求同步或提交。每轮开始修改前执行以下检查，接续旧任务也要重新核对。

## 开始修改

```bash
git status --short
git branch --show-current
git diff
git diff --cached
git worktree list
git log -5 --oneline
git remote get-url --all origin
git remote get-url --push --all origin
```

确认拉取和推送地址均指向指定的 GitHub 仓库（末尾 `.git` 可有可无），分清当前修改和工作区的归属，再同步远程。

```bash
git fetch --no-tags origin
git log --oneline --left-right main...origin/main
```

- 在干净且无人占用的 `main` 上执行 `git merge --ff-only origin/main`。独立任务从同步基点创建 `codex/<主题>`，接续任务按下文的线性规则同步原分支，不用普通 `git pull` 产生合并提交。依赖未合入功能时记录实际基点和依赖。
- 主线推送中断时，交接未推提交范围和阻塞原因。续接先刷新远端，禁止继续往已分叉的本地 `main` 叠加提交。已有重放分支时，逐项核对提交顺序、补丁和最终文件树，验证远端独有改动仍在。保留原提交和其他任务的引用，不要重复应用补丁。
- 有在途修改时隔离 worktree，不切换其他对话的 HEAD。worktree 不携带未提交修改、被忽略的环境、模型和数据库。
- 同步失败先定位网络、认证或历史问题，验证修复后再开始修改。不得以旧的 `origin/main` 冒充最新状态。遇到损坏引用先检查 `git fsck`、实际引用和并发 Git 操作，只修复已确认的损坏项，不批量删除内部引用。临时备份在 fetch 和引用完整性检查通过且无用途后删除。
- 不用 `reset --hard`、`clean -fd/-fdx`、整树 `restore/checkout` 或整体 stash 清理其他任务。已提交变更优先用 `git revert` 回退。

## 实现与提交

重大重构或迁移前用 `git tag -a` 创建 `checkpoint/YYYY-MM-DD-before-<主题>` 注释标签，验证完成后可建 `checkpoint/YYYY-MM-DD-<主题>`。
保留检查点和发布标签。标签只记录已提交基点，无法恢复脏文件或被忽略的数据，文件迁移和删除另按[数据清理规则](project-layout.md#测试产物与临时备份)准备恢复手段。

仅修改本任务文件。按[交付标准](../AGENTS.md#测试验证与交付标准)验证每个独立改动，在任务结束前提交。实现、测试和必要说明放在一起，无关功能、重构和清理分开提交。
不为每次保存提交，无变化不建空提交。用户明确要求暂不提交时遵从。

以下示例中，先将 `$file` 设为已核对的文件路径。只暂存部分差异时，将第一条命令换成 `git add -p -- "$file"`。提交前核对完整暂存内容。

```bash
git add -- "$file"
git diff --cached
git diff --cached --check
git commit -m 'type(scope): concise summary'
```

- 使用 Conventional Commits，scope 可省略，标题及正文用英文，标题不超过 72 个字符。
- 共享或已有脏工作区禁用 `git add .`、`git add -A` 和 `git commit -a`。索引含其他任务时不得一并提交或清空。
- 共享目录仅允许无交叉的小型文档维护留在现有分支。说明原因，串行执行 Git 写操作，逐一列明路径并用 `git commit --only -m 'docs: concise summary' -- "$file"` 提交。同文件有交叉或归属不清时先隔离或协调，禁止整文件提交。
- 遇到索引锁、HEAD 或提交范围变化时先重新核对，不删除锁文件、不覆盖其他操作。
- 验证失败先修复。环境缺失或任务中断时，可用 `chore(wip): ...` 保存本次进度并记录缺项。未通过验证不得宣称验收通过、合入主线或打发布标签。

## 线性合入、推送、清理

合入前重新核对远程地址并 fetch。先将 `$topic` 设为待合入的本地分支名。在干净且无人占用的主线工作区操作，若已在 `main` 可省略切换。

```bash
git fetch --no-tags origin
git log --oneline --left-right main...origin/main
git switch main
git merge --ff-only origin/main
git merge-base --is-ancestor main "$topic"
git log --oneline "main..$topic"
git rev-list --merges "main..$topic"
git diff "main...$topic"
```

`main` 必须是任务分支的祖先，待合入范围不能含合并提交。落后或分叉时，仅对独占、未共享且无其他分支依赖的任务历史 rebase 到最新 `main`，重新验证并复查整个范围。
不得改写 `main` 或共享历史，不用普通 merge、`--no-ff` 或强推绕过线性要求。

确认全部差异、依赖及适用验证均通过后，执行 `git merge --ff-only "$topic"`。合后复核主线提交、工作区及适用检查，再核对拉取和推送地址及全部待推提交。

```bash
git status --short
git remote get-url --all origin
git remote get-url --push --all origin
git log --oneline origin/main..main
git rev-parse main
```

记录已验证的本地 SHA。按授权使用普通快进推送，随后核验远程分支。

```bash
git push origin main
git ls-remote origin refs/heads/main
```

远程 SHA 必须等于推送前记录的值。已获授权的云端会话分支同样核对目标、待推提交和对应分支 SHA。
网络、认证、保护规则或历史冲突阻塞时保留提交并报告，不绕过保护或验证。

## 工作树退出与失效登记

用 `git merge-base --is-ancestor "$topic" main` 确认任务分支已合入。检查 `git worktree list --porcelain` 和各相关工作区，
确认无未保存工作或活跃对话。将 `path` 设为本任务工作树的实际路径，在其他工作树中执行 `git worktree remove "$path"`，
再清理临时父目录。需要跨重启续办的工作树放在持久目录。
无工作树引用时用 `git branch -d "$topic"` 删除本地分支，禁用 `-D`。未合入、验证失败、仍在使用或不能安全 rebase 的分支保留并说明原因。

重启、异常退出或临时路径消失后，用 `git worktree prune --dry-run --verbose --expire now` 检查失效登记。
逐项排除临时卸载、锁定、活跃会话及未完成的 Git 操作，核实登记中没有待保存的暂存差异，提交已由保留的分支或标签引用。
`prune` 作用于整个仓库，无法指定单个路径。仅当预览中的全部对象都已确认且无并发增删时，才可用相同过期条件去掉 `--dry-run` 执行。
随后复查工作树、分支和预览。清除失效登记不代表分支已合入，不能据此删分支。
