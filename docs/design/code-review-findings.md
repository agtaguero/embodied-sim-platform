# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 25c15c1f4d831c032d4b1f360983c21ed8f24804

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-01 | 重要 | 代码核对 | `local_platform/cluster_execution/runner.py:316` `begin()` | 恢复已入队子任务时用 `expected != spec` 比较；`profile.snapshot()` 中 `command`/`handlers` 是 tuple，库中 spec 是 list，v2 profile 永远不相等。编排器故障切换后，这类业务调用抛 AttemptFenced 失败，而不是接管已有子任务。 | `f2ff431c..37dfd3a4` |
| R-02 | 重要 | 代码核对 | `local_platform/persistence/access.py:106` `grant_controller_role` | 没有授予 `business_slots(text,integer,boolean)` 和 `expire_domain_business_source(uuid)` 的 EXECUTE，两者都对 PUBLIC 收回了权限。控制器在 `business_queue.py` 直接调用前者；已授权的 `expire_business_source` 不是 SECURITY DEFINER，又会转调后者。拆分部署下多子任务预留、批量领取和队列过期都报 InsufficientPrivilege。 | `f2ff431c..37dfd3a4` |
| R-03 | 重要 | 代码核对 | `local_platform/app/orchestrator.py:156,171` `recover()`/`run()` | 接管要求所有尝试都协调成功。任一尝试持续失败（如 PriorityClass 或节点标签变化导致 ClusterUnavailable）或处于退避时，新主节点永远停在恢复循环，领域控制器、watch 和新任务准入都不启动。 | `f2ff431c..37dfd3a4` |
| R-04 | 重要 | 代码核对 | `local_platform/cluster_execution/service.py:78-91` `reconcile_once` | 队列维护、截止时间执行和新任务准入在同一个 try 里，任一行维护出错就跳过后两步：租约和运行截止时间不再执行，也不再绑定排队任务。 | `f2ff431c..37dfd3a4` |
| R-05 | 重要 | 代码核对 | `local_platform/cluster_execution/ledger/attempt_store.py:225` `cancel()` | 结果已提交（SUCCEEDED）时，`tasks.cancel` 抛 `RESULT_ALREADY_COMMITTED`。崩溃恢复路径（采集 `_recover`、外部验收 start/cancel、`close`）调用 `executor.cancel` 会中止服务启动；SQLite 版对已结束的尝试不报错。 | `14d27f89..f2ff431c` |
| R-06 | 重要 | 代码核对 | `local_platform/cluster_execution/ledger/postgres_attempts.py:53` | 启动时只建立一个 psycopg 连接，没有断线检测、重连或连接池。数据库重启或主备切换后，所有回调和 reconcile 持续报 OperationalError，直到进程重启。 | `14d27f89..f2ff431c` |
| R-07 | 重要 | 代码核对 | `local_platform/generation/cluster_capture.py:289` | 采集数据集最终发布仍用进程内的 `store.lock`，没有用 `handle.ownership_guard()`。多个控制器共享 PostgreSQL 时，另一会话提交的取消可能落在 `assert_current()` 与 rename 之间，已取消任务的数据集仍被发布。 | `14d27f89..f2ff431c` |
| R-08 | 重要 | 推断 | `local_platform/cluster_execution/executor.py:466` `_observe_for_callback` | `_validate_placement` 的瞬时 ClusterUnavailable 被记成“Pod 当前不可用”，`start_worker` 随即返回不可重试的 403，健康的 worker 被永久拒绝。 | `f2ff431c..37dfd3a4` |
| R-09 | 重要 | 代码核对 | `local_platform/cluster_execution/executor.py:542` `reconcile()` | 已提交的尝试总是先调用 `get_job()`，再看 `cleanup_complete`。Kubernetes API 整体不可用时，即使账本已记录回收，前台 `wait()` 也会因传输错误失败。 | `14d27f89..f2ff431c` |
| R-10 | 重要 | 代码核对 | `local_platform/cluster_execution/artifact_store/repository.py:158` `open_upload` | 同一 (actor, key) 的旧上传会话不论状态和是否过期都直接返回，而 key 由内容派生。一次中断或超过 `upload_seconds` 的上传之后，相同内容的提交、重试和资源 blob 上传永远报 `UPLOAD_CLOSED_OR_EXPIRED`。 | `f2ff431c..37dfd3a4` |
| R-11 | 重要 | 推断 | `local_platform/app/public_dispatch.py:67` `wait` | 任务一进入 RECOVERY_REQUIRED 就报错，但停止原因是 `STOP_AFTER_COMPLETE`/`FINALIZE_DEADLINE` 时这个状态是暂时的，编排器之后仍会提交结果。同步请求（如数据集下载）报失败，任务却以 SUCCEEDED 结束。 | `f2ff431c..37dfd3a4` |
| R-12 | 重要 | 代码核对 | `local_platform/persistence/migrations/010_controller_leases.sql:18` | 每次加栅栏的写入都对租约行持有 FOR SHARE 直到事务结束；续租需要 FOR UPDATE，超时为半个租期（约 7.5 s）。长事务会导致续租超时、任期被撤销和不必要的主备切换。 | `f2ff431c..37dfd3a4` |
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
| R-52 | 重要 | 代码核对 | `local_platform/cluster_execution/artifact_store/cache.py:41` `limits()` | 对象缓存的容量取 min（临时存储上限, cacheSize），Helm 默认两者都是整个 Pod 的 4Gi，高水位为其 85%；同一卷和同一 Pod 预算里的 `/state/platform`、`/state/home`、`/tmp` 等占用不计入，空闲空间读的又是节点文件系统。缓存涨到约 3.4Gi 时，整个 Pod 超过 4Gi，被 kubelet 驱逐。 | `37dfd3a4..25c15c1f` |
| R-53 | 重要 | 代码核对 | `local_platform/cluster_execution/artifact_store/cache.py:103` `release_space` | 声明大小超过缓存高水位的 revision 每次都报 ENOSPC，准入时也不比较 profile 的输出预算与缓存容量。这类尝试跑完后在每轮 `awaiting_publication` 都校验失败，直到超过收尾截止时间，GPU 时间白白耗掉。 | `37dfd3a4..25c15c1f` |
| R-54 | 重要 | 代码核对 | `local_platform/persistence/controller_lease.py:88` `_authority_open` / `local_platform/migration/reverse.py:27` `freeze_target` | 竞选和续租在 statement_timeout（默认约 7.5 s）下对 `domain_authority` 加 FOR SHARE；`freeze_target` 先持有该行的 FOR UPDATE 扫描排空表，最后才检查在线租约。被拒绝的冻结操作也会阻塞主节点续租直至超时，导致任期被撤销；备节点 `campaign()` 抛 QueryCanceled 使进程退出。 | `37dfd3a4..25c15c1f` |
| R-55 | 次要 | 推断 | `local_platform/cluster_execution/runner.py:63` `VerifiedRemoteResult` | 没有任何地方调用 `close()`，类也不是上下文管理器；缓存 pin 只在对象被垃圾回收时释放。被闭包、traceback 或引用环留住时，revision 一直被占用，后续大校验报 ENOSPC。 | `37dfd3a4..25c15c1f` |
| R-56 | 次要 | 推断 | `local_platform/cluster_execution/artifact_store/cache.py:100` `release_space` | 下载中条目按完整预留大小计入 pending，而已写入 staging 的字节又已从实际空闲空间里扣掉，同一份占用被算了两次。接近容量时并发下载会误报 ENOSPC。 | `37dfd3a4..25c15c1f` |
| R-57 | 次要 | 推断 | `local_platform/cluster_execution/artifact_store/cache.py:82` `adopt_existing` | 缓存根目录下任何不符合 `<uuid>@<正整数>` 的非点开头条目（如独立卷上的 `lost+found`）都会让每次 pin 抛 ValueError，该副本上所有对象校验都失败。 | `37dfd3a4..25c15c1f` |
| R-58 | 次要 | 推断 | `local_platform/cluster_execution/artifact_store/cache.py:62` | 崩溃留下的 `.new-*`、旧版本留下的 `.materialize-*` 临时目录不会被清理，也不计入水位，长期占用有上限的缓存卷。 | `37dfd3a4..25c15c1f` |

## 迁移恢复、观测与原生挂载

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-59 | 重要 | 复现 | `local_platform/app/split_api.py:104` `mount_request_metrics` | 新增的 API `/metrics` 受 TrustedHostMiddleware 约束（只允许 localhost 和配置的 `allowedHosts`）。Prometheus 按 Pod IP 抓取时 Host 是 `<podIP>:8080`，返回 400，API 没有请求指标；改抓 Service 主机名又会把多副本计数混在一起。 | `37dfd3a4..25c15c1f` |
| R-60 | 重要 | 代码核对 | `local_platform/migration/postgres_backup.py:111` `check_catalogue` | 仍接受 v1 恢复点，但 v1 报告没有 `object_revisions`；而且检查发生在 `pg_restore` 之后（第 200 行先恢复，第 226 行才检查）。有上传对象的实例用 v1 恢复点恢复时，空目标库已被写入后才报“未覆盖全部冻结对象版本”。 | `37dfd3a4..25c15c1f` |
| R-61 | 重要 | 代码核对 | `local_platform/migration/object_recovery.py:43` `verify_versions` | 未显式传对象存储凭据时，回退使用 `SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE`，运维 shell 里它通常指向生产源桶。restore/resume 会拿错误的存储核对版本并激活恢复库，之后下载和重新物化都会失败。 | `37dfd3a4..25c15c1f` |
| R-62 | 次要 | 复现 | `local_platform/app/orchestrator_metrics.py:17`、`local_platform/app/api_metrics.py:67` | 指标值用 `:g` 格式化，只保留 6 位有效数字：字节类 gauge 变成 `3.65072e+09`；累计值超过 1e6 后（如响应耗时总和）只能以 10 s 为步长增长，rate 查询结果失真。 | `37dfd3a4..25c15c1f` |
| R-63 | 次要 | 推断 | `local_platform/native/model_mount.py:9` `frozen_model_root` | 判断从 `if not location` 改成了 `if location is None`：`SIM_PLATFORM_FROZEN_MODEL_ROOT=""` 现在直接报错，而不是视为未挂载；ManiSkill 的 BOOTSTRAP shell 仍把空值当作未设置，两边行为不一致。 | `37dfd3a4..25c15c1f` |

## Benchmark 资源浏览与场景组合

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-23 | 重要 | 代码核对 | `local_platform/benchmark_resources/service.py:132` `previews()` | 只按 benchmark 和 task 过滤，把这个任务的模型评测、批量和协议运行都当作“预览”列出；“取消预览”（`BenchmarkResourceBrowser.tsx:237`）会取消正在进行的模型评测，评测期间预览按钮也一直不可用。 | `5d2e7feb..14d27f89` |
| R-24 | 重要 | 代码核对 | `local_platform/benchmark_resources/workflow_api.py:23,30` | `xml_document` 抛出的 `ParseError`（属于 SyntaxError）没有被捕获，模型 XML 写坏时 reference-plan 和 references 返回 500 而不是 422。 | `5d2e7feb..14d27f89` |
| R-25 | 重要 | 代码核对 | `apps/web/src/features/resources/benchmark-visuals.ts:287,308` | 用 `[meshdir, file].join('/')` 拼路径，`meshdir="meshes/"` 时得到 `meshes//x.stl`（WHATWG URL 保留空路径段）；后端用 `normpath`，两边对不上，MJCF 预览报“模型依赖缺失”。 | `5d2e7feb..14d27f89` |
| R-26 | 重要 | 推断 | `local_platform/benchmark_resources/workflow.py:80` `_save` | 内容摘要作资源 id；这个 id 下已有版本、但没有一个内容相同时返回 409。资产编辑出新版本并删除原版本后，再引用同一资产（包括共享的 goal 和地面支撑件）会一直失败。 | `5d2e7feb..14d27f89` |
| R-27 | 重要 | 代码核对 | `local_platform/benchmark_resources/files.py:118` | OBJ/MTL 按严格 UTF-8 解码，并对每行执行 `shlex.split`。遇到非 UTF-8 字节、名字里有单引号或反斜杠路径，整个依赖打包和引用检查都失败；大 OBJ 每次请求还要好几秒。 | `5d2e7feb..14d27f89` |
| R-28 | 重要 | 代码核对 | `local_platform/benchmark_resources/workflow.py:45` `_prepare` | 引用进 MuJoCo 场景时用的是默认的 `obj_materials=True`，OBJ 材质成了必需文件；`_robot()` 则特意传了 False。缺 `.mtl` 或贴图格式不受支持时，引用检查返回 422，而原生场景其实能正常加载。 | `5d2e7feb..14d27f89` |
| R-29 | 重要 | 代码核对 | `local_platform/benchmark_resources/service.py:32` `catalog()` | 目录重建（每个根目录最多扫 25 万个文件、20 s）在全局 RLock 内执行；缓存过期时，所有 benchmark 的列表、详情和文件请求都要等它。 | `5d2e7feb..14d27f89` |
| R-30 | 重要 | 代码核对 | `local_platform/benchmark_resources/workflow.py:39` | `panda_root` 只做了 `.absolute()` 没有 `.resolve()`。目录是符号链接时，计划检查显示机器人可用，但 `read_file` 用 `O_NOFOLLOW` 打开会报 ELOOP，创建失败。 | `5d2e7feb..14d27f89` |
| R-31 | 重要 | 代码核对 | `local_platform/benchmark_resources/files.py:120` | MTL 只收集 `map_*` 和 `mtllib` 指向的文件，`bump`/`norm`/`disp` 贴图没有打包，three.js 加载到它们时整个预览失败。 | `5d2e7feb..14d27f89` |
| R-32 | 重要 | 代码核对 | `local_platform/benchmark_resources/files.py:112` | `.dae` 也走 `xml_document` 的 4 MiB 上限，引用超过 4 MiB COLLADA 网格的 URDF 无法预览或引用。 | `5d2e7feb..14d27f89` |
| R-33 | 重要 | 代码核对 | `local_platform/benchmark_resources/catalog.py:106` | 只有前 512 字节内出现 `<mujoco` 的 `.xml` 才被收录；开头注释较长的合法 MJCF 会无提示地从目录里消失。 | `5d2e7feb..14d27f89` |
| R-34 | 次要 | 推断 | `apps/web/src/features/resources/BenchmarkReferencePanel.tsx:66` | 打开资产详情就立即请求 reference-plan，要把整个依赖读两遍并算哈希（最多 2×128 MiB）。 | `5d2e7feb..14d27f89` |
| R-35 | 次要 | 推断 | `local_platform/benchmark_resources/workflow.py:135` | 引用记录里的上游版本号统一取代码 revision；RoboDojo 资产应取 `asset_revision`，SimplerEnv 应取 `native_revision`。 | `5d2e7feb..14d27f89` |
| R-36 | 次要 | 推断 | `apps/web/src/features/resources/benchmark-visuals.ts:81` | 读取模型文件用的是裸 `fetch` 而不是 `fetchApi`：401 时不会弹出登录，409 时看不到服务端的说明。 | `5d2e7feb..14d27f89` |
| R-37 | 次要 | 推断 | `local_platform/benchmark_resources/workflow.py:165` | 默认名取文件名，RoboCasa/objaverse 对象都叫 `model`，生成的场景和任务无法区分；目录里已有更合适的 `item['name']`。 | `5d2e7feb..14d27f89` |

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
