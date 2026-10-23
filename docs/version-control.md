# Git 版本管理

本地当前工作分支为 `codex/run-history-pagination-cleanup`，基于 `0147dfd` 创建，保留原分支与已有检查点，尚未配置远程仓库。提交保存在本机 Git 历史中，不等于已经推送或建立远程备份。

## 提交边界

本轮历史按用途拆分：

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

## 提交前检查

```bash
git status --short
git diff --check
git diff
.venv/bin/python -m pytest -q
```

前端改动另外在 `apps/web/` 执行构建。模型适配、协议或执行身份变化时，按正式流程重新验证模型并保存新证据，不能修改旧 manifest 来复用原验证结果。

按具体文件暂存后检查提交范围：

```bash
git add <本次修改的文件或目录>
git diff --cached --stat
git diff --cached --check
git diff --cached
git commit -m "类型: 说明本次变化"
```

`.gitignore` 排除 `.venv/`、`.runtimes/`、`.models/`、`.local-data/`、`.cache/`、本机验收产物、前端依赖与构建产物等。不要使用强制添加将环境、模型权重、真实数据库或凭据纳入版本控制。历史协议 fixture、依赖锁和精简验收报告有明确用途，应继续跟踪。

## 远程同步与恢复

需要远程备份时，先确认目标仓库及访问权限，再配置 remote、推送分支并核对结果。当前没有 remote，不能声称已完成远程同步。

查看旧版本可以使用 `git log --oneline` 和 `git show <提交>`；需要恢复历史代码时先保留当前未提交工作，再选择目标文件或新分支。不要通过清空工作区、清理未跟踪文件或重写历史来代替正常提交。Git 不保存被忽略的环境、权重和数据库，它们需要独立的备份安排。
