# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: b23797b9c949efebafbbdb4bff5ac64a87fd44be

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-14 | 重要 | 代码核对 | `local_platform/cluster_execution/store.py:31` `AttemptStore.__init__` | 只有 SQLite 后端会创建数据目录。PostgreSQL 模式下数据根是全新路径时，`ClusterExternalModels` 的 `mkdir(exist_ok=True)`（不带 `parents`）先失败，应用无法启动；后果为推断。 | `14d27f89..f2ff431c` |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-66 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/garbage.py:20` `retire_diagnostic`（039e7f87） | 已校验的失败诊断现在只能由运维逐个审阅后，用 `retire-diagnostic` 按确切版本退役，没有自动期限；有配额的项目仍可能被累积的失败诊断占满，新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-76 | 重要 | 代码核对 | `local_platform/cluster_execution/executor.py:453` `_observe_for_callback` | Kubernetes API 瞬时失败时调用 `self.store.expire_pod_observation(...)`，但只有 PostgreSQL 版 `ledger/attempt_store.py` 定义了它，默认的 `AttemptStore` 没有。非 PostgreSQL 后端上，worker 的 start/heartbeat 回调遇到 API 503 或断连时抛 AttributeError，返回 500，而不是可重试的 ClusterUnavailable。 | `1d66e247..039e7f87` |
| R-92 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:70` | 除 `interpreter_missing` 外，所有 `available: false` 的导出结果都会在 300 s 后过期，包括镜像本身检查失败（退出码 1）这类确定性结果。对不可变镜像来说，打开导出对话框时会每 5 分钟启动一个得出同样结论的 Kubernetes Job。 | `cfaff13c..a35b5869` |
| R-93 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:74` `observe()`（b23797b9） | 刷新过期负面结果前读取旧结果时，现在只捕获 OSError/KeyError/ValueError；`_result()` 还可能抛 AttemptFenced（RuntimeError 子类），S3 403 等错误也会以原始 botocore ClientError 抛出。这些情况下 `observe()` 仍在重新排队前失败，导出选项接口持续 500，也不会启动新检查。 | `cfaff13c..a35b5869` |
| R-97 | 重要 | 代码核对 | `local_platform/cluster_execution/native_checks.py:23` `_eligible` | 只看状态和 `desired_state`，SUCCEEDED 但没有当前发布、或封存输出已无法校验的检查仍算可复用，`select()` 会把同输入的无键预览和新幂等键都挂到这条记录上；随后 `verified()` 抛 AttemptFenced/ValueError，同计划、模型和镜像的请求一直返回 409 或 500，与 R-90 是同一类问题。 | `a35b5869..b23797b9` |
| R-100 | 次要 | 推断 | `local_platform/cluster_execution/artifact_store/storage.py:135` | S3 的 5xx、429 和断连现在统一成普通 OSError，而部分调用方把 OSError 当作“缺失/无效”：`cluster_qualification.py:661` 会把 READY 模型标成需要重新获得资格的 BLOCKED，`generation/native_validation.py:120` 会当作没有记录返回 `{}`，短暂的存储故障因此被误报为状态变化。 | `a35b5869..b23797b9` |
| R-102 | 次要 | 推断 | `local_platform/cluster_execution/runner.py:159` `_file_chunks` | 新的 S3 错误映射只加在 `S3Versions.exact`，流式读取封存文件走的 `objects.chunks()` 仍抛原始 ClientError；同一种存储状态在上传、读回和流式下载中表现为不同异常。 | `a35b5869..b23797b9` |
| R-103 | 次要 | 推断 | `local_platform/cluster_execution/artifact_store/storage.py:132` | ClientError 只按 HTTP 状态分类：瞬时的 `RequestTimeout` 返回 400，被原样抛出而不是 OSError；指向删除标记的版本返回 405 MethodNotAllowed，不会被识别为版本缺失。 | `a35b5869..b23797b9` |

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
| R-94 | 次要 | 推断 | `local_platform/generation/exports.py:48` `reader_capabilities`（b23797b9） | ENOTDIR 和符号链接环已能识别为不可用，但符号链接环的结果没有 `probe_outcome`；不可变镜像里这个结论不会变，`display_probes` 却每 300 s 视为过期，打开导出对话框时会反复启动得出同样结论的 Kubernetes Job。 | `cfaff13c..a35b5869` |
| R-98 | 重要 | 代码核对 | `local_platform/identity/gateway.py:505` | 上游已执行写请求后，最终审计遇到 DirectoryMaintenance 时被有意重新抛出，丢弃上游响应和请求 ID，只返回“目录维护中，请稍后重试”的 503。维护结束后用户重新提交，会造成重复写入（如重复导入），审计表只有 102 记录，客户端也拿不到可核对的请求 ID。 | `a35b5869..b23797b9` |
| R-99 | 重要 | 代码核对 | `local_platform/identity/gateway.py:518` | 写入 102 记录后，上游 httpx 错误（如超过 120 s 的 ReadTimeout）或上游响应后的 HTTPException 被记为最终的 503/5xx，响应也不带 `x-workbench-request-id`。上游可能已提交，而 `docs/guides/kubernetes-execution.md` 写明只有停在 102 的记录结果未知；运维按文档当作失败，用户重试即重复执行。 | `a35b5869..b23797b9` |
| R-104 | 次要 | 推断 | `local_platform/identity/gateway.py:269` | 新增的 1 s lock_timeout 和 2 s statement_timeout 触发的 LockNotAvailable/QueryCanceled 会以 OperationalError 到达 `connection()`，健康的池内连接因此被关闭；“待升级”的 DirectoryUnavailable 也一样。维护期间每个请求都要新建连接，连接池持续抖动。 | `a35b5869..b23797b9` |
| R-105 | 次要 | 代码核对 | `local_platform/identity/gateway.py:507` | 已执行写请求的恢复响应复制了审计错误里的 `Retry-After: 2`；响应体要求“请先读回原操作”，头部却提示客户端直接重试。遵循 503 + Retry-After 的客户端或代理会在 2 s 后重发，没有幂等键的请求（如 stream execute/resume）会被执行两次。 | `a35b5869..b23797b9` |

## 模型资格、镜像构建与资源评测

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-79 | 重要 | 推断 | `config/kubernetes/images/install_native.py:160` | `--install-sources` 在 `python3.10 -m venv` 创建的环境里执行 `pip install --editable --no-build-isolation`，该环境只有 ensurepip 自带的 setuptools 65.5，LIBERO 锁文件也没有 `wheel` 或更新的 setuptools，可编辑安装很可能报 `invalid command 'bdist_wheel'`，LIBERO 原生镜像构建中止；需真实构建确认。 | `1d66e247..039e7f87` |
| R-101 | 次要 | 推断 | `local_platform/app/model_api.py:92` | 旧版原生 manifest 的回退读取从不回写：每次下载都要调用 `retained_native_manifest`，两次核对资格记录并做一次完整 `runner.verify`（在副本缓存里固定整个封存输出），只为读一个不到 1 MiB 的文件；S3 短暂出错时返回 500。 | `a35b5869..b23797b9` |
| R-106 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:562` | 新增的原生请求摘要检查发生在 `cluster-qualification.json` 已复制并绑定为领域文件之后；检查失败时模型被标为 BLOCKED，但一份未记录的资格证明仍留在发布目录，之后的绑定读取会被拒绝，重新获得资格写入同一根目录时可能报“发布目标内容不同”。 | `a35b5869..b23797b9` |
| R-107 | 次要 | 推断 | `local_platform/app/model_api.py:90` | 给 `files.hydrate` 加了 `max_bytes=1024**2` 后，超大的模型产物抛 ValueError，被 `except ValueError` 转成带内部英文信息的 404，而此前是文档约定的 409“模型产物缺失或超出大小限制”。 | `a35b5869..b23797b9` |
