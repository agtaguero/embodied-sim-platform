# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 90785a2889231179beb3ce71bd504bfd1b77fa90

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-14 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:31` `AttemptStore.__init__`（90785a28 复核代码未变） | 只有 SQLite 后端会创建数据目录；PostgreSQL 模式下 `ClusterExternalModels`（`local_platform/model_entry/cluster.py:251`）用不带 `parents` 的 `mkdir(exist_ok=True)` 创建子目录。数据根是全新路径时应用无法启动；Kubernetes 部署的数据根通常是已挂载卷，主要影响本地或新实例的 PostgreSQL 模式。 | `14d27f89..f2ff431c` |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-66 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/garbage.py:20` `retire_diagnostic`（039e7f87） | 已校验的失败诊断现在只能由运维逐个审阅后，用 `retire-diagnostic` 按确切版本退役，没有自动期限；有配额的项目仍可能被累积的失败诊断占满，新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-92 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:70` | 除 `interpreter_missing` 外，所有 `available: false` 的导出结果都会在 300 s 后过期，包括镜像本身检查失败（退出码 1）这类确定性结果。对不可变镜像来说，打开导出对话框时会每 5 分钟启动一个得出同样结论的 Kubernetes Job。 | `cfaff13c..a35b5869` |
| R-140 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:35` `_storage_denial` | S3 兼容存储或代理对已删除版本返回无正文的 404（错误码只为 `404`）时，被映射成不可替换的配置错误；`storage.chunks` 只把 NoSuchKey/NoSuchVersion/NotFound 视为缺失，导出路径又从不传 `refresh=True`，导出对话框会一直显示“未确认该版本是否可读”，不会自动修复。 | `c640c23e..38bc4330` |
| R-148 | 重要 | 代码核对 | `local_platform/cluster_execution/display_probes.py:117` `observe()` | `immediate_repair = failure == "retired" or ...` 让“已退役”失败（NoSuchKey/NoSuchVersion、带删除标记的 405 或 AttemptFenced）对修复任务也立即替换，不再受修复冷却约束。若存储生命周期规则或前缀配置错误让每个新封存结果都读成 NoSuchKey，只要有人开着导出对话框，就会一个接一个地创建 Kubernetes Job，R-127 的无限替换问题重新出现。 | `38bc4330..90785a28` |

## 生成目录、运行列表与采集

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-41 | 重要 | 推断 | `local_platform/runs/robocasa_evidence.py:184` | 判断文件是否已稳定，拿的是写入方时钟产生的 mtime/ctime 和本机时钟比较。共享卷服务器时钟落后超过 2 s 时，正在收尾的文件会被当成已稳定，同一时间刻度内同尺寸的原地改写就会被缓存住。 | `8eb8fe87..5d2e7feb` |
| R-50 | 次要 | 推断 | `local_platform/robocasa_execution/observations.py:41` | 在时限之后才首次成功的回合，轨迹里没有成功点，录像文件名却是 success。 | `8eb8fe87..5d2e7feb` |
| R-144 | 重要 | 代码核对 | `apps/web/src/features/generation/generation-catalog.ts:64` | 带有暂不可用证据的显式刷新永远不会被判定为完成：服务端在 `_missing_proofs > 0` 时返回 `checked_at: null`，并以新 revision、state `error` 发布，第 64–65 行的两个完成条件都不成立。约 12 次轮询（约 24 s）后，界面仍显示旧目录并提示“暂未读到刷新结果，仍显示上次检查”，而新的部分目录其实已可用。 | `38bc4330..90785a28` |
| R-145 | 重要 | 代码核对 | `apps/web/src/features/generation/generation-catalog.ts:65` | “刷新失败”出口 `status.state === 'error' && revision === waiting.revision` 没有检查 `status.refreshing`；后端开始新的强制刷新时不清除 `_explicit_refresh_error`，正在刷新的副本仍报 error、revision 不变。第二次刷新时等待在一次轮询后就结束，之后落到另一副本的旧快照被当作最终结果显示，正是这次修改想避免的跨副本问题。 | `38bc4330..90785a28` |
| R-149 | 次要 | 推断 | `local_platform/generation_control/display.py:923` | 开始新的强制刷新时只清除 `_error`，不清除 `_explicit_refresh_error`；新扫描期间每次快照都带着上一次失败的消息和 `refreshing: true` 报 error，界面在新检查进行中显示旧失败，也会触发 R-145 的错误完成判断。 | `38bc4330..90785a28` |

## 数据集导入导出、资产检查与身份

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-146 | 重要 | 代码核对 | `local_platform/identity/gateway.py:591` `admit_import_trial` | 单次导入试用的名额在 `http.send` 之前就提交占用，且没有释放路径。上游 Pod 重启导致请求根本未送出（ConnectError 等）、准入回复丢失，或上游以 4xx/422 拒绝 ZIP 时，之后每次重试都被当作 replay：读回状态 URL 得到 404，再返回“结果待确认”的 503。15 分钟试用期结束时一次导入也没完成，名额已经用掉。 | `38bc4330..90785a28` |
| R-147 | 重要 | 推断 | `local_platform/identity/gateway.py:595` | 名额被占用后，界面无法回到原导入：409“请使用原文件和回执”既不带回执编号也不带 Location；`DataImportPanel.select()`（`DataImportPanel.tsx:98`）重选同一文件时会重置 `submissionKey`，该键只存在 ref 中，刷新页面即丢失，面板也忽略 503 待确认响应里的 Location。用户再也看不到实际已被接受的那次导入的状态或数据集。 | `38bc4330..90785a28` |
| R-150 | 次要 | 推断 | `local_platform/identity/gateway.py:678` | 已准入或重放的试用上传遇到 httpx 传输错误时，直接返回“待确认”响应而不记录终态审计；普通写路径会为连接失败记录 503。这类请求只留下 102 的 `trial-dataset-import` 记录，运维按指南核对“102 和终态”时无法区分进行中和已失败的请求。 | `38bc4330..90785a28` |

## 模型资格、镜像构建与资源评测

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-79 | 重要 | 推断 | `config/kubernetes/images/install_native.py:160` | `--install-sources` 在 `python3.10 -m venv` 创建的环境里执行 `pip install --editable --no-build-isolation`，该环境只有 ensurepip 自带的 setuptools 65.5，LIBERO 锁文件也没有 `wheel` 或更新的 setuptools，可编辑安装很可能报 `invalid command 'bdist_wheel'`，LIBERO 原生镜像构建中止；需真实构建确认。 | `1d66e247..039e7f87` |
| R-132 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:471` | profile 或授权检查失败时，带键重试得到 409 + `Idempotency-Status: terminal`；但恢复配置后同一个键会重放原登记（测试也如此断言）。遵循 terminal 的客户端会放弃一个实际可恢复的请求；回执查询也在回执事务之外，并发的原请求在途时会得到 422。 | `35f145d3..c640c23e` |
| R-133 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:650` | `control.dispatch_pool` 为 None 时的线程内 `control.stop.wait(delay)` 重试仍保留，而所有生产 control 都会在 `start()` 中设置调度池，这条路径只有测试能走到，并保留了本范围想去掉的“等待时占用调度名额”行为，违反 AGENTS.md 关于清理无真实支持场景回退的要求。 | `35f145d3..c640c23e` |
