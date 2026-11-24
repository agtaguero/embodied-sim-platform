# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: a9e77ee991eb80c4bb76eee47b21e9150eb4c6fa

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-14 | 重要 | 代码核对 | `local_platform/cluster_execution/store.py:31` `AttemptStore.__init__` | 只有 SQLite 后端会创建数据目录。PostgreSQL 模式下数据根是全新路径时，`ClusterExternalModels` 的 `mkdir(exist_ok=True)`（不带 `parents`）先失败，应用无法启动；后果为推断。 | `14d27f89..f2ff431c` |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-66 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/garbage.py:20` `retire_diagnostic`（039e7f87） | 已校验的失败诊断现在只能由运维逐个审阅后，用 `retire-diagnostic` 按确切版本退役，没有自动期限；有配额的项目仍可能被累积的失败诊断占满，新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-76 | 重要 | 代码核对 | `local_platform/cluster_execution/executor.py:453` `_observe_for_callback` | Kubernetes API 瞬时失败时调用 `self.store.expire_pod_observation(...)`，但只有 PostgreSQL 版 `ledger/attempt_store.py` 定义了它，默认的 `AttemptStore` 没有。非 PostgreSQL 后端上，worker 的 start/heartbeat 回调遇到 API 503 或断连时抛 AttributeError，返回 500，而不是可重试的 ClusterUnavailable。 | `1d66e247..039e7f87` |
| R-92 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:70` | 除 `interpreter_missing` 外，所有 `available: false` 的导出结果都会在 300 s 后过期，包括镜像本身检查失败（退出码 1）这类确定性结果。对不可变镜像来说，打开导出对话框时会每 5 分钟启动一个得出同样结论的 Kubernetes Job。 | `cfaff13c..a35b5869` |
| R-110 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:112` `observe()` | 新的读取错误分类只覆盖“过期后刷新”那次读取；未过期（300 s 内）发布的最终 `_result()` 仍会抛 AttemptFenced（尝试已取消或被取代）、原始 botocore 403 或 VersionReadUnavailable，导出选项接口返回 500，而不是可读的原因。此问题在本范围之前已存在。 | `b23797b9..a9e77ee9` |
| R-111 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:89` | VersionReadUnavailable 是 OSError，重读过期的导出能力发布时遇到 S3 短暂故障，会被当作“没有已验证能力”而启动新的 Kubernetes 检查 Job；这与本范围给 `native_checks` 加的“存储故障不得选出新 Worker”规则相悖，故障期间每轮都浪费一个 CPU 槽位。 | `b23797b9..a9e77ee9` |
| R-112 | 次要 | 推断 | `local_platform/cluster_execution/native_checks.py:106` `select()` | SUCCEEDED 检查的完整校验（`handle.wait`、`runner.verify`、从 S3 下载并固定封存输出）现在在 `target_lock` 内执行，持有 advisory 锁和一个空闲事务。S3 变慢时，同一计划、模型和镜像的预览会排队串行等待，每个还占着一个处于事务中的 Postgres 连接。 | `b23797b9..a9e77ee9` |
| R-115 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:19` `_object_access_denied` | 把所有 HTTP 403 都当作项目权限问题并停止重新检查；而 RequestTimeTooSkewed、签名过期、归档版本的 InvalidObjectState 等也返回 403。例如控制面时钟漂移时，导出对话框会一直显示“请核对项目读取权限”，时钟修好后也不会自动刷新。 | `b23797b9..a9e77ee9` |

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

## 数据集导入导出、资产检查与身份

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-113 | 次要 | 推断 | `local_platform/identity/gateway.py:538` | 转发开始后的所有 `httpx.HTTPError` 都被当作“结果待确认”的写，包括能证明请求根本没送达上游的 ConnectError、ConnectTimeout、PoolTimeout。上游 Pod 重启期间的每个 POST 都会留下只有 102 的审计记录，并告诉用户不要重提，运维还得逐条核对。 | `b23797b9..a9e77ee9` |
| R-114 | 次要 | 推断 | `local_platform/identity/gateway.py:533` | 上游对写请求返回 3xx 时，重定向检查对非 GET 抛 HTTPException(502)，而 `forwarding_write` 分支返回不带 `upstream_status` 的“待确认”响应且不记录最终状态；上游给出的明确结果被当成丢失的响应，审计里只剩 102。 | `b23797b9..a9e77ee9` |

## 模型资格、镜像构建与资源评测

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-79 | 重要 | 推断 | `config/kubernetes/images/install_native.py:160` | `--install-sources` 在 `python3.10 -m venv` 创建的环境里执行 `pip install --editable --no-build-isolation`，该环境只有 ensurepip 自带的 setuptools 65.5，LIBERO 锁文件也没有 `wheel` 或更新的 setuptools，可编辑安装很可能报 `invalid command 'bdist_wheel'`，LIBERO 原生镜像构建中止；需真实构建确认。 | `1d66e247..039e7f87` |
| R-108 | 重要 | 代码核对 | `local_platform/models/cluster_qualification.py:673` `model()` | `model()` 遇到 VersionReadUnavailable 直接重新抛出，而 `ModelControl.list()` 对每个 RoboTwin/RoboCasa 模型都调用它；任一模型的资格证明在 S3 短暂故障时读不到，整个 `/api/models` 返回 503，连不读 S3 的 VLA 模型也看不到。`generation/native_validation.py:121` 同样重新抛出，`cluster_catalog._load` 逐配方调用它，整个生成目录也会失败。准入路径应保留重新抛出，列表/展示路径应按条目降级。 | `b23797b9..a9e77ee9` |
| R-109 | 重要 | 代码核对 | `local_platform/models/cluster_qualification.py:585` `execute()` | 发布资格时捕获所有异常，并把模型保存为 REJECTED（VLA）或 BLOCKED，包括复制 manifest 或资格证明时 S3 短暂故障产生的 VersionReadUnavailable。资格 Worker 实际已通过，用户却得重新登记模型。此问题在本范围之前已存在。 | `b23797b9..a9e77ee9` |
| R-116 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:637` `retained_native_manifest` | 缓存命中时直接返回字节，不再调用 `runner.verify`，不再确认资格尝试的封存版本仍可解析、与发布一致且可读。版本被退役或修复后，已缓存的副本继续返回旧内容（200），其他副本返回 409/503，下载结果取决于由哪个副本响应。 | `b23797b9..a9e77ee9` |
