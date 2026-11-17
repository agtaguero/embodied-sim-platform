# Git 工作流

[AGENTS.md](../AGENTS.md) 是工程协作规则入口。使用线性 `main` 和短期 `codex/<主题>` 分支；
独立并行工作使用 worktree。用户明确要求优先，纯咨询不制造提交。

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
git fetch --no-tags origin
git log --oneline --left-right main...origin/main
```

目标必须是 `agtaguero/embodied-sim-platform`。每次任务或接续开始前先同步远程；
在干净、无人占用的 `main` 上执行 `git merge --ff-only origin/main`，再创建任务分支。
有在途修改时保留原状并隔离 worktree，不切换其他对话的 HEAD，不整体 stash。
同一任务继续复用分支；依赖未合入功能时记录实际基点和依赖。

fetch 失败须先定位网络、认证或引用问题并验证修复；不使用旧 `origin/main` 冒充新状态。
遇到损坏引用先核对 `git fsck`、实际引用及是否有并发 Git 操作，只修复已确认的损坏项，
不批量删除内部引用或锁文件。临时修复备份在 fetch、引用完整性检查通过且无用途后删除。

## 实现与提交

仅修改本任务文件。提交前核对完整差异、适用验证和暂存范围：

```bash
git add -- <已核对文件>
git diff --cached
git diff --cached --check
git commit -m 'type(scope): concise summary'
```

采用 Conventional Commits，标题及正文使用英文，标题不超过 72 字符。完成独立、可验证改动后创建本地提交。
共享目录的小型无交叉文档例外使用 `git commit --only -- <本次文件>`，并串行执行 Git 写操作。
不提交他人在途修改，不用无差别 add、整树恢复、强制 clean 或 reset 处理共享工作区。
验证失败先修复；需保留中断进度时用 `chore(wip)` 并记录缺项，不将其合入主线。

验证要求见[本地开发](guides/local-development.md)。重大重构或迁移前使用
`checkpoint/YYYY-MM-DD-before-<主题>` 注释标签保存已提交基点。
标签不包含未提交文件和忽略数据。必要的数据备份在验证后按[清理规则](project-layout.md)删除；
Git 检查点与发布标签保留。

## 线性合入、推送、清理

先重新 fetch，核对整个 `main..任务分支` 的依赖、差异、验证及 merge commit。
任务分支落后或分叉时，仅对独占、未共享且无其他分支依赖的历史 rebase，再重新验证。
不能改写 `main` 或已共享历史，不用普通 merge 绕过线性要求。

```bash
git fetch --no-tags origin
git log --oneline origin/main..main
git log --oneline main..<任务分支>
git rev-list --merges main..<任务分支>
git diff --stat main...<任务分支>
# 在干净且无人占用的主线工作区：
git switch main
git merge --ff-only origin/main
git merge --ff-only <任务分支>
```

完成合后复核，核对 origin 的拉取/推送地址和全部待推送提交，记录 `git rev-parse main`，
然后执行 `git push origin main`。使用 `git ls-remote origin refs/heads/main` 核验远程 SHA
等于记录的已验证本地主线。网络、认证、保护规则或历史冲突阻塞时保留提交并报告，不强推。
这一步已有长期授权，代码及纯文档均适用；已验证并合入 main 的指定 `claude/*` 分支同样
允许普通快进推送并核验。其他分支、标签、目标仓库及创建 PR 需另有明确授权。

确认任务分支 tip 已是 main 祖先、没有未保存工作和活跃引用后，移除完成的 worktree，
使用 `git branch -d <任务分支>` 删除本地分支。未合入或仍被使用的分支保留。
结束时报告提交、验证与未覆盖范围、合入/推送/分支清理情况，以及剩余脏文件归属。
