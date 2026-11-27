# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: eb9c581e635b1c4adf5c32a31690d81ce09ce872

2026-11-27 全工程审查的七项问题已关闭，复现与回归结果见[修复验收](../validation/platform-review-fixes-20261128.md)。

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-66 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/garbage.py:20` `retire_diagnostic`（039e7f87） | 已校验的失败诊断现在只能由运维逐个审阅后，用 `retire-diagnostic` 按确切版本退役，没有自动期限；有配额的项目仍可能被累积的失败诊断占满，新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-92 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:70` | 除 `interpreter_missing` 外，所有 `available: false` 的导出结果都会在 300 s 后过期，包括镜像本身检查失败（退出码 1）这类确定性结果。对不可变镜像来说，打开导出对话框时会每 5 分钟启动一个得出同样结论的 Kubernetes Job。 | `cfaff13c..a35b5869` |
| R-140 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:35` `_storage_denial` | S3 兼容存储或代理对已删除版本返回无正文的 404（错误码只为 `404`）时，被映射成不可替换的配置错误；`storage.chunks` 只把 NoSuchKey/NoSuchVersion/NotFound 视为缺失，导出路径又从不传 `refresh=True`，导出对话框会一直显示“未确认该版本是否可读”，不会自动修复。 | `c640c23e..38bc4330` |
| R-158 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:118` `observe()` | 限制重复修复后，`repair-retired-` 检查再次被退役时，`observe()` 返回 `refreshing: false` 的终态错误且不排队新任务；DatasetOperations 只在 `check.refreshing` 为真时轮询，导出对话框停在“已失效”、LeRobot 导出不可用，只有用户 300 s 后重新打开导出区域才会替换。 | `90785a28..1671a28b` |
| R-159 | 次要 | 推断 | `local_platform/model_entry/cluster.py:252` `ClusterExternalModels` | `mkdir(parents=True, exist_ok=True, mode=0o700)` 的 0o700 只作用于最末一级 `cluster-external-models`，缺失的上级目录（包括 store 目录）按 umask 默认（通常 0o755）创建；PostgreSQL 模式下数据根由这里首次创建时，同机其他用户可以列出其下的适配器和模型目录。 | `90785a28..1671a28b` |

## 生成目录、运行列表与采集

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-41 | 重要 | 推断 | `local_platform/runs/robocasa_evidence.py:184` | 判断文件是否已稳定，拿的是写入方时钟产生的 mtime/ctime 和本机时钟比较。共享卷服务器时钟落后超过 2 s 时，正在收尾的文件会被当成已稳定，同一时间刻度内同尺寸的原地改写就会被缓存住。 | `8eb8fe87..5d2e7feb` |
| R-50 | 次要 | 推断 | `local_platform/robocasa_execution/observations.py:41` | 在时限之后才首次成功的回合，轨迹里没有成功点，录像文件名却是 success。 | `8eb8fe87..5d2e7feb` |
| R-153 | 次要 | 推断 | `local_platform/generation_control/display.py:804` `_reset` | 显式刷新进行中目录上下文发生变化时，`_reset()` 直接把 `_explicit_refresh` 置为 None，回执没有终态；轮询通常先于扫描线程看到新键，“目录配置正在变化”的失败路径很少执行。前端的 `waiting.receiptId` 再也匹配不上，约 24 s 后显示“暂未读到刷新结果”，而不是及时提示失败。 | `90785a28..1671a28b` |
| R-154 | 次要 | 推断 | `apps/web/src/features/generation/NativeValidationWorkbench.tsx:162` | 显式刷新以 partial 结束后，回执保持 partial、`checked_at` 为 null；之后 TTL 重读证据若抛存储错误（`_error` 变为如“S3 timeout”），页面仍按 partial 显示：去掉“目录读取失败：”前缀，也隐藏“当前显示历史快照”。`GenerationCenter.tsx:945` 同样如此，并仍提示“部分配方验收证据暂不可读”。 | `90785a28..1671a28b` |
| R-155 | 次要 | 推断 | `apps/web/src/features/generation/GenerationCenter.tsx:945` | partial 判断（`refreshReceipt?.outcome === 'partial' && !checkedAt`）缺少 NativeValidationWorkbench 已有的 `!catalog.error` 条件；上次刷新以 partial 结束后轮询请求本身失败（如 `Failed to fetch`）时，向导显示的错误没有“配方检查失败：”前缀。 | `90785a28..1671a28b` |

## 数据集导入导出、资产检查与身份

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-152 | 次要 | 推断 | `local_platform/identity/gateway.py:712` | 本范围只为试用上传补了传输错误的 503 终态审计；普通写请求转发后遇到 HTTPException（如“项目上游身份待复核”）或非连接类 httpx 错误（ReadTimeout、RemoteProtocolError）时，仍直接返回“待确认”响应而不调用 `record()`，`workbench_access_events` 只有 102 记录，运维无法区分进行中和已失败。此问题在本范围之前已存在。 | `90785a28..1671a28b` |
| R-160 | 次要 | 推断 | `apps/web/src/features/data/DataImportPanel.tsx:67` | 试用范围 effect 把 `trialScope` 停在 checking，依赖 `navigateWorkspace(..., import_id)` 继续；导航被 `allowNavigation()` 拒绝（如未保存草稿提示）时什么也不会发生，`canChooseFile` 和 `canReadAgain` 都为假，面板一直显示“正在核对本次试用的导入回执…”，没有文件选择也没有重新读取按钮。`upload()` 里的回执导航也一样。 | `90785a28..1671a28b` |
| R-161 | 次要 | 推断 | `apps/web/src/features/auth/AccessGate.tsx:21` `isWorkspaceHash` | 要求 hash 同时带 section 和已知 view，`#/data`、`#/overview` 这类只有 section 的合法路由会被拒绝、保存的路由被丢弃；会话过期后重新登录，用户回到首页而不是原工作区。 | `90785a28..1671a28b` |
| R-173 | 次要 | 推断 | `apps/web/src/shared/WorkbenchErrorBoundary.tsx:12` | `failed` 状态从不重置，React.lazy 又缓存了失败的 import promise；令牌模式下懒加载分块失败、重新输入令牌后 AccessGate 重新挂载子树，同一个懒加载组件再次抛错，用户又看到“当前页面未能加载”，只能手动刷新。边界也没有 `componentDidCatch`，失败时没有诊断信息。 | `1671a28b..cf018941` |
| R-182 | 次要 | 推断 | `apps/web/src/features/data/TrainingExportDownload.tsx:185` | 在“已有导出编号”输入框里输入字符，也会清除为刚生成回执准备好、已校验 SHA 的下载（撤销对象 URL 并清除错误和交付提示），尽管它们与手动编号无关；用户准备好 7 MiB 的 ZIP 后误触输入框，保存链接和 SHA 就消失，只能重新读取回执。 | `cf018941..6e34a884` |
| R-190 | 重要 | 代码核对 | `local_platform/generation_control/service.py:1443` `import_archive` | 集群部署下，带 Idempotency-Key 的同步导入把由键派生的 `import_id` 直接用作远程 `RemoteWorkerRunner.run("dataset_import", import_id, ...)` 的运行 ID。首个远程尝试因 Pod 被驱逐、超时等暂时原因失败且未写回执时，同键重试要么挂回失败的旧任务再次失败，要么因每次重提的暂存包和摘要不同被 `tasks.accept` 拒绝（AttemptConflict→500）；换成修正后的 ZIP 又在 `publish_import` 报“远程导入属于不同输入字节”，这个键从此不可用。 | `6e34a884..eb9c581e` |
| R-195 | 次要 | 推断 | `local_platform/generation_control/records.py:43` `import_key` | PostgreSQL 下 `import_key` 在专用连接上为整个同步导入（worker 校验、远程排队和发布）保持一个打开的事务。设置了 `idle_in_transaction_session_timeout` 或连接中断时，会话在导入中途被终止、锁被释放，允许并发的重复导入，最后的提交又在数据集和回执已写入后失败返回 500。 | `6e34a884..eb9c581e` |
| R-198 | 次要 | 推断 | `local_platform/generation_control/records.py:46` | 本地存储下每个不同的同步导入 Idempotency-Key 都会留下一个永久的 `generation/keys/<sha>.lock` 文件，没有任何清理；Web 端每选一个文件就生成一个随机 UUID 键，目录随导入次数无限增长。 | `6e34a884..eb9c581e` |

## 评测比较与运行批次

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-191 | 重要 | 代码核对 | `local_platform/evaluation/comparison/reports.py:465` | PostgreSQL 模式下升级前的 `comparison-reports/` 目录从不清理（`_entries`/`_make_room` 只扫描 `.replica`）；对 `identity()` 判为不存在的任何报告 ID（包括已过期的）都会走旧版回退，在持有副本独占发布锁的情况下先 `files.hydrate` 下载最多 512 MiB 的保留文件，之后 `_open_unlocked` 才检查过期。新副本上打开一个超过 24 h 的旧报告链接，会在锁内下载整份报告、阻塞该副本所有比较读取，最后返回 410 并把文件留在所有配额之外。 | `6e34a884..eb9c581e` |
| R-192 | 次要 | 推断 | `local_platform/evaluation/comparison/reports.py:474` | 每次冷读取（以及每个等到独占锁的线程）都先调用 `self._entries(clean_staging=False)`，在 475 行的复查之前重新哈希本地缓存中的全部报告（最多 16 份、2 GiB），期间该副本其他读取全部阻塞；共享模式下 `create()` 也在独占锁内哈希全部本地条目却不使用结果。 | `6e34a884..eb9c581e` |
| R-193 | 次要 | 推断 | `local_platform/evaluation/comparison/reports.py:443` | 共享模式下快速路径只要 `_verified[report_id]` 摘要匹配且目录存在就直接使用；`_open_unlocked` 完整性检查失败抛 409 时 `_verified` 不更新，之后每次读取仍走快速路径。本地副本某个字节损坏后，该副本上这份报告的读取、分页和导出一直返回 409“报告缓存完整性校验失败”，直到进程重启，尽管 PostgreSQL 里有完好的副本。 | `6e34a884..eb9c581e` |
| R-194 | 次要 | 推断 | `local_platform/runs/batches.py:31` `snapshot` | 新的 PostgreSQL 批次投影用 `r.payload::jsonb` 转换整个运行负载；jsonb 不接受 `json.dumps` 为 NUL 字符写出的 `\u0000`。某个批次成员的错误文本（如子进程输出）含 NUL 时，`/api/batches` 和 `/api/batches/{id}` 返回 500“unsupported Unicode escape sequence”，最近 50 个批次的列表整体不可用；SQLite 工作站不受影响。 | `6e34a884..eb9c581e` |
| R-196 | 次要 | 推断 | `local_platform/evaluation/comparison/shared_reports.py:18` `identity()` | 每次报告读取都通过 `identity()` 新开一个 PostgreSQL 连接（慢路径三个），`Store.submission_lock` 和 `import_key` 也是每个带键请求一个，每次都重复连接和 `SET search_path`/`SET TIME ZONE`；翻阅 100 页报告就是 100 多次连接建立，PostgreSQL 短暂故障切换期间已缓存、已校验的本地报告也全部返回 500。 | `6e34a884..eb9c581e` |

## 迁移恢复

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-197 | 次要 | 推断 | `local_platform/migration/files.py:45` `walk_sources` | `os.walk(..., onerror=_walk_error)` 让文件根下任何不可读目录都中止整个迁移快照，且无法排除系统目录。`datasets/` 或 `runs/` 单独挂载为 ext4 卷时，root 拥有的 `lost+found` 会让 `capture()` 报 PermissionError，必须先删除或修改系统目录权限才能迁移。 | `6e34a884..eb9c581e` |

## 模型资格、镜像构建与资源评测

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-132 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:471` | profile 或授权检查失败时，带键重试得到 409 + `Idempotency-Status: terminal`；但恢复配置后同一个键会重放原登记（测试也如此断言）。遵循 terminal 的客户端会放弃一个实际可恢复的请求；回执查询也在回执事务之外，并发的原请求在途时会得到 422。 | `35f145d3..c640c23e` |
| R-133 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:650` | `control.dispatch_pool` 为 None 时的线程内 `control.stop.wait(delay)` 重试仍保留，而所有生产 control 都会在 `start()` 中设置调度池，这条路径只有测试能走到，并保留了本范围想去掉的“等待时占用调度名额”行为，违反 AGENTS.md 关于清理无真实支持场景回退的要求。 | `35f145d3..c640c23e` |
