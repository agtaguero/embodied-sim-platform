# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: b954c110a4cbdc593460f0e280ed78e70b1c991d

2026-11-28 联合评审已关闭远端台账全部 27 项，并修复本地复现的 SQLite 嵌套事务问题。本轮与上一轮七项修复的证据见[平台代码评审与修复验收](../validation/platform-review-fixes-20261128.md)。

2026-12-06 联合评审已关闭本页全部 86 项。本地复查、回归结果和上线前的迁移步骤见[本轮验收记录](../validation/platform-review-fixes-20261206.md)。

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-300 | 次要 | 代码核对 | `local_platform/models/cluster_qualification.py:554` `submit` | 为 R-269 新增的 READY 复用在候选循环里直接调用 `_verify_registered`，不处理 AttemptFenced；`submit_qualification` 把它映射为 409。RoboTwin/RoboCasa 的 READY 登记一旦发布资格证明缺失或 `artifact_ref` 不再匹配，安装视图显示需要重新验收，但同一算法、profile 和镜像的每次 `POST /api/native-models/{kind}/validate` 都返回同一个 409，无法新建 VALIDATING 资格，只能改库。验证失败时应跳过该登记、走正常资格流程。 | `ed1f18bb..b954c110` |
| R-301 | 次要 | 推断 | `local_platform/native/execution_service.py:417` `enqueue` | `prepare=True` 同时跳过“需显式重试”和“已成功且结果完整即返回”两道检查。若预热会话冻结后拿到的是已有成功结果的配置流，`?warmup=prepare` 会新排一个占用 GPU 的运行并成为该流的最新尝试；`_detail` 只按最新尝试计算 `results_complete`、`can_resume` 和结果，用户不提交时预热超时或被取消，原已完成的结果从执行详情和比较汇总中消失，配置变成可续跑。 | `ed1f18bb..b954c110` |
| R-302 | 次要 | 代码核对 | `local_platform/cluster_execution/ledger/evaluation_warmup.py:126` | 记录 READY 后，阶段按 `"ready" if leased and now < deadline else "expired"` 计算；`leased` 要求任务和尝试此刻都在运行且 worker 租约 `expires_at` 未过。两次心跳之间租约短暂过期时，接口报 `expired`，`warmup-session.ts` 把它当终态停止观察并隐藏提交按钮，而服务端预热仍占着 GPU 直到空闲期限。只应在空闲期限已到或停止原因为 `WARMUP_IDLE_EXPIRED` 时报 expired。 | `ed1f18bb..b954c110` |
| R-303 | 次要 | 代码核对 | `local_platform/libero_execution/paired.py:73` `finish` | `finish()` 设 `deadline = now + termination` 后调用 `stop()`，而 `stop()` 把套接字超时也设为同样的 `termination`。伴随容器回收进程组较慢、stop RPC 用完整个预算时，`.reclaimed` 标记只被读一次就报“Companion reclamation is unconfirmed”；伴随容器稍后才写出标记，worker 不发布已完成的评测结果，尝试失败。标记等待应有 RPC 之后单独的宽限期。 | `ed1f18bb..b954c110` |

## 评测比较与运行批次

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-304 | 次要 | 代码核对 | `local_platform/evaluation/comparison/reports.py:265` `_entries` | R-203 的修复让 `_open_unlocked` 把一般 OSError 映射为 503，`_entries` 对 409/410 以外的 HTTPException 一律上抛。任一报告目录读失败（成员文件 EACCES、EIO）时整次扫描失败，`create()` 和 `_restore_shared()` 都经过 `_entries`，于是所有报告生成和共享报告恢复都返回 503，直到人工删除该目录。扫描时应跳过并记录 503 的条目，不驱逐也不上抛。 | `ed1f18bb..b954c110` |

## 资源检查、场景编辑与 Benchmark 目录

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-305 | 次要 | 代码核对 | `scripts/setup/benchmark_preview_mesh.py:64` `collada_input` | 修复后每个 DAE 都解析纹理引用，并以 `resolve(strict=True)` 在 `asset_root or source.parent` 内查找：常见的 `../textures/x.png` 在未传 `--asset-root` 时报“Expected a regular COLLADA image”，缺失或 URL 编码（`My%20Texture.png`）的纹理抛 FileNotFoundError（不是 ValueError），整次烘焙中止；此前这类纹理被跳过，网格以无纹理方式转换。仓库内没有传 `--asset-root` 的调用。 | `ed1f18bb..b954c110` |
