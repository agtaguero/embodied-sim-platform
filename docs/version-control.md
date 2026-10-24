# Git 版本管理

本规范自 2026-10-24 起用于本工程后续对话中的修改。根目录 [AGENTS.md](../AGENTS.md) 是自动加载的工程指令入口，要求每次任务先读取本文；二者均纳入 Git。规则随代码版本保留，旧分支/worktree 若尚无这些文件，需要先带入规范提交再开展新工作。已经运行中的对话不会因文件写入而自动重载指令，继续修改前应重新读取。

采用 **`main` + 短期主题分支 + 独立 worktree + 本地提交 + 验证检查点** 的轻量流程。沿用本仓库的 `codex/*` 和 `checkpoint/*`，暂不增设长期 `develop`/`release` 分支。提交保存在本机 Git 历史中，不等于已经推送或建立远程备份。

## 依据与适用范围

参考用户原有的 `/home/byd/Documents/paper/rule/Git 提交规范指南.md`、`alpha_seed/apps/sim-platform/AGENTS.md` 的本地提交流程，以及本仓库已有提交和检查点。已将适用条款整理到本文，执行本规范不依赖上述外部文件仍然存在。

- 沿用：Conventional Commits、独立逻辑提交、相关验证、只暂存本任务内容、完成后本地提交、报告提交编号及工作区状态、默认不推送或创建 PR。
- 结合本工程：使用现有 `codex/<主题>`，跟踪本仓库的 `AGENTS.md`、测试与 `.gitignore`，保留现有环境和验收目录。
- 其他项目的 `feat/sim-engine`、隐藏本地测试/指令文件、Conda 专用环境及测试产物清理规则不迁入本工程；原指南中的命令示例不是自动执行授权。

主题分支与稳定主线的依据见 [Git 官方分支工作流](https://git-scm.com/book/en/v2/Git-Branching-Branching-Workflows)，并行工作区见 [git-worktree](https://git-scm.com/docs/git-worktree)。跨对话指令加载机制见 [OpenAI 官方 AGENTS.md 说明](https://learn.chatgpt.com/docs/agent-configuration/agents-md)。本规范是工程约定；尚未配置 Git hook 或远程分支保护，不能将其描述为服务器强制校验。

## 每次对话的工作流程

### 1. 识别起点与已有工作

修改前读取工程指令及相关文档，并检查：

```bash
git status --short
git branch --show-current
git log -5 --oneline
git diff --stat
git diff --cached --stat
git worktree list
```

再检查涉及文件的实际 diff，记录本次范围、基点提交和已有在途修改。只读分析不制造提交。已有未提交内容不代表可任意提交、丢弃或整体 stash；范围不重叠时可继续，交叉修改应先隔离或协调。

### 2. 分支与并行对话

| 场景 | 规则 |
|---|---|
| 新功能、修复或重构 | 使用 `codex/<简短英文主题>`，通常从 `main` 创建 |
| 继续同一个任务 | 复用原任务分支，不为每条消息新建分支 |
| 依赖尚未合入的功能 | 从明确的依赖提交派生，在任务说明/提交说明中记录基点与依赖；不能误称基于最新 `main` |
| 多个独立任务并行 | 使用独立 worktree 和不同主题分支，避免共用 HEAD 和暂存区 |
| 共享目录的小型文档维护 | 仅在文件无交叉、内容归属明确时，可在现有分支单独按文件提交，并说明原因；不切换其他对话正在使用的分支 |

使用已有合适 worktree；需要新建时明确基点，在新目录执行操作。worktree 只隔离代码、HEAD 和索引，不复制未提交改动或 `.venv/`、`.models/`、`.local-data/` 等忽略内容。不得为测试随意搬动已有环境、共用真实数据库或覆盖其他任务的运行输出，详细边界见[工程目录](project-layout.md)。

### 3. 实现与按影响验证

每个独立逻辑改动保持可理解、可验证、可回退。相关实现、回归测试和使用说明可以同一提交；功能、无关重构和数据清理分开，避免一个提交捎带多个任务。测试应覆盖实际行为和风险，不为纯文字修改重复跑 GPU 或整个基准。

| 修改范围 | 最低验证要求 |
|---|---|
| 文档、工程规则 | 检查差异、相对链接和命令适用性、`git diff --check` |
| 后端局部逻辑 | `.venv/bin/python -m pytest -q tests/<相关测试文件>`；按影响补充有意义的回归 |
| 跨模块、公共接口或合入主线 | `.venv/bin/python -m pytest -q`，并覆盖相应接口/集成行为 |
| 前端 | `npm --prefix apps/web run build`，涉及交互时验证实际页面行为 |
| 模型、协议、执行身份 | 相关测试及正式重新验证流程，保存新证据；不得改旧 manifest 复用历史通过状态 |
| 环境、资产或数据迁移 | 核对路径、依赖、迁移/恢复安排及必要原生验证；Git 检查点不能备份忽略数据 |

报告实际执行的命令、结果和未覆盖范围。历史验收只作历史证据；不能把两步闭环当作全套模型成绩。验证失败先修复；环境受限或任务中断需要保存进度时，允许 `chore(wip): ...` 本地提交并注明失败/未执行项，但不能标记完成、合入稳定主线或创建发布标签。

### 4. 每个完成单元创建本地提交

本地提交是默认收尾步骤，无须每次再次询问；用户明确要求暂不提交时遵从。不为文件保存、只读咨询或无差异状态制造提交。较长任务按可验证阶段提交，不长期积累已完成的工作区修改。

采用 Conventional Commits，标题不超过 72 个字符，中文或英文均可：

```text
<type>(<scope>): <具体变化>

可选正文：为什么修改、关键取舍、验证结果及未完成项。
可选页脚：Issue 或 BREAKING CHANGE。
```

`type` 使用 `feat`、`fix`、`docs`、`style`、`refactor`、`perf`、`test`、`build`、`ci`、`chore`、`revert`。`scope` 可省略，或使用 `web`、`api`、`evaluation`、`policy`、`runtime`、`git` 等实际模块。例如 `fix(evaluation): reject mismatched action schemas`。

按明确文件或已核对的 hunk 暂存，不使用无差别的 `git add .`、`git add -A`、`git commit -a` 处理共享或已有脏工作区。提交前检查暂存内容；其他任务已暂存的内容不能捎带提交，也不能清空。共享目录的文档例外必须采用明确路径的 `git commit --only -- <本次文件>`，但它会提交这些文件的全部当前内容，因此同文件的他人修改必须先隔离，不能靠路径参数解决。Git 写操作串行执行；发现索引锁、HEAD 或提交范围变化时先重新核对，不能删除锁文件或覆盖其他操作。

每笔提交检查 `git diff --cached --check` 和实际提交范围，完成后用 `git show --stat HEAD`、`git status --short` 核验。结束回复包含分支、提交编号、验证结果、主线/远程状态和剩余改动归属；有阻塞要说明未完成事项。

### 5. 主线集成与检查点

`main` 保存已验证、可作为下一轮起点的工程状态。日常实现放在主题分支；任务完成后核对 **整个待合入分支相对 main 的差异与所有依赖**，运行适用集成检查后可本地合入。无分叉且全链路通过可 `--ff-only`；有分叉时使用 merge 保留双方历史并验证合并结果。不能只验证最新的一笔文档提交就快进整条包含未验收功能的分支。未满足门槛时保留主题分支并明确待合原因。

历史 `main` 落后于在途开发时，不为整理规范而批量合并、重命名或删除分支。后续在适当的集成节点完成验收和合入。远程仓库启用后，受保护主线通过 PR、评审与适用 CI 集成；未经用户要求不推送或创建 PR，已有明确授权继续有效。

- 普通小改动用 commit 即可，不强制每次对话打标签。
- 重大重构/迁移前：注释标签 `checkpoint/YYYY-MM-DD-before-<主题>` 指向已提交基点；有未提交工作时标签不会包含它们，必须先按归属保存或隔离并记录差异。
- 完成验证后：可创建注释标签 `checkpoint/YYYY-MM-DD-<主题>`，说明验证范围；同日重名增加后缀，不移动或覆盖旧标签。
- 正式发布时才使用 `vX.Y.Z` 并说明发布范围、兼容性和验证；已有 `v*-local` 原样保留，普通提交不自动修改版本号或宣称生产发布。
- 合并前后都保留在途工作。共享历史不 rebase、amend 或强推；回退已提交代码优先新增 `revert` 提交。分支删除只在确认已合入、无 worktree/任务引用且得到相应授权后执行。

## 本地落地记录（2026-10-24）

制定本规范时，当前分支为 `codex/generic-policy-benchmark-io`，起始 HEAD 为 `2ed1d14`；`main` 为 `0f897c1`，已有 8 笔后续提交尚未合入。工作区有另一对话的评测接入修改，暂存区初始为空，未配置远程仓库。上述是当时快照，不作为后续对话的实时状态。

本次仅添加根 `AGENTS.md` 并更新本规范，按共享目录文档例外留在现有分支单独提交，避免切换正在使用的分支。不纳入评测代码、README 或其他在途修改，也不替它们执行验收或合入主线。后续独立开发优先使用各自 worktree。

## 既有历史与检查点

以下保留 2026-10-23 的历史记录；原运行记录工作分支为 `codex/run-history-pagination-cleanup`，基于 `0147dfd` 创建，不代表当前分支。

当时历史按用途拆分：

| 提交 | 内容 |
|---|---|
| `cdbe240` | 五套基准与原生模型评测集成，保留原功能变更 |
| `ba35e7d` | 工程目录分区与过渡入口 |
| `599657d` | 移除过渡入口，统一代码和文档的规范路径，并记录该轮验证 |
| `refactor: separate runtime assets from installation caches` | 保持环境与构建缓存，整理运行资产、安装包和下载暂存，提供迁移工具与测试 |
| `chore: retire unused Isaac runtime files while preserving caches` | 清理退役环境与 Cartpole 资产，保留 OFT 转换环境、构建缓存和冻结执行身份，记录清理与验证结果 |

最终本地检查点使用注释标签 `checkpoint/2026-10-23-canonical-layout`。该标签标记这次已验证的工程状态，不是完整基准成绩或生产发布声明；验证范围见[规范路径验证记录](validation/validation-canonical-layout.json)。

本机存储整理前的代码检查点是 `checkpoint/2026-10-23-before-runtime-storage`，完成后的检查点是 `checkpoint/2026-10-23-runtime-storage`。Git 保存迁移工具、测试、文档和精简验证报告；被忽略的缓存及资产文件不会进入提交。对这些目录的移动、已确认垃圾的删除不能通过切换 Git 分支自动撤销，恢复旧代码前应先按[迁移表](project-layout.md)核对其需要的物理路径。

后续功能使用 `codex/<主题>` 分支。功能修改、结构调整与验证证据尽量分成职责明确的提交；不要将未完成的改动混入已验证的版本，也不要改写已经共享的历史。

退役文件清理前后的检查点分别为 `checkpoint/2026-10-23-before-retired-cleanup` 和 `checkpoint/2026-10-23-retired-cleanup`，验证范围见[退役文件清理记录](validation/validation-retired-runtime-cleanup.json)。本次保留代码与模型身份，仅删除已不被活动功能使用的本机安装内容；恢复环境需要按安装规格重建，Git 标签不会包含这些被忽略的文件。

## 运行记录管理检查点（2026-10-23）

功能提交 `b6939c5`（`feat: paginate run history and clean up completed run data`）包含服务端分页与全量筛选、前端和批次分页、已结束运行的文件及数据库联删，以及对应回归测试。验证报告与版本记录另作一笔文档提交；最终注释标签为 `checkpoint/2026-10-23-run-history-cleanup`。

完整测试 530 项通过，前端构建通过。空闲时重启本机 `127.0.0.1:8080` 服务，核验 64 条记录分为 7 页，原有记录状态与 3,814 条日志不变；浏览器已验证翻页、状态筛选和删除弹窗取消。删除执行及失败路径在临时数据目录测试，没有删除真实用户数据。详见[运行记录管理验证](validation/validation-run-history.json)。

Git 仅包含代码、测试和精简报告；数据库、录像、模型、依赖和构建输出仍被忽略。代码回退不会恢复用户主动删除的运行数据；运行数据需要单独备份。

## 常用提交检查命令

```bash
git status --short
git diff --check
git diff
# 再按上方验证表执行本次适用检查
```

跨模块/主线集成执行平台完整回归，前端改动另外执行构建。模型适配、协议或执行身份变化时，按正式流程重新验证模型并保存新证据，不能修改旧 manifest 来复用原验证结果。

按具体文件暂存后检查提交范围。下例的普通 `git commit` 仅用于独占工作区且暂存内容全部属于本任务；共享目录使用上方的明确路径提交：

```bash
git add -- <本次已核对的文件>
git diff --cached --stat
git diff --cached --check
git diff --cached
git commit -m "docs(git): document verified workflow changes"
```

`.gitignore` 排除 `.venv/`、`.runtimes/`、`.models/`、`.local-data/`、`.cache/`、本机验收产物、前端依赖与构建产物等。不要使用强制添加将环境、模型权重、真实数据库或凭据纳入版本控制。历史协议 fixture、依赖锁和精简验收报告有明确用途，应继续跟踪。

## 远程同步与恢复

需要远程备份时，按用户指定的目标仓库及访问权限配置 remote、推送分支并核对结果。2026-10-24 制定本规范时没有 remote；后续以实际 `git remote -v` 为准，不能声称未执行的远程同步已经完成。

查看旧版本可以使用 `git log --oneline` 和 `git show <提交>`；需要恢复历史代码时先保留当前未提交工作，再选择目标文件或新分支。不要通过 `reset --hard`、`clean -fd/-fdx`、整树 `restore/checkout` 或整体 stash 清理其他任务。Git 不保存被忽略的环境、权重和数据库，它们需要独立的备份安排。
