# 代码审计问题

本页是定时 code review 的现行问题清单，只列尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  三类都未在真实 PostgreSQL、Kubernetes 或已安装的 benchmark 资产上运行。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 1671a28be99df957de7bbc7f0c836cfe0950486d

## 集群执行与持久化

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-21 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:134` | SQLite 也改用 `INSERT ... RETURNING`，需要 SQLite ≥ 3.35，只在链接旧系统 SQLite 时出错。 | `14d27f89..f2ff431c` |
| R-66 | 次要 | 代码核对 | `local_platform/cluster_execution/artifact_store/garbage.py:20` `retire_diagnostic`（039e7f87） | 已校验的失败诊断现在只能由运维逐个审阅后，用 `retire-diagnostic` 按确切版本退役，没有自动期限；有配额的项目仍可能被累积的失败诊断占满，新上传报 `PROJECT_STORAGE_LIMIT`。 | `25c15c1f..1d66e247` |
| R-92 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:70` | 除 `interpreter_missing` 外，所有 `available: false` 的导出结果都会在 300 s 后过期，包括镜像本身检查失败（退出码 1）这类确定性结果。对不可变镜像来说，打开导出对话框时会每 5 分钟启动一个得出同样结论的 Kubernetes Job。 | `cfaff13c..a35b5869` |
| R-140 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:35` `_storage_denial` | S3 兼容存储或代理对已删除版本返回无正文的 404（错误码只为 `404`）时，被映射成不可替换的配置错误；`storage.chunks` 只把 NoSuchKey/NoSuchVersion/NotFound 视为缺失，导出路径又从不传 `refresh=True`，导出对话框会一直显示“未确认该版本是否可读”，不会自动修复。 | `c640c23e..38bc4330` |
| R-158 | 次要 | 推断 | `local_platform/cluster_execution/display_probes.py:118` `observe()` | 限制重复修复后，`repair-retired-` 检查再次被退役时，`observe()` 返回 `refreshing: false` 的终态错误且不排队新任务；DatasetOperations 只在 `check.refreshing` 为真时轮询，导出对话框停在“已失效”、LeRobot 导出不可用，只有用户 300 s 后重新打开导出区域才会替换。 | `90785a28..1671a28b` |
| R-159 | 次要 | 推断 | `local_platform/model_entry/cluster.py:252` `ClusterExternalModels` | `mkdir(parents=True, exist_ok=True, mode=0o700)` 的 0o700 只作用于最末一级 `cluster-external-models`，缺失的上级目录（包括 store 目录）按 umask 默认（通常 0o755）创建；PostgreSQL 模式下数据根由这里首次创建时，同机其他用户可以列出其下的适配器和模型目录。 | `90785a28..1671a28b` |

## 生成目录、运行列表与采集

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-41 | 重要 | 推断 | `local_platform/runs/robocasa_evidence.py:184` | 判断文件是否已稳定，拿的是写入方时钟产生的 mtime/ctime 和本机时钟比较。共享卷服务器时钟落后超过 2 s 时，正在收尾的文件会被当成已稳定，同一时间刻度内同尺寸的原地改写就会被缓存住。 | `8eb8fe87..5d2e7feb` |
| R-50 | 次要 | 推断 | `local_platform/robocasa_execution/observations.py:41` | 在时限之后才首次成功的回合，轨迹里没有成功点，录像文件名却是 success。 | `8eb8fe87..5d2e7feb` |
| R-153 | 次要 | 推断 | `local_platform/generation_control/display.py:804` `_reset` | 显式刷新进行中目录上下文发生变化时，`_reset()` 直接把 `_explicit_refresh` 置为 None，回执没有终态；轮询通常先于扫描线程看到新键，“目录配置正在变化”的失败路径很少执行。前端的 `waiting.receiptId` 再也匹配不上，约 24 s 后显示“暂未读到刷新结果”，而不是及时提示失败。 | `90785a28..1671a28b` |
| R-154 | 次要 | 推断 | `apps/web/src/features/generation/NativeValidationWorkbench.tsx:162` | 显式刷新以 partial 结束后，回执保持 partial、`checked_at` 为 null；之后 TTL 重读证据若抛存储错误（`_error` 变为如“S3 timeout”），页面仍按 partial 显示：去掉“目录读取失败：”前缀，也隐藏“当前显示历史快照”。`GenerationCenter.tsx:945` 同样如此，并仍提示“部分配方验收证据暂不可读”。 | `90785a28..1671a28b` |
| R-155 | 次要 | 推断 | `apps/web/src/features/generation/GenerationCenter.tsx:945` | partial 判断（`refreshReceipt?.outcome === 'partial' && !checkedAt`）缺少 NativeValidationWorkbench 已有的 `!catalog.error` 条件；上次刷新以 partial 结束后轮询请求本身失败（如 `Failed to fetch`）时，向导显示的错误没有“配方检查失败：”前缀。 | `90785a28..1671a28b` |

## 数据集导入导出、资产检查与身份

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-151 | 重要 | 代码核对 | `apps/web/src/features/data/TrainingExportDownload.tsx:486` | `receipt` 属性变化时，`prepared`、`error`、`handedOff` 状态不会重置，进行中的旧 `prepare()` 也不会中止、完成后照样发布 blob（原实现在每次参数变化时清除直接下载链接）。用户改了 robomimic 动作边界并生成新导出 B 后，旧导出 A 已校验的保存链接仍显示在下方，文件名相同，点击会保存归一化边界错误的文件，页面还提示已交给浏览器。 | `90785a28..1671a28b` |
| R-152 | 次要 | 推断 | `local_platform/identity/gateway.py:712` | 本范围只为试用上传补了传输错误的 503 终态审计；普通写请求转发后遇到 HTTPException（如“项目上游身份待复核”）或非连接类 httpx 错误（ReadTimeout、RemoteProtocolError）时，仍直接返回“待确认”响应而不调用 `record()`，`workbench_access_events` 只有 102 记录，运维无法区分进行中和已失败。此问题在本范围之前已存在。 | `90785a28..1671a28b` |
| R-156 | 次要 | 推断 | `apps/web/src/features/data/TrainingExportDownload.tsx:566` | 不超过 16 MiB 的新导出只显示“准备”按钮；校验失败（大小与回执不符、Content-Length 超限、MIME 不对）时错误提示“请使用浏览器流式下载”，但界面没有给出该导出的流式下载链接，用户只能反复点同一个会再次失败的按钮。 | `90785a28..1671a28b` |
| R-157 | 次要 | 推断 | `apps/web/src/features/data/TrainingExportDownload.tsx:603` | 手动输入的导出编号只要格式像 `export-<32 hex>` 就显示“流式下载已有文件”，未先确认导出存在；编号输错时同源 `download` 链接会把 404 的 JSON 正文存成文件，页面仍提示“下载已交给浏览器”。 | `90785a28..1671a28b` |
| R-160 | 次要 | 推断 | `apps/web/src/features/data/DataImportPanel.tsx:67` | 试用范围 effect 把 `trialScope` 停在 checking，依赖 `navigateWorkspace(..., import_id)` 继续；导航被 `allowNavigation()` 拒绝（如未保存草稿提示）时什么也不会发生，`canChooseFile` 和 `canReadAgain` 都为假，面板一直显示“正在核对本次试用的导入回执…”，没有文件选择也没有重新读取按钮。`upload()` 里的回执导航也一样。 | `90785a28..1671a28b` |
| R-161 | 次要 | 推断 | `apps/web/src/features/auth/AccessGate.tsx:21` `isWorkspaceHash` | 要求 hash 同时带 section 和已知 view，`#/data`、`#/overview` 这类只有 section 的合法路由会被拒绝、保存的路由被丢弃；会话过期后重新登录，用户回到首页而不是原工作区。 | `90785a28..1671a28b` |

## 模型资格、镜像构建与资源评测

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-132 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:471` | profile 或授权检查失败时，带键重试得到 409 + `Idempotency-Status: terminal`；但恢复配置后同一个键会重放原登记（测试也如此断言）。遵循 terminal 的客户端会放弃一个实际可恢复的请求；回执查询也在回执事务之外，并发的原请求在途时会得到 422。 | `35f145d3..c640c23e` |
| R-133 | 次要 | 推断 | `local_platform/models/cluster_qualification.py:650` | `control.dispatch_pool` 为 None 时的线程内 `control.stop.wait(delay)` 重试仍保留，而所有生产 control 都会在 `start()` 中设置调度池，这条路径只有测试能走到，并保留了本范围想去掉的“等待时占用调度名额”行为，违反 AGENTS.md 关于清理无真实支持场景回退的要求。 | `35f145d3..c640c23e` |
| R-79 | 重要 | 推断 | `config/kubernetes/images/install_native.py:158` `install_registered_sources`（1671a28b 复核代码未变） | `--install-sources` 在 `python3.10 -m venv` 创建的环境里执行 `pip install --editable --no-build-isolation`；`config/runtime-specs/libero/generation-linux-amd64-cp310-cpu.lock.txt` 仍未固定 setuptools 或 `wheel`（`generation-build-sdists.json` 的 build_constraints 只用于构建 sdist），可编辑安装很可能报 `invalid command 'bdist_wheel'`，LIBERO 原生镜像构建中止。`b462faba` 删除了本条，但本范围没有改动安装路径，验收记录中也没有 LIBERO 原生镜像的真实构建证据，仍需真实构建确认。 | `1d66e247..039e7f87` |
