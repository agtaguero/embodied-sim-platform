# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: c640c23e644dfa34536b94aeaa228ecff29bc046

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-14 | 重要 | 代码核对 | `local_platform/cluster_execution/store.py:31` `AttemptStore.__init__` | 只有 SQLite 后端会创建数据目录。PostgreSQL 模式下数据根是全新路径时，`ClusterExternalModels` 的 `mkdir(exist_ok=True)`（不带 `parents`）先失败，应用无法启动；后果为推断。 | `14d27f89..f2ff431c` |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-66 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/garbage.py:20` `retire_diagnostic`（039e7f87） | 已校验的失败诊断现在只能由运维逐个审阅后，用 `retire-diagnostic` 按确切版本退役，没有自动期限；有配额的项目仍可能被累积的失败诊断占满，新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-76 | 重要 | 代码核对 | `local_platform/cluster_execution/executor.py:453` `_observe_for_callback` | Kubernetes API 瞬时失败时调用 `self.store.expire_pod_observation(...)`，但只有 PostgreSQL 版 `ledger/attempt_store.py` 定义了它，默认的 `AttemptStore` 没有。非 PostgreSQL 后端上，worker 的 start/heartbeat 回调遇到 API 503 或断连时抛 AttributeError，返回 500，而不是可重试的 ClusterUnavailable。 | `1d66e247..039e7f87` |
| R-92 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:70` | 除 `interpreter_missing` 外，所有 `available: false` 的导出结果都会在 300 s 后过期，包括镜像本身检查失败（退出码 1）这类确定性结果。对不可变镜像来说，打开导出对话框时会每 5 分钟启动一个得出同样结论的 Kubernetes Job。 | `cfaff13c..a35b5869` |
| R-118 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:31` `_storage_denial`（c640c23e） | 已映射凭据错误和 NoSuchBucket、PermanentRedirect、InvalidArgument 等错误码，但其余非 403 的 ClientError（如代码只为 `404` 的 HEAD、400 AuthorizationHeaderMalformed/InvalidRequest）和其他 BotoCoreError（如 ParamValidationError）仍被重新抛出。S3 区域或凭据头配置错误时，导出选项接口每次都返回 500。此问题在本范围之前已存在。 | `a9e77ee9..35f145d3` |
| R-127 | 重要 | 代码核对 | `local_platform/cluster_execution/display_probes.py:109` `observe()` | 重新排队条件加了 `or error`：只要 `_read_export` 返回可替换的错误，即使结果仍新鲜也立即替换，且没有退避、也不记录同一原因已替换过。若镜像返回的 `lerobot_v3` 缺少布尔 `available`（镜像与控制面版本不一致），或封存输出读为 NoSuchKey，每次完成的检查都会在下一次导出选项轮询时再启动一个 Kubernetes Job，只要有人开着对话框就不停；此前最多每 300 s 一次。 | `35f145d3..c640c23e` |
| R-129 | 重要 | 代码核对 | `local_platform/worker_resources.py:146` `_resume_publications` | 逐条处理到期的延期发布时没有按条目捕获异常，出错的条目不会被移除；`_dispatch` 新增的 `except Exception: ...; continue` 又让每轮都跳过派发。SQLite 后端集群上，某个延期模型的 `still_current()` 一旦持续抛错（如所有权不再匹配的 409），调度器每秒记录一次“无法恢复发布”，新排队的资格永远不会启动。`_dispatch_durable` 里的 `retry_claim` 同样缺少隔离。 | `35f145d3..c640c23e` |

## 迁移恢复、观测与原生挂载

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-77 | 重要 | 代码核对 | `local_platform/migration/artifacts.py:119`、`local_platform/cluster_execution/artifact_store/garbage.py:56` | `retire_diagnostic` 返回的 `upload_id` 是数据库 uuid 值（psycopg 返回 `uuid.UUID`），CLI 直接 `json.dumps` 时抛 TypeError：运维拿不到需要核对的 manifest 摘要；带 `--manifest-sha256` 时 DISCARDED 已提交，命令却以 traceback 结束。 | `1d66e247..039e7f87` |

## Benchmark 资源浏览与场景组合

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-25 | 重要 | 代码核对 | `apps/web/src/features/resources/benchmark-visuals.ts:287,308` | 用 `[meshdir, file].join('/')` 拼路径，`meshdir="meshes/"` 时得到 `meshes//x.stl`（WHATWG URL 保留空路径段）；后端用 `normpath`，两边对不上，MJCF 预览报“模型依赖缺失”。 | `5d2e7feb..14d27f89` |

## 生成目录、运行列表与采集

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-41 | 重要 | 推断 | `local_platform/runs/robocasa_evidence.py:184` | 判断文件是否已稳定，拿的是写入方时钟产生的 mtime/ctime 和本机时钟比较。共享卷服务器时钟落后超过 2 s 时，正在收尾的文件会被当成已稳定，同一时间刻度内同尺寸的原地改写就会被缓存住。 | `8eb8fe87..5d2e7feb` |
| R-50 | 次要 | 推断 | `local_platform/robocasa_execution/observations.py:41` | 在时限之后才首次成功的回合，轨迹里没有成功点，录像文件名却是 success。 | `8eb8fe87..5d2e7feb` |
| R-128 | 重要 | 推断 | `local_platform/generation_control/display.py:909` `read()` | 只要有配方的证据处于 `temporarily_unavailable`，普通目录读取每个 TTL（60 s）就自动全量重扫；`_missing_proofs` 只在成功投影后清零，扫描失败后仍继续重试。对没有 `immutable_input_identity` 的 profile，每次重试都会启动新的 `generation.catalog` Job；不可变镜像上次目录任务失败时也会每次重新排队。S3 故障期间每个 API 副本每分钟启动一个注定失败的 Job，打破了“普通读取不重扫”的约定。 | `35f145d3..c640c23e` |
| R-134 | 次要 | 推断 | `local_platform/generation_control/display.py:990` `_refresh` | 缺少证据时提前返回，没有清除 `_storage_error`，也丢弃了 `reused_at`；上一次扫描写盘失败（如磁盘满）的存储错误会和 EVIDENCE_UNAVAILABLE 一起继续显示，尽管这次有意没有写盘。 | `35f145d3..c640c23e` |

## 数据集导入导出、资产检查与身份

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |

## 模型资格、镜像构建与资源评测

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-79 | 重要 | 推断 | `config/kubernetes/images/install_native.py:160` | `--install-sources` 在 `python3.10 -m venv` 创建的环境里执行 `pip install --editable --no-build-isolation`，该环境只有 ensurepip 自带的 setuptools 65.5，LIBERO 锁文件也没有 `wheel` 或更新的 setuptools，可编辑安装很可能报 `invalid command 'bdist_wheel'`，LIBERO 原生镜像构建中止；需真实构建确认。 | `1d66e247..039e7f87` |
| R-126 | 次要 | 推断 | `local_platform/app/model_api.py:24` `submit_qualification`（c640c23e） | 按 `idempotency_key is None` 区分调用参数的兼容分支只是移进了 `submit_qualification`；所有实际的 `submit()` 都已接受 `idempotency_key=None`，这个分支只为测试替身保留，属于 AGENTS.md 禁止的“为假设风险添加兼容层”。 | `a9e77ee9..35f145d3` |
| R-130 | 重要 | 推断 | `local_platform/models/cluster_qualification.py:621` `execute()` | 发布期间只有 VersionReadUnavailable 被延期处理；`runner.verify`/`copy_file` 抛出的 ReplicaCacheStateError（缓存索引不安全或无效）仍被外层 `except Exception` 当作终态失败，已通过的资格被保存为 BLOCKED，用户需要重新登记并重跑 GPU 资格。本范围已为 manifest 下载识别该错误，但发布路径没有。此问题在本范围之前已存在。 | `35f145d3..c640c23e` |
| R-131 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:535` `submit()` | “恢复的模型登记不止一条”“已在其他 profile 上有待处理的资格”等冲突仍抛普通 ValueError，到客户端是 500；新的 `submit_qualification` 只把 QualificationProfileError 映射为 422。例如恢复模型在 profile A 上 VALIDATING 时管理员切换到 profile B，客户端会无限重试。此问题在本范围之前已存在。 | `35f145d3..c640c23e` |
| R-132 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:471` | profile 或授权检查失败时，带键重试得到 409 + `Idempotency-Status: terminal`；但恢复配置后同一个键会重放原登记（测试也如此断言）。遵循 terminal 的客户端会放弃一个实际可恢复的请求；回执查询也在回执事务之外，并发的原请求在途时会得到 422。 | `35f145d3..c640c23e` |
| R-133 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:650` | `control.dispatch_pool` 为 None 时的线程内 `control.stop.wait(delay)` 重试仍保留，而所有生产 control 都会在 `start()` 中设置调度池，这条路径只有测试能走到，并保留了本范围想去掉的“等待时占用调度名额”行为，违反 AGENTS.md 关于清理无真实支持场景回退的要求。 | `35f145d3..c640c23e` |
