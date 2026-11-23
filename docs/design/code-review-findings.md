# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 1d66e2475c9452927277b9cea2b82f6c36250a4c

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-07 | 重要 | 代码核对 | `local_platform/generation/cluster_capture.py:289` | 采集数据集最终发布仍用进程内的 `store.lock`，没有用 `handle.ownership_guard()`。多个控制器共享 PostgreSQL 时，另一会话提交的取消可能落在 `assert_current()` 与 rename 之间，已取消任务的数据集仍被发布。 | `14d27f89..f2ff431c` |
| R-08 | 重要 | 推断 | `local_platform/cluster_execution/executor.py:466` `_observe_for_callback` | `_validate_placement` 的瞬时 ClusterUnavailable 被记成“Pod 当前不可用”，`start_worker` 随即返回不可重试的 403，健康的 worker 被永久拒绝。 | `f2ff431c..37dfd3a4` |
| R-10 | 重要 | 代码核对 | `local_platform/cluster_execution/artifact_store/repository.py:158` `open_upload` | 同一 (actor, key) 的旧上传会话不论状态和是否过期都直接返回，而 key 由内容派生。一次中断或超过 `upload_seconds` 的上传之后，相同内容的提交、重试和资源 blob 上传永远报 `UPLOAD_CLOSED_OR_EXPIRED`。 | `f2ff431c..37dfd3a4` |
| R-13 | 重要 | 推断 | `apps/web/src/shared/api.ts:299` | 幂等键只在成功响应后清除，服务端（`capture_requests.py:82`）按键回放失败结果。采集创建失败（如 409 QUEUE_DEADLINE）后，同一标签页用相同参数重试，永远得到同一个错误。 | `f2ff431c..37dfd3a4` |
| R-14 | 重要 | 代码核对 | `local_platform/cluster_execution/store.py:31` `AttemptStore.__init__` | 只有 SQLite 后端会创建数据目录。PostgreSQL 模式下数据根是全新路径时，`ClusterExternalModels` 的 `mkdir(exist_ok=True)`（不带 `parents`）先失败，应用无法启动；后果为推断。 | `14d27f89..f2ff431c` |
| R-15 | 次要 | 代码核对 | `local_platform/cluster_execution/ledger/attempt_store.py:213` `request_cancel` | 返回的是 `tasks.cancel` 的 CANCELLING/revision n 回执，随后 `_cancel_attempt` 又把任务改成 CANCELLED/n+1；客户端拿回执里的 revision 继续操作会冲突。 | `14d27f89..f2ff431c` |
| R-16 | 次要 | 代码核对 | `local_platform/cluster_execution/ledger/attempt_store.py:47` `task_detail` | 纯读取也用 FOR UPDATE 行锁，`assert_current` 同样如此（包括采集每秒 10 次的 ready 轮询），会和心跳、取消争锁。 | `14d27f89..f2ff431c` |
| R-17 | 次要 | 代码核对 | `local_platform/cluster_execution/kubernetes.py:66` | 可延后处理的传输错误只认 `NetworkError`/`TimeoutException`；`RemoteProtocolError`、代理错误和 502/503/504 仍会让回收后的前台等待失败。 | `14d27f89..f2ff431c` |
| R-18 | 次要 | 代码核对 | `local_platform/cluster_execution/service.py` `reconcile_once` 中的 `prepare()` | 每个协调周期只绑定一个排队任务。已加 `SKIP LOCKED`，但吞吐问题仍在：大批量入队时，可能在有空闲容量的情况下排队超时。 | `14d27f89..f2ff431c` |
| R-19 | 次要 | 推断 | `local_platform/cluster_execution/kubernetes.py:174` `watch_managed` | `timeoutSeconds=5`，且每次流正常结束都重新全量 LIST，不从上次的 resourceVersion 续传，效果等于轮询，增加 API server 负载。 | `f2ff431c..37dfd3a4` |
| R-20 | 次要 | 推断 | `local_platform/app/public_dispatch.py:136` `serialize_domain_commands` | 每个带幂等键的 POST 都新开一个 PostgreSQL 连接（包括采集每 50 ms 一次的 step 和心跳），并在整个请求期间占用，最长 45–90 s。 | `f2ff431c..37dfd3a4` |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-22 | 次要 | 代码核对 | `scripts/dev/test_postgres.sh:11` | `test -x a && test -x b` 中前一个失败时，`set -e` 不会退出，前置检查等于没做。 | `14d27f89..f2ff431c` |
| R-55 | 次要 | 代码核对 | `local_platform/data_assets/published.py:154`（1d66e247） | `VerifiedRemoteResult` 已改为上下文管理器，编排器也会关闭它；但这里取得结果后从不关闭，缓存 pin 只在对象被垃圾回收时释放。被闭包、traceback 或引用环留住时，revision 一直被占用，后续大校验报 ENOSPC。 | `37dfd3a4..25c15c1f` |
| R-57 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/cache.py:113` `adopt_existing`（1d66e247） | `lost+found` 已跳过，但缓存根目录下的普通文件、符号链接，或不符合 `<uuid>/<正整数>` 的目录，仍会让每次 pin 抛 ValueError，该副本上所有对象校验失败；导入流程还会因此被判为永久失败（见 R-70）。 | `37dfd3a4..25c15c1f` |
| R-64 | 重要 | 代码核对 | `local_platform/cluster_execution/display_probes.py:59` `observe()` | 成功的显示检查超过 `max_age` 后，`start=True` 会重新排队一个探针并返回这个尚无结果的 QUEUED 任务，丢掉上次结果。采集选项 `max_age=60`，创建采集时也读同一目录：每分钟有一段时间所有配方都显示不可用，创建采集返回 409；导出选项同样会在 TTL 后把 LeRobot 显示为不可用，并且每次打开页面都启动新的 Kubernetes Job。 | `25c15c1f..1d66e247` |
| R-65 | 重要 | 代码核对 | `local_platform/app/public_dispatch.py:62` `wait` | FAILED 任务的结果带 `artifact_ref` 时，要等编排器记录已校验的诊断才返回。如果校验一直失败（结果文件不合规、S3 版本缺失、缓存出错），`awaiting_publication` 每轮重试，`timeout=None` 的等待方永远不返回，用户取消也无效。 | `25c15c1f..1d66e247` |
| R-66 | 重要 | 推断 | `local_platform/cluster_execution/artifact_store/garbage.py:51` | 已校验的失败诊断一直保留，从不丢弃，`release_project_upload` 只退还 DISCARDED 上传的额度。有配额的项目里，每次失败尝试的输出字节永久占用配额，对象存储无限增长，最终新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-67 | 重要 | 代码核对 | `local_platform/cluster_execution/ledger/postgres_attempts.py:103` `transaction` | 存储暂停和项目配额错误被转换成 `AdmissionPaused`/`UploadTooLarge`/`QueueFull`（RuntimeError 子类），而领域调用方外层的 `admission_errors()`（`business_queue.py:89`）只转换 psycopg.Error。磁盘低于停止水位或配额用尽时，提交生成任务或异步导入数据集返回 500，而不是 503/413/429。 | `25c15c1f..1d66e247` |
| R-68 | 重要 | 推断 | `local_platform/cluster_execution/artifact_store/cache.py:131` `adopt_existing` | 接管旧缓存条目时按实际分配块数加 7 个块记录占用；稀疏文件或开了压缩的文件系统（btrfs/ZFS）上，这可能小于逻辑大小，`release_space` 扫描到它时抛 ValueError（不是 ENOSPC，不会回退到 SealedFiles），该副本之后所有远程结果校验都失败。 | `25c15c1f..1d66e247` |

## 迁移恢复、观测与原生挂载

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-63 | 次要 | 推断 | `local_platform/native/model_mount.py:9` `frozen_model_root` | 判断从 `if not location` 改成了 `if location is None`：`SIM_PLATFORM_FROZEN_MODEL_ROOT=""` 现在直接报错，而不是视为未挂载；ManiSkill 的 BOOTSTRAP shell 仍把空值当作未设置，两边行为不一致。 | `37dfd3a4..25c15c1f` |

## Benchmark 资源浏览与场景组合

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-24 | 重要 | 代码核对 | `local_platform/benchmark_resources/workflow_api.py:23,30` | `xml_document` 抛出的 `ParseError`（属于 SyntaxError）没有被捕获，模型 XML 写坏时 reference-plan 和 references 返回 500 而不是 422。 | `5d2e7feb..14d27f89` |
| R-25 | 重要 | 代码核对 | `apps/web/src/features/resources/benchmark-visuals.ts:287,308` | 用 `[meshdir, file].join('/')` 拼路径，`meshdir="meshes/"` 时得到 `meshes//x.stl`（WHATWG URL 保留空路径段）；后端用 `normpath`，两边对不上，MJCF 预览报“模型依赖缺失”。 | `5d2e7feb..14d27f89` |
| R-26 | 重要 | 推断 | `local_platform/benchmark_resources/workflow.py:80` `_save` | 内容摘要作资源 id；这个 id 下已有版本、但没有一个内容相同时返回 409。资产编辑出新版本并删除原版本后，再引用同一资产（包括共享的 goal 和地面支撑件）会一直失败。 | `5d2e7feb..14d27f89` |
| R-27 | 重要 | 代码核对 | `local_platform/benchmark_resources/files.py:118` | OBJ/MTL 按严格 UTF-8 解码，并对每行执行 `shlex.split`。遇到非 UTF-8 字节、名字里有单引号或反斜杠路径，整个依赖打包和引用检查都失败；大 OBJ 每次请求还要好几秒。 | `5d2e7feb..14d27f89` |
| R-28 | 重要 | 代码核对 | `local_platform/benchmark_resources/workflow.py:45` `_prepare` | 引用进 MuJoCo 场景时用的是默认的 `obj_materials=True`，OBJ 材质成了必需文件；`_robot()` 则特意传了 False。缺 `.mtl` 或贴图格式不受支持时，引用检查返回 422，而原生场景其实能正常加载。 | `5d2e7feb..14d27f89` |
| R-31 | 重要 | 代码核对 | `local_platform/benchmark_resources/files.py:120` | MTL 只收集 `map_*` 和 `mtllib` 指向的文件，`bump`/`norm`/`disp` 贴图没有打包，three.js 加载到它们时整个预览失败。 | `5d2e7feb..14d27f89` |
| R-32 | 重要 | 代码核对 | `local_platform/benchmark_resources/files.py:112` | `.dae` 也走 `xml_document` 的 4 MiB 上限，引用超过 4 MiB COLLADA 网格的 URDF 无法预览或引用。 | `5d2e7feb..14d27f89` |
| R-33 | 重要 | 代码核对 | `local_platform/benchmark_resources/catalog.py:106` | 只有前 512 字节内出现 `<mujoco` 的 `.xml` 才被收录；开头注释较长的合法 MJCF 会无提示地从目录里消失。 | `5d2e7feb..14d27f89` |
| R-35 | 次要 | 推断 | `local_platform/benchmark_resources/workflow.py:135` | 引用记录里的上游版本号统一取代码 revision；RoboDojo 资产应取 `asset_revision`，SimplerEnv 应取 `native_revision`。 | `5d2e7feb..14d27f89` |

## 生成目录、运行列表与采集

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-38 | 重要 | 复现 | `local_platform/runs/robocasa_evidence.py:187` | `_rollouts` 会跳过出现 OSError 的录像，残缺结果按“已稳定”的签名缓存后不再重扫。一次 EMFILE 之后，运行列表一直缺这个回合，直到进程重启或缓存条目被淘汰。 | `8eb8fe87..5d2e7feb` |
| R-39 | 重要 | 复现 | `local_platform/generation_control/display.py:903` | 显式刷新把 `self._pending` 原样传给 `_refresh`：有待扫描配方时只扫变化的那几条，基底快照仍是 cached，结果仍显示“历史快照”，用户要刷新两次。 | `8eb8fe87..5d2e7feb` |
| R-40 | 重要 | 代码核对 | `local_platform/runs/robocasa_evidence.py:179` | 签名遍历用普通路径和 `os.scandir`，会跟随符号链接，没有条目上限，而且在 `_native` 校验之前就执行。worker 把 `evals_1.5` 换成指向 `/` 的链接后，每次轮询都会把 `/` 往下三层逐个 lstat。 | `8eb8fe87..5d2e7feb` |
| R-41 | 重要 | 推断 | `local_platform/runs/robocasa_evidence.py:184` | 判断文件是否已稳定，拿的是写入方时钟产生的 mtime/ctime 和本机时钟比较。共享卷服务器时钟落后超过 2 s 时，正在收尾的文件会被当成已稳定，同一时间刻度内同尺寸的原地改写就会被缓存住。 | `8eb8fe87..5d2e7feb` |
| R-42 | 重要 | 推断 | `local_platform/runs/robocasa_evidence.py:163` | 在报 DT_UNKNOWN 的文件系统上，`entry.is_dir()` 可能抛 PermissionError；签名在 `_scan` 的 try 之外构建，列表接口会从返回空变成 HTTP 500。 | `8eb8fe87..5d2e7feb` |
| R-43 | 次要 | 复现 | `local_platform/generation_control/display.py:943` | 非 `CatalogProcessLoader` 的加载器总是全量扫描，却按部分扫描记成旧快照；生产环境用的是 `CatalogProcessLoader`，只影响测试或自定义加载器。 | `8eb8fe87..5d2e7feb` |
| R-44 | 次要 | 代码核对 | `local_platform/generation_control/service.py:48` `_official_ppo_horizon` | PPO profile 或注册信息缺失、损坏时，制定计划返回 500，而不是阻止计划并写明原因。 | `8eb8fe87..5d2e7feb` |
| R-45 | 次要 | 代码核对 | `local_platform/generation/capture.py:458` | 发布失败时恢复记录写入的是 worker 回执里的质量结果；如果失败原因恰恰是磁盘上的候选与回执不一致，这份质量会误导。 | `8eb8fe87..5d2e7feb` |
| R-46 | 次要 | 推断 | `local_platform/runs/robocasa_evidence.py:184` | 运行中的运行在文件刚写完的 2 s 内，每次轮询要先遍历签名、再全量扫描，比原来多一次遍历。 | `8eb8fe87..5d2e7feb` |
| R-47 | 次要 | 推断 | `tests/control_plane/test_robocasa_run_evidence.py:218` | 测试依赖执行速度：两次 `listed()` 必须在写入后 2 s 内完成，CI 机器一卡就可能失败。 | `8eb8fe87..5d2e7feb` |
| R-48 | 次要 | 推断 | `local_platform/generation_control/display.py:949` | 调用 `invalidate()` 后：证据没变化时目录显示 cached；证据有变化时部分扫描反而显示新鲜。 | `8eb8fe87..5d2e7feb` |
| R-49 | 次要 | 推断 | `local_platform/runs/robocasa_evidence.py:181` | 缓存键在运行 id 校验之前就算出来，id 里带 `..` 会让遍历落到运行目录之外；运行 id 由服务端生成，风险很低。 | `8eb8fe87..5d2e7feb` |
| R-50 | 次要 | 推断 | `local_platform/robocasa_execution/observations.py:41` | 在时限之后才首次成功的回合，轨迹里没有成功点，录像文件名却是 success。 | `8eb8fe87..5d2e7feb` |
| R-51 | 次要 | 代码核对 | `local_platform/generation_control/service.py:548` | 修复前已保存、`max_steps` 小于 PPO 时限的 READY 计划，提交时不会再检查，仍会让全部候选以 `step_budget` 失败；只影响升级前建好的计划。 | `8eb8fe87..5d2e7feb` |

## 数据集导入导出、资产检查与身份

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-69 | 重要 | 代码核对 | `local_platform/generation/exports.py:347` `dataset_export_options` | 新的导出能力探针只捕获 ValueError。队列满时的 HTTPException(429/503)、探针抛出的 QueueFull/AdmissionPaused/AttemptFenced，以及远程运行失败的 ClusterExecutionError 都会冒出去，整个导出选项接口失败，连不需要探针的 HDF5 导出也看不到；`Manager.inspect_display` 也只捕获 ValueError。 | `25c15c1f..1d66e247` |
| R-70 | 重要 | 代码核对 | `local_platform/generation_control/import_requests.py:156` `_publish` | 把 `runner.verify` 抛出的任何 ValueError/KeyError 都当作输入问题，永久判定导入失败；而本地缓存问题（如 R-57 的异常条目、缓存占用记录无效）同样抛 ValueError，合法的数据集导入因此被永久标记为 FAILED。 | `25c15c1f..1d66e247` |
| R-71 | 重要 | 代码核对 | `local_platform/asset_inspection/service.py:95` `_recover` | 集群模式下，恢复时跳过 `staging_directory_id` 与本副本不同的报告；这个 ID 存在 Pod 的 emptyDir 里，每个新 Pod 都不同。Pod 被替换时正在运行的检查会永远停在 running，同时占着版本 pin，资源版本因此无法删除，历史记录也不会被清理。 | `25c15c1f..1d66e247` |
| R-72 | 重要 | 推断 | `local_platform/asset_inspection/service.py:519` | 带 `request_id` 的异步检查报告被排除在每版本保留上限之外，`asset_inspection_requests` 行也从不删除。每次在界面上点“加载资产并检查 10 步物理”，都会永久留下一条报告和最多 16 MiB 的几何数据，数据库无限增长。 | `25c15c1f..1d66e247` |
| R-73 | 次要 | 推断 | `local_platform/identity/gateway.py:138` | 网关每个代理请求都新开两个 PostgreSQL 连接（`membership()` 和 `audit()` 各一个），一次页面加载就有几十个请求，增加延迟，并发用户多时可能耗尽 `max_connections`。 | `25c15c1f..1d66e247` |
| R-74 | 次要 | 推断 | `local_platform/persistence/migrations/012_invited_projects.sql:37` `resolve_workbench_invite` | 同一个人被撤销后用另一个邮箱重新邀请时，新邀请会绑定旧的 subject，违反 `UNIQUE(issuer,subject)`，`membership()` 抛错，该用户的每个请求都返回 500。 | `25c15c1f..1d66e247` |
| R-75 | 次要 | 复现 | `tests/control_plane/test_postgres_dataset_imports.py:14-18` | 夹具既从其他测试模块导入、又被用作同名参数，ruff 报 3 个 F811，`./scripts/dev/static_checks.sh` 因此在 main 上失败（文档链接和验收数据检查不受影响）。 | `25c15c1f..1d66e247` |
