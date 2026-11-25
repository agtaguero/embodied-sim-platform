# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 38bc43304501ea38caea1fbed89043f30776d28c

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-14 | 重要 | 代码核对 | `local_platform/cluster_execution/store.py:31` `AttemptStore.__init__` | 只有 SQLite 后端会创建数据目录。PostgreSQL 模式下数据根是全新路径时，`ClusterExternalModels` 的 `mkdir(exist_ok=True)`（不带 `parents`）先失败，应用无法启动；后果为推断。 | `14d27f89..f2ff431c` |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-66 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/garbage.py:20` `retire_diagnostic`（039e7f87） | 已校验的失败诊断现在只能由运维逐个审阅后，用 `retire-diagnostic` 按确切版本退役，没有自动期限；有配额的项目仍可能被累积的失败诊断占满，新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-76 | 重要 | 代码核对 | `local_platform/cluster_execution/executor.py:453` `_observe_for_callback` | Kubernetes API 瞬时失败时调用 `self.store.expire_pod_observation(...)`，但只有 PostgreSQL 版 `ledger/attempt_store.py` 定义了它，默认的 `AttemptStore` 没有。非 PostgreSQL 后端上，worker 的 start/heartbeat 回调遇到 API 503 或断连时抛 AttributeError，返回 500，而不是可重试的 ClusterUnavailable。 | `1d66e247..039e7f87` |
| R-92 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:70` | 除 `interpreter_missing` 外，所有 `available: false` 的导出结果都会在 300 s 后过期，包括镜像本身检查失败（退出码 1）这类确定性结果。对不可变镜像来说，打开导出对话框时会每 5 分钟启动一个得出同样结论的 Kubernetes Job。 | `cfaff13c..a35b5869` |
| R-136 | 重要 | 代码核对 | `local_platform/cluster_execution/display_probes.py:117` `observe()` | `immediate_repair = error and not repair_task` 按 `repair-` 来源标记判断，只说明任务是怎么创建的，而不是它自身的失败是否已修复过。由修复创建、已成功产出有效结果的检查，其结果之后被退役或取代时，不会立即替换，要等满 `max_age`（`max_age=None` 时永远不替换），导出对话框期间一直显示“已失效”，相当于 R-124 在修复任务上重新出现。 | `c640c23e..38bc4330` |
| R-137 | 重要 | 代码核对 | `local_platform/worker_resources.py:149` `_resume_publications` | 按条目隔离后，`still_current()` 永久失败（如 `_owned()` 抛出的 404/409）的延期发布不会被删除，而是每次都按 `_RECHECK_SECONDS` 重新排期，还丢掉了原来最长 60 s 的退避。进程存活期间每秒记录一条完整 traceback，`self.deferred` 永不为空，调度器也不会空闲。 | `c640c23e..38bc4330` |
| R-139 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:105` | 新增的 `or repair_task` 让已过期的修复任务也读取封存结果；读取遇到 OSError、403 或 ReplicaCacheStateError 时 `replaceable=False`，压制了普通过期任务不读取就会进行的刷新。在缓存损坏或 S3 返回 503 的副本上，可变镜像的导出检查每次轮询都报读取错误，永远不重新排队。 | `c640c23e..38bc4330` |
| R-140 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:35` `_storage_denial` | S3 兼容存储或代理对已删除版本返回无正文的 404（错误码只为 `404`）时，被映射成不可替换的配置错误；`storage.chunks` 只把 NoSuchKey/NoSuchVersion/NotFound 视为缺失，导出路径又从不传 `refresh=True`，导出对话框会一直显示“未确认该版本是否可读”，不会自动修复。 | `c640c23e..38bc4330` |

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
| R-135 | 重要 | 代码核对 | `local_platform/generation_control/cluster_catalog.py:209` `reread_evidence` | 每个 TTL 的重试都走 `reread_evidence`；部分目录的来源尝试被取消（handle 被栅栏隔离）或 `_partial_handles` 已被覆盖时，它抛 AttemptFenced（“Missing source attempt”或 `assert_current` 失败）。`_refresh` 保留部分结果和 `_missing_proofs`，同一次重读每 60 s 失败一次，永不回退到可复用新发布探针的 `read_display(refresh=False)`；S3 恢复后配方仍不可用，目录一直显示英文错误，直到有人点刷新。 | `c640c23e..38bc4330` |
| R-142 | 次要 | 推断 | `local_platform/generation_control/display.py:967` | 用户显式刷新的全量扫描失败后，下一次自动重读旧的部分扫描证据若成功，会清除 `_error`，并以旧的 `checked_at` 标记为 ready，掩盖了用户那次失败的刷新。 | `c640c23e..38bc4330` |

## 数据集导入导出、资产检查与身份

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |

## 模型资格、镜像构建与资源评测

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-79 | 重要 | 推断 | `config/kubernetes/images/install_native.py:160` | `--install-sources` 在 `python3.10 -m venv` 创建的环境里执行 `pip install --editable --no-build-isolation`，该环境只有 ensurepip 自带的 setuptools 65.5，LIBERO 锁文件也没有 `wheel` 或更新的 setuptools，可编辑安装很可能报 `invalid command 'bdist_wheel'`，LIBERO 原生镜像构建中止；需真实构建确认。 | `1d66e247..039e7f87` |
| R-126 | 次要 | 推断 | `local_platform/app/model_api.py:24` `submit_qualification`（c640c23e） | 按 `idempotency_key is None` 区分调用参数的兼容分支只是移进了 `submit_qualification`；所有实际的 `submit()` 都已接受 `idempotency_key=None`，这个分支只为测试替身保留，属于 AGENTS.md 禁止的“为假设风险添加兼容层”。 | `a9e77ee9..35f145d3` |
| R-132 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:471` | profile 或授权检查失败时，带键重试得到 409 + `Idempotency-Status: terminal`；但恢复配置后同一个键会重放原登记（测试也如此断言）。遵循 terminal 的客户端会放弃一个实际可恢复的请求；回执查询也在回执事务之外，并发的原请求在途时会得到 422。 | `35f145d3..c640c23e` |
| R-133 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:650` | `control.dispatch_pool` 为 None 时的线程内 `control.stop.wait(delay)` 重试仍保留，而所有生产 control 都会在 `start()` 中设置调度池，这条路径只有测试能走到，并保留了本范围想去掉的“等待时占用调度名额”行为，违反 AGENTS.md 关于清理无真实支持场景回退的要求。 | `35f145d3..c640c23e` |
| R-138 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:540` `submit()` | validate 请求匹配到 READY 的恢复登记、但其资格记录已无法校验（如迁移后不一致）时，`verify_qualification` 抛 AttemptFenced；`submit_qualification` 只映射 QualificationRegistrationConflict（409）和 QualificationProfileError（422），于是每次都返回 500，客户端会无限重试一个不可能成功的请求。此问题在本范围之前已存在。 | `c640c23e..38bc4330` |
| R-141 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:627` `execute()` | 发布完成后的所有 ReplicaCacheStateError 都被延期，包括 `pin_revision` 无法修复的结构性故障（`.entries` 是符号链接、缓存预留与不可变版本不一致等）。单节点 SQLite 部署上，资格会每 60 s 重试一次、永远停在 VALIDATING/publishing，唯一的信号是“资格结果已封存，待可安全读取后继续发布”，没有上限，也没有可供运维处理的失败。 | `c640c23e..38bc4330` |
| R-143 | 次要 | 推断 | `docs/guides/kubernetes-execution.md:115` | 运维指南没有随本范围更新：恢复登记冲突现在返回不带 `Idempotency-Status` 的 409，副本缓存故障（不只是对象存储故障）也会让资格停在 publishing。按指南实现的客户端无法区分新的非终态 409 和文档里的终态 409。 | `c640c23e..38bc4330` |
