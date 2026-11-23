# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 039e7f8712c04839a5f4859a28a096970c680a88

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-14 | 重要 | 代码核对 | `local_platform/cluster_execution/store.py:31` `AttemptStore.__init__` | 只有 SQLite 后端会创建数据目录。PostgreSQL 模式下数据根是全新路径时，`ClusterExternalModels` 的 `mkdir(exist_ok=True)`（不带 `parents`）先失败，应用无法启动；后果为推断。 | `14d27f89..f2ff431c` |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-64 | 重要 | 代码核对 | `local_platform/cluster_execution/display_probes.py:63` `observe()`（039e7f87） | 采集目录绑定不可变输入后已不再过期，但导出能力探针（`max_age=300`）仍会在过期后重新排队，并返回尚无结果的新任务、丢掉上次结果：每 5 分钟 LeRobot 导出会显示为“正在检查”，打开页面还会启动新的 Kubernetes Job。 | `25c15c1f..1d66e247` |
| R-66 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/garbage.py:20` `retire_diagnostic`（039e7f87） | 已校验的失败诊断现在只能由运维逐个审阅后，用 `retire-diagnostic` 按确切版本退役，没有自动期限；有配额的项目仍可能被累积的失败诊断占满，新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-76 | 重要 | 代码核对 | `local_platform/cluster_execution/executor.py:453` `_observe_for_callback` | Kubernetes API 瞬时失败时调用 `self.store.expire_pod_observation(...)`，但只有 PostgreSQL 版 `ledger/attempt_store.py` 定义了它，默认的 `AttemptStore` 没有。非 PostgreSQL 后端上，worker 的 start/heartbeat 回调遇到 API 503 或断连时抛 AttributeError，返回 500，而不是可重试的 ClusterUnavailable。 | `1d66e247..039e7f87` |

## 迁移恢复、观测与原生挂载

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-77 | 重要 | 代码核对 | `local_platform/migration/artifacts.py:119`、`local_platform/cluster_execution/artifact_store/garbage.py:56` | `retire_diagnostic` 返回的 `upload_id` 是数据库 uuid 值（psycopg 返回 `uuid.UUID`），CLI 直接 `json.dumps` 时抛 TypeError：运维拿不到需要核对的 manifest 摘要；带 `--manifest-sha256` 时 DISCARDED 已提交，命令却以 traceback 结束。 | `1d66e247..039e7f87` |

## Benchmark 资源浏览与场景组合

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-25 | 重要 | 代码核对 | `apps/web/src/features/resources/benchmark-visuals.ts:287,308` | 用 `[meshdir, file].join('/')` 拼路径，`meshdir="meshes/"` 时得到 `meshes//x.stl`（WHATWG URL 保留空路径段）；后端用 `normpath`，两边对不上，MJCF 预览报“模型依赖缺失”。 | `5d2e7feb..14d27f89` |
| R-80 | 重要 | 代码核对 | `local_platform/benchmark_resources/component_source.py:90` `asset_version` | 只捕获 FileNotFoundError 和 TimeoutExpired。清单不符的 ValueError、`asset-source.json` 的 KeyError 或读权限错误会直接冒出，RoboDojo/SimplerEnv 资产的 reference-plan 和创建返回 422，而不是按设计回退到 `installed-snapshot:<digest>`。 | `1d66e247..039e7f87` |

## 生成目录、运行列表与采集

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-41 | 重要 | 推断 | `local_platform/runs/robocasa_evidence.py:184` | 判断文件是否已稳定，拿的是写入方时钟产生的 mtime/ctime 和本机时钟比较。共享卷服务器时钟落后超过 2 s 时，正在收尾的文件会被当成已稳定，同一时间刻度内同尺寸的原地改写就会被缓存住。 | `8eb8fe87..5d2e7feb` |
| R-50 | 次要 | 推断 | `local_platform/robocasa_execution/observations.py:41` | 在时限之后才首次成功的回合，轨迹里没有成功点，录像文件名却是 success。 | `8eb8fe87..5d2e7feb` |
| R-81 | 次要 | 推断 | `apps/web/src/features/generation/GenerationCenter.tsx:594` | 首次渲染时目录尚未加载，`planSource` 回退到草稿里的旧 `source_dataset_id`，与已保存检查的请求不一致；第 616 行的 effect 随即丢弃并清除 sessionStorage 里正在进行的计划检查，刷新页面后界面就跟丢了这次检查。 | `1d66e247..039e7f87` |

## 数据集导入导出、资产检查与身份

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-73 | 次要 | 推断 | `local_platform/identity/gateway.py:138` | 网关每个代理请求都新开两个 PostgreSQL 连接（`membership()` 和 `audit()` 各一个），一次页面加载就有几十个请求，增加延迟，并发用户多时可能耗尽 `max_connections`。 | `25c15c1f..1d66e247` |

## 模型资格、镜像构建与资源评测

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-78 | 重要 | 代码核对 | `local_platform/models/cluster_qualification.py:485` `submit()` | READY 的恢复模型在提交新镜像或 profile 的资格时，`verify_qualification` 因旧资格属于旧 profile 而抛 AttemptFenced，永远走不到新一轮资格流程；镜像升级后这类模型无法重新获得资格。 | `1d66e247..039e7f87` |
| R-79 | 重要 | 推断 | `config/kubernetes/images/install_native.py:160` | `--install-sources` 在 `python3.10 -m venv` 创建的环境里执行 `pip install --editable --no-build-isolation`，该环境只有 ensurepip 自带的 setuptools 65.5，LIBERO 锁文件也没有 `wheel` 或更新的 setuptools，可编辑安装很可能报 `invalid command 'bdist_wheel'`，LIBERO 原生镜像构建中止；需真实构建确认。 | `1d66e247..039e7f87` |
| R-82 | 次要 | 推断 | `apps/web/src/features/resources/ResourceEvaluationPanel.tsx:432` | 新的计划检查代码直接调用 sessionStorage，没有 try/catch（第 197、312、432、610 行）。浏览器禁用存储时，服务端已接受（202）的检查在 `setItem` 处抛错，界面报失败且不跟踪回执，用户重试会再创建一个重复的检查。 | `1d66e247..039e7f87` |
