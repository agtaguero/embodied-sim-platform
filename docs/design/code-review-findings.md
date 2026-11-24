# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: a35b586911749ce67a261308f24c213d5268c48b

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-14 | 重要 | 代码核对 | `local_platform/cluster_execution/store.py:31` `AttemptStore.__init__` | 只有 SQLite 后端会创建数据目录。PostgreSQL 模式下数据根是全新路径时，`ClusterExternalModels` 的 `mkdir(exist_ok=True)`（不带 `parents`）先失败，应用无法启动；后果为推断。 | `14d27f89..f2ff431c` |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-66 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/garbage.py:20` `retire_diagnostic`（039e7f87） | 已校验的失败诊断现在只能由运维逐个审阅后，用 `retire-diagnostic` 按确切版本退役，没有自动期限；有配额的项目仍可能被累积的失败诊断占满，新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-76 | 重要 | 代码核对 | `local_platform/cluster_execution/executor.py:453` `_observe_for_callback` | Kubernetes API 瞬时失败时调用 `self.store.expire_pod_observation(...)`，但只有 PostgreSQL 版 `ledger/attempt_store.py` 定义了它，默认的 `AttemptStore` 没有。非 PostgreSQL 后端上，worker 的 start/heartbeat 回调遇到 API 503 或断连时抛 AttributeError，返回 500，而不是可重试的 ClusterUnavailable。 | `1d66e247..039e7f87` |
| R-90 | 重要 | 代码核对 | `local_platform/cluster_execution/native_checks.py:89` `select()` | 复用条件只排除 FAILED/CANCELLED/EXPIRED，RECOVERY_REQUIRED 和已请求取消（`desired_state` 不是 RUN）的检查仍会被复用，而 `verified()` 一定拒绝它们。同一计划、模型和镜像的同步预览、不带 `check_id` 的创建，以及带新幂等键的异步检查，都会被挂到这条注定失败的记录上，一直返回 409“原生校验已失败或取消”。 | `cfaff13c..a35b5869` |
| R-92 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:70` | 除 `interpreter_missing` 外，所有 `available: false` 的导出结果都会在 300 s 后过期，包括镜像本身检查失败（退出码 1）这类确定性结果。对不可变镜像来说，打开导出对话框时会每 5 分钟启动一个得出同样结论的 Kubernetes Job。 | `cfaff13c..a35b5869` |
| R-93 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:67` | 刷新过期负面结果前先调用 `_result()` 读取旧结果；如果旧发布已无法校验（调用不一致或 S3 读取失败），`observe()` 在重新排队前就抛错，导出选项接口一直报错，也永远不会启动新的检查。 | `cfaff13c..a35b5869` |
| R-95 | 次要 | 推断 | `local_platform/native/execution_service.py:144` `check_request` | 只把 ValueError/AttemptFenced 映射为 409；`NativeChecks.request()` 还可能因 spec 缺字段抛 KeyError，或读取 `files/preflight.json` 时抛 OSError，GET `/checks/{id}` 返回 500。 | `cfaff13c..a35b5869` |
| R-96 | 次要 | 推断 | `local_platform/cluster_execution/native_checks.py:103` | 输入相同的检查会跨用户、跨标签页合并到同一任务；工作台的“取消校验”按任务取消，一个用户取消会让另一个用户正在等待的检查和同步创建一起失败（409）。 | `cfaff13c..a35b5869` |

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
| R-88 | 重要 | 代码核对 | `local_platform/identity/gateway.py:427` | 每个 POST/PUT/DELETE/PATCH 在转发前就从目录连接池预留一个名额，并持有到上游响应结束（读超时 120 s），只为写审计；而同一个池（默认 4 个）还要服务所有用户的成员检查。4 个慢速写请求（如 16 MB 数据集导入）在途时，其他所有请求（包括页面加载和状态轮询）等待 2 s 后都返回 503“连接繁忙”。 | `cfaff13c..a35b5869` |
| R-89 | 重要 | 推断 | `local_platform/identity/gateway.py:452` | 审计改为在预留的原始连接上执行，跳过了借用时的健康检查和 OperationalError→DirectoryUnavailable 的转换。上游耗时较长、期间连接因故障切换或 keepalive 断开时，`record()` 抛出未捕获的 psycopg 错误：上游已提交的写请求返回 500，httpx 流式响应也未关闭。 | `cfaff13c..a35b5869` |
| R-91 | 次要 | 推断 | `local_platform/identity/gateway.py:257` `active_directory` | 成员检查和审计事务没有 statement/lock timeout（只有复用探测设了 2 s）；`domain_authority ... FOR SHARE` 遇到维护或迁移持有的排他锁时无限等待并占着名额，几个这样的请求就会让网关全部返回 503。此问题在本范围之前已存在，写请求预留名额后更易触发。 | `cfaff13c..a35b5869` |
| R-94 | 次要 | 推断 | `local_platform/generation/exports.py:43` | 检查解释器是否存在由 `is_file()` 改成 `stat()` 加 `except FileNotFoundError`，范围变窄：路径中有普通文件（ENOTDIR）、符号链接环（ELOOP）或 `bin/python` 是目录时，探针任务直接失败，而不是稳定地报告“未安装”，并会每 300 s 重新排队。 | `cfaff13c..a35b5869` |

## 模型资格、镜像构建与资源评测

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-79 | 重要 | 推断 | `config/kubernetes/images/install_native.py:160` | `--install-sources` 在 `python3.10 -m venv` 创建的环境里执行 `pip install --editable --no-build-isolation`，该环境只有 ensurepip 自带的 setuptools 65.5，LIBERO 锁文件也没有 `wheel` 或更新的 setuptools，可编辑安装很可能报 `invalid command 'bdist_wheel'`，LIBERO 原生镜像构建中止；需真实构建确认。 | `1d66e247..039e7f87` |
| R-83 | 重要 | 代码核对 | `local_platform/app/model_api.py:76` `model_artifact`（a35b5869） | VLA 模型已改为从当前一轮资格目录读取，但条件写死了 `cluster_model_kind == "vla"`。RoboTwin/RoboCasa 等恢复的集群模型重新获得资格（第二轮起文件在 `qualifications/<attempt>/`）后，仍读根目录的第一轮 manifest，下载时摘要不符，返回 409。 | `039e7f87..cfaff13c` |
