# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 35f145d3dc66bb4b568e53c596ee652fb8785c03

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-14 | 重要 | 代码核对 | `local_platform/cluster_execution/store.py:31` `AttemptStore.__init__` | 只有 SQLite 后端会创建数据目录。PostgreSQL 模式下数据根是全新路径时，`ClusterExternalModels` 的 `mkdir(exist_ok=True)`（不带 `parents`）先失败，应用无法启动；后果为推断。 | `14d27f89..f2ff431c` |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-66 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/garbage.py:20` `retire_diagnostic`（039e7f87） | 已校验的失败诊断现在只能由运维逐个审阅后，用 `retire-diagnostic` 按确切版本退役，没有自动期限；有配额的项目仍可能被累积的失败诊断占满，新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-76 | 重要 | 代码核对 | `local_platform/cluster_execution/executor.py:453` `_observe_for_callback` | Kubernetes API 瞬时失败时调用 `self.store.expire_pod_observation(...)`，但只有 PostgreSQL 版 `ledger/attempt_store.py` 定义了它，默认的 `AttemptStore` 没有。非 PostgreSQL 后端上，worker 的 start/heartbeat 回调遇到 API 503 或断连时抛 AttributeError，返回 500，而不是可重试的 ClusterUnavailable。 | `1d66e247..039e7f87` |
| R-92 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:70` | 除 `interpreter_missing` 外，所有 `available: false` 的导出结果都会在 300 s 后过期，包括镜像本身检查失败（退出码 1）这类确定性结果。对不可变镜像来说，打开导出对话框时会每 5 分钟启动一个得出同样结论的 Kubernetes Job。 | `cfaff13c..a35b5869` |
| R-118 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:138` `_read_export` | 只有 403 经 `_storage_denial` 分类，其他原始 ClientError（NoSuchBucket 404、400 InvalidArgument、301 PermanentRedirect）和未映射的 BotoCoreError（NoCredentialsError 等）仍被重新抛出。控制面丢失 S3 凭据或桶被改名时，导出选项接口每次都返回 500。此问题在本范围之前已存在。 | `a9e77ee9..35f145d3` |
| R-124 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:101` | `_read_export` 对尝试被取代或封存结果已退役的检查返回 `replaceable=True`，但重新排队仍要求已过期或显式刷新：一个 30 s 前成功、随后失效的检查，在剩余约 270 s 内导出对话框一直显示“已失效”、LeRobot 不可用；`max_age=None` 时永不刷新，与“可自动替换”的说明不符。 | `a9e77ee9..35f145d3` |

## 迁移恢复、观测与原生挂载

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-77 | 重要 | 代码核对 | `local_platform/migration/artifacts.py:119`、`local_platform/cluster_execution/artifact_store/garbage.py:56` | `retire_diagnostic` 返回的 `upload_id` 是数据库 uuid 值（psycopg 返回 `uuid.UUID`），CLI 直接 `json.dumps` 时抛 TypeError：运维拿不到需要核对的 manifest 摘要；带 `--manifest-sha256` 时 DISCARDED 已提交，命令却以 traceback 结束。 | `1d66e247..039e7f87` |
| R-125 | 次要 | 推断 | `local_platform/migration/reverse.py:172` | 反向迁移只复制旧库 SQLite 快照里存在的表，本范围之前的快照没有 `qualification_requests`，PostgreSQL 中的资格请求回执会被静默丢弃。回退后用同一 Idempotency-Key 重试，会创建新的登记而不是重放原结果；应像“新的已填充领域”那样拒绝反向迁移。 | `a9e77ee9..35f145d3` |

## Benchmark 资源浏览与场景组合

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-25 | 重要 | 代码核对 | `apps/web/src/features/resources/benchmark-visuals.ts:287,308` | 用 `[meshdir, file].join('/')` 拼路径，`meshdir="meshes/"` 时得到 `meshes//x.stl`（WHATWG URL 保留空路径段）；后端用 `normpath`，两边对不上，MJCF 预览报“模型依赖缺失”。 | `5d2e7feb..14d27f89` |

## 生成目录、运行列表与采集

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-41 | 重要 | 推断 | `local_platform/runs/robocasa_evidence.py:184` | 判断文件是否已稳定，拿的是写入方时钟产生的 mtime/ctime 和本机时钟比较。共享卷服务器时钟落后超过 2 s 时，正在收尾的文件会被当成已稳定，同一时间刻度内同尺寸的原地改写就会被缓存住。 | `8eb8fe87..5d2e7feb` |
| R-50 | 次要 | 推断 | `local_platform/robocasa_execution/observations.py:41` | 在时限之后才首次成功的回合，轨迹里没有成功点，录像文件名却是 success。 | `8eb8fe87..5d2e7feb` |
| R-117 | 重要 | 代码核对 | `local_platform/generation_control/cluster_catalog.py:144` | 展示目录扫描时某配方的验收证据读取遇到 S3 短暂故障（VersionReadUnavailable），该配方被记为 `available: false` 后扫描照常成功；`DurableCatalogDisplay` 把这份降级目录以 ready、无错误、新的 `checked_at` 保存，并按未变的证据索引键写入磁盘。展示读取只在显式刷新时重扫，S3 恢复后该配方仍显示不可用（跨控制面重启也一样），直到有人点刷新。 | `a9e77ee9..35f145d3` |

## 数据集导入导出、资产检查与身份

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |

## 模型资格、镜像构建与资源评测

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-79 | 重要 | 推断 | `config/kubernetes/images/install_native.py:160` | `--install-sources` 在 `python3.10 -m venv` 创建的环境里执行 `pip install --editable --no-build-isolation`，该环境只有 ensurepip 自带的 setuptools 65.5，LIBERO 锁文件也没有 `wheel` 或更新的 setuptools，可编辑安装很可能报 `invalid command 'bdist_wheel'`，LIBERO 原生镜像构建中止；需真实构建确认。 | `1d66e247..039e7f87` |
| R-119 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:585` `completed_handle` | 恢复发布时把重建的完整 frozen request 与尝试的 `request_sha256` 比较，其中包含 profile 摘要不覆盖、Worker 停止后也无关的 `configuration.callback_url`。模型在 publishing 状态等待期间控制面换了回调地址，恢复时抛 AttemptFenced，已通过资格的模型被标为 REJECTED/BLOCKED，需要重新登记并再跑一次 GPU 资格。 | `a9e77ee9..35f145d3` |
| R-120 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:742` | `native_manifests.get` 外层把所有 ValueError 转成 AttemptFenced，其中包括 `runner.verify` 抛出的 ReplicaCacheStateError（ValueError 子类）；某个副本的本地缓存故障会让下载历史原生 manifest 返回 409“模型资格与当前登记不一致”，而其他副本正常。 | `a9e77ee9..35f145d3` |
| R-121 | 次要 | 推断 | `local_platform/app/model_api.py:95` | 工作站部署（没有 `cluster_execution`）下，RoboTwin/RoboCasa/预训练模型登记接口接受 Idempotency-Key 却直接忽略。首次请求已完成后客户端用同一个键重试超时的 POST，会创建第二条登记，与接口和指南描述的重放语义不符；应明确拒绝该请求头或在本地路径实现重放。 | `a9e77ee9..35f145d3` |
| R-122 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:449` `submit()` | 幂等回执在停止标志、`_profile()`、`require_model_vram` 和 VLA 算法授权检查之后才查询，这些检查抛的 ValueError 没有处理。管理员移除某算法授权后，带键重试得到 500（非终态），客户端会一直重试，而指南承诺的是 409 + `Idempotency-Status: terminal`。 | `a9e77ee9..35f145d3` |
| R-123 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:625` | publishing 状态的恢复在 worker 内每秒重试一次完整的 `runner.verify` 和发布，没有退避和上限。长时间 S3 故障时每个已完成的资格占住一个调度 worker，占满 `remote_dispatch_limit` 后新提交的资格无法调度，S3 也会每秒收到每个模型一次完整校验。 | `a9e77ee9..35f145d3` |
| R-126 | 次要 | 推断 | `local_platform/app/model_api.py:28,48` | 两个 validate 路由按 `idempotency_key is None` 分支调用 `submit()`，只为兼容不接受该参数的调用方；而所有实际实现都已接受 `idempotency_key=None`。这属于 AGENTS.md 禁止的“为假设风险添加兼容层”，应直接传参并更新测试替身。 | `a9e77ee9..35f145d3` |
