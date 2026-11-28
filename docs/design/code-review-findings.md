# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: dcd297c4f0df25af01b7edaf875005568a4efae8

2026-11-28 联合评审已关闭远端台账全部 27 项，并修复本地复现的 SQLite 嵌套事务问题。本轮与上一轮七项修复的证据见[平台代码评审与修复验收](../validation/platform-review-fixes-20261128.md)。

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-199 | 重要 | 代码核对 | `local_platform/persistence/postgres.py:52` `Sessions.borrow` | 连接池复用空闲连接前只检查 `db.closed`；服务端在空闲期间断开的连接（PostgreSQL 重启、故障切换、代理或负载均衡的空闲超时），psycopg 要等下一次执行才发现，`closed` 仍为 False。之后最多 4 个请求依次拿到失效连接：带 Idempotency-Key 的运行、批次和同步导入提交返回 503“提交锁连接中断”，本副本 30 s 内没确认过的比较报告冷读取返回 503“报告存储暂不可用”，数据库其实已经恢复。 | `eb9c581e..fa61836e` |
| R-200 | 次要 | 推断 | `local_platform/cluster_execution/artifact_store/garbage.py:71` `expire_failure_diagnostics` | 每轮按固定顺序（`ORDER BY u.state,r.finished_at,u.id LIMIT 16`）处理到期诊断，单行失败会中止整轮，下一轮 60 s 后仍先处理同一行。某个 DISCARDED 行的 S3 删除持续被拒，或某个 SEALED 行的文件清单不符（`retire_diagnostic` 抛 AttemptConflict）时，其后所有已校验失败诊断都不会退役，项目配额照样被占满，R-66 想解决的问题再次出现。 | `eb9c581e..fa61836e` |
| R-201 | 次要 | 代码核对 | `local_platform/cluster_execution/service.py:202` `ClusterService.close` | 新的诊断退役线程只在两轮之间检查 `stop`，一轮内最多 16 行、每行多次 S3 调用。停止时这一轮 30 s 内没结束，`close()` 会抛“Failed diagnostic retirement is still active”，并跳过 `executor.close()`；`Orchestrator.close()` 现在改为调用 `service.close()`，控制器在慢 S3 上收到 SIGTERM 时退出报错，执行器的数据库和 Kubernetes 客户端也不会关闭。 | `eb9c581e..fa61836e` |
| R-202 | 次要 | 代码核对 | `local_platform/models/cluster_qualification.py:505` `submit` | 请求摘要不符时，新代码比较原模型的 profile 和本次解析出的 profile，不同就返回可重试的 409“恢复配置后可重试”（不带 `Idempotency-Status: terminal`）。VLA 按 `vla.<algorithm>` 路由解析 profile，同一个键换用另一个已配置路由的算法时，profile 本来就不同，配置并没有变化，遵循重试语义的客户端会一直重试一个永远不会成功的请求。 | `eb9c581e..fa61836e` |
| R-206 | 次要 | 代码核对 | `local_platform/persistence/postgres.py:86` `Sessions.keyed` | `except OperationalError` 包住了整个调用体，调用体里其他连接（运行库、生成文档、长时间导入中的制品存储）的数据库错误也被改写成 503“提交锁连接中断，请使用原幂等键重试”，掩盖真实错误；`borrow()` 也会因此关闭本来正常的锁连接。 | `eb9c581e..fa61836e` |
| R-209 | 次要 | 推断 | `local_platform/persistence/migrations/025_run_json_projections.sql:46` `business_projection` | NUL 安全的 `run_projection` 只用于运行；资格、外部验证、采集和组合分支以及 `expire_domain_business_source` 的对应分支仍用 `::jsonb` 转换负载。资格子进程输出含 NUL 时（`error=str(exc)[-3000:]`），保存模型触发 `queue_models`，抛“unsupported Unicode escape sequence”并回滚，模型一直停在 VALIDATING，失败也记录不下来。此问题在本范围之前已存在。 | `eb9c581e..fa61836e` |
| R-218 | 重要 | 代码核对 | `local_platform/cluster_execution/store.py:318` `observe_pod` | 新的容器名比较只要 spec 有两个以上容器、状态中的名字集合不同就把 `terminal` 置为 False，空的 `containerStatuses` 也算不同，覆盖了原来“无容器状态且 phase=Failed 即终态”的规则。双容器 LIBERO Pod 在 kubelet 准入阶段被拒（如 GPU 设备插件的 UnexpectedAdmissionError、OutOfcpu）时，phase=Failed 且没有容器状态，Pod 永远不算终止，`mark_reclaimed` 一直报“A remote Pod lacks confirmed termination”；Job 删除后又报“Previously live Pod disappeared”，任务停在 RECOVERY_REQUIRED 并持续占用 GPU 预留。 | `8d181f45..dcd297c4` |
| R-219 | 重要 | 代码核对 | `local_platform/cluster_execution/store.py:360` `mark_reclaimed` | 双容器尝试已发布 succeeded 后，只要 `failed_reason` 非空就把状态改成 failed，但已封存结果仍是 `status: succeeded`；`failed_reason` 还汇总了该 Job 所有 Pod（包括已删除的重复 Pod）的非零退出。伴随容器在成功后收到 SIGTERM 退出 143，或重复 Pod 留下非零退出码时，`verify(allow_failure=True)` 抛“Sealed worker failure differs from its authenticated outcome”，本已成功的原生结果和录像丢失，用户只看到内部一致性错误。 | `8d181f45..dcd297c4` |
| R-220 | 次要 | 代码核对 | `local_platform/native/rpc_invocation.py:94` `execute` | 伴随容器崩溃或 RPC 出错时，`SimulatorClient.poll/start` 抛 EOFError、ConnectionResetError 或 RuntimeError，不在捕获的 `(InterruptedError, TimeoutError, NativeProcessError)` 中；`Client.call` 已关闭套接字，`finally` 里的 `simulator.stop()` 再抛 `[Errno 9] Bad file descriptor` 并取代原始错误，捕获到 RPC TimeoutError 后也一样。伴随容器被 OOM（只有 4096 MiB）时，运行只报“Bad file descriptor”，没有结构化结果、日志清单和 stop_reason。 | `8d181f45..dcd297c4` |
| R-221 | 次要 | 推断 | `local_platform/cluster_execution/worker.py:354` `run` | 收尾时只 `simulator.rpc.close()` 发出 EOF，不等待伴随容器确认其 LIBERO 子进程已退出，就开始 `_sealed_completion` 和上传。`stop` RPC 被跳过或失败时，伴随容器还要最多 8 s 才杀掉子进程，期间子进程仍向共享输出卷追加 `native.log` 和回合文件，封存清单与上传字节可能不一致，违背代码自己“所有子进程退出前不发布”的规则。 | `8d181f45..dcd297c4` |
| R-222 | 次要 | 代码核对 | `local_platform/models/cluster_qualification.py:115` `_PodLease` | `cpu_slots` 读的是 `envelope["requirements"]` 中两个容器的合计，而 worker 容器的 cgroup 只有合计减去 `simulator_resources`；双容器 profile 允许 `service.model_qualification`，资格检查子进程的 OMP 线程数和 `SIM_PLATFORM_CPU_SLOTS` 按合计设置（如 6 核对 4 核配额），超出容器分配的 CPU 而被限流。 | `8d181f45..dcd297c4` |
| R-223 | 次要 | 推断 | `local_platform/libero_execution/paired.py:42` `SimulatorClient` | 所有伴随容器 RPC 的套接字超时都等于 `startup_seconds`，包括要哈希整个 LIBERO 环境并运行最长 120 s 探针的 `inspect`；以前这一步在本地执行，没有套接字超时。启动预算较短的 profile（如 60 s）上原生预检会稳定超时，客户端关闭后伴随容器也随之退出。 | `8d181f45..dcd297c4` |
| R-224 | 次要 | 代码核对 | `local_platform/libero_execution/paired.py:40` `SimulatorClient.__init__` | 连接伴随容器的重试循环最长等待 `startup_seconds`，不检查 worker 的 SIGTERM 停止事件。伴随镜像仍在拉取时取消，worker 不响应 SIGTERM，在 `terminationGracePeriodSeconds` 后被 SIGKILL，以 137 退出而不是正常取消。 | `8d181f45..dcd297c4` |
| R-225 | 次要 | 代码核对 | `local_platform/cluster_execution/executor.py:248` | 伴随容器的命令沿用 OpenPI profile 的解释器 `profile.command[0]`，而 profile 校验只约束 `command[1:]`。管理员把命令设成 worker 镜像里的绝对路径（如 `/app/.runtimes/python/worker/bin/python3`）时，`Dockerfile.libero-pair` 的 LIBERO 镜像没有这个解释器，伴随容器启动失败，worker 等满启动预算后报“LIBERO companion did not become ready”。 | `8d181f45..dcd297c4` |

## 生成目录、运行列表与采集

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-205 | 次要 | 代码核对 | `local_platform/runs/robocasa_evidence.py:169` `_rollouts` | 未写完的 mp4 现在记为 EAGAIN，`_scan` 抛 `_IncompleteScan`，结果从不缓存，终态运行也是如此。被取消或崩溃的运行最后一个片段通常就是截断的，永远不会写完，于是每次 `GET /api/runs` 轮询都会重新 stat 并解析这个运行所有片段的 box 结构。 | `eb9c581e..fa61836e` |
| R-207 | 次要 | 代码核对 | `local_platform/generation_control/display.py:805` `_reset` | `read()` 构建目录上下文失败时也调用 `_reset(None)`，正在进行的显式刷新被标为失败，错误写成“目录配置已变化，请重新刷新”，真实原因（如权限或存储错误）只在 `_error` 里。前端 `catalogReader` 优先展示 `receipt.error` 并停止等待，用户看不到真正的失败原因。已完成的回执现在也会跨配置变化保留，“最近一次刷新”可能指的是上一份配置。 | `eb9c581e..fa61836e` |

## 数据集导入导出、资产检查与身份

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-208 | 次要 | 代码核对 | `local_platform/generation_control/records.py:45` `import_key` | 本地存储改用 256 个分段锁文件后，键哈希前两位相同的两个无关同步导入会互相等待，而锁要持有整个导入过程，包括子进程里最多 512 MiB 的 ZIP/NPZ 校验；以前每个键各有一把锁。 | `eb9c581e..fa61836e` |
| R-226 | 次要 | 代码核对 | `local_platform/persistence/identity_migrations/027_project_registration.sql:111` `decide_workbench_registration` | 批准只能从 pending 开始，`apply_workbench_registration` 对已有记录直接返回原状态，站点所有者页面也不为 rejected/revoked 提供操作；误拒或撤销后的申请者无法通过注册流程恢复，只能改数据库或另发邀请。若这不是有意的终态设计，需要允许重新申请或从 rejected/revoked 批准。 | `8d181f45..dcd297c4` |

## 资源检查、场景编辑与 Benchmark 目录

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-210 | 次要 | 代码核对 | `local_platform/app/factory.py:145`、`local_platform/app/lifespan.py:23` `domain_runtime` | 场景预览改由资产检查的调度池执行（`asset_inspection.jobs.services["scene"]`），但关闭按启动的逆序进行，`scene_composition.close()` 先于 `asset_inspection.close()`。场景服务自己没有调度池可等待，预览还在远程运行（最长约 65 s）时，`owner_gate.users` 大于 0，`close()` 立即抛“Native requests are still publishing”。滚动更新或 SIGTERM 时进程以“服务收尾未完成”退出，`manager.close(release_owner=False)` 也不会释放计算锁。 | `fa61836e..8d181f45` |
| R-211 | 次要 | 代码核对 | `apps/web/src/features/resources/SceneEditor.tsx:797` | 异步场景预览的进度轮询在 catch 中只设置错误，不再安排下一次轮询；`pendingId` 不变，effect 也不会重跑。一次 502/503（如 API Pod 替换）或网络抖动后，服务端已完成的检查在编辑器里一直显示为排队，只能手动刷新页面；AssetPreview 的同类轮询会在 2.5 s 后重试。 | `fa61836e..8d181f45` |
| R-212 | 次要 | 代码核对 | `apps/web/src/features/resources/SceneEditor.tsx:699` `pendingId`、`:931` 提交提示 | 排队或运行中的场景检查在证据面板里只显示“引擎加载 未检查 / 短步物理 未检查”，与引擎加载失败的已完成结果无法区分；“原生预览”按钮的 `disabled` 不包含 `pendingId`，每次点击都用新的幂等键重复提交同一版本和 seed 的原生检查。“保存并预览”走异步分支时，提示也去掉了“已保存 v<修订号>”。 | `fa61836e..8d181f45` |
| R-213 | 次要 | 代码核对 | `local_platform/benchmark_resources/package_catalog.py:22` `package_catalog` | 索引只由本次 `--asset` 选中的资产构建；`publish_catalog --previous-ref`（帮助文字为“append to this exact previous catalogue revision”）把它封存为下一修订，API 只读 Helm 固定的修订。按指南分批发布时，第二批更新 Helm 后第一批资产从列表、预览、引用计划和 `create()` 中消失（404“此官方资源不在当前目录中”）；要么合并上一修订的资产和包，要么明确每个修订必须重选全部资产。 | `fa61836e..8d181f45` |
| R-214 | 次要 | 代码核对 | `local_platform/asset_inspection/jobs.py:41` `_compact` | 压缩回执的字段不含 `settings`；场景检查离开最近 10 条历史后，归档回执丢失 seed，界面显示“本次 seed：见原生采样报告”，而那份报告已被清除，无法知道记录的结果来自哪个 seed。 | `fa61836e..8d181f45` |
| R-215 | 次要 | 推断 | `local_platform/benchmark_resources/service.py:54` `summary` | 启用已发布目录后，首次打开 Benchmark 导航会在一个请求里加载全部固定索引（每份最多 32 MiB）。`PublishedCatalogs.__init__` 只校验 ref 语法；Helm `benchmarkCatalogs` 中某个 ref 写错修订号或来自其他项目时，`store.resolve` 的异常在 `summary()` 中未被隔离，`GET /api/benchmark-resources` 返回 500，所有基准的资源页都不可用。 | `fa61836e..8d181f45` |
| R-216 | 次要 | 代码核对 | `local_platform/scene_composition/api.py:26` `inspect` | 新增的异步场景预览（`Prefer: respond-async`）只有提交和进度查询，没有取消入口；排队或运行中的请求只能等完成、失败或排队期限到期，不符合 AGENTS.md 对新增执行入口“使用统一准入、取消、回收与发布合同”的要求。资产检查的异步入口同样没有取消。 | `fa61836e..8d181f45` |

## 评测比较与运行批次

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-203 | 次要 | 推断 | `local_platform/evaluation/comparison/reports.py:263` `_entries` / `:555` `_adopt` | `_open_unlocked` 把任何非 ENOENT 的 OSError（EMFILE、EIO、ENOMEM）都映射成 409；新的 `_entries(legacy=True)` 遇到 409 就 `_evict` 删除旧版报告目录，`_adopt` 遇到 409 也删除。没有配置 `domain_files` 时旧目录是唯一副本，一次暂时的 I/O 错误就让一份未过期的升级前报告在有效期内变成 410。 | `eb9c581e..fa61836e` |
| R-204 | 次要 | 代码核对 | `local_platform/evaluation/comparison/reports.py:532` `_adopt` | `identity()` 对已过期或未知的报告返回 None，`_open` 随即进入 `_adopt`，以阻塞方式获取 `.legacy-<首位十六进制>.lock` 分桶锁；同一分桶里另一份旧报告正在下载和发布（最多 512 MiB）时，打开一个已过期的旧链接要等那次下载结束才返回 410，与“其他报告的读取不等待这类 I/O”的目标相反。 | `eb9c581e..fa61836e` |
