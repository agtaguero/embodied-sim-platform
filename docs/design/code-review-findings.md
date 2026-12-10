# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 831a7da4dc0da8613976b873fac58197ca9d11c5

2026-11-28 联合评审已关闭远端台账全部 27 项，并修复本地复现的 SQLite 嵌套事务问题。本轮与上一轮七项修复的证据见[平台代码评审与修复验收](../validation/platform-review-fixes-20261128.md)。

2026-12-06 联合评审已关闭本页全部 86 项。本地复查、回归结果和上线前的迁移步骤见[本轮验收记录](../validation/platform-review-fixes-20261206.md)。

同日追加评审关闭 R-300 至 R-305。远端基点复现、本机回归和五个原生预检的结果见[追加评审验收记录](../validation/platform-review-fixes-20261206.md#追加评审-r-300-至-r-305)。

## 资源检查、场景编辑与 Benchmark 目录

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-306 | 次要 | 复现 | `scripts/setup/benchmark_preview_mesh.py:57` `_localize_collada_images` | R-305 修复后，缺失的同级或 `../textures` 贴图只丢弃对应贴图；但绝对路径（`/abs/a.png`、Windows 导出器常写的 `file:///C:/...`）和越出资产根的引用（`../materials/a.png`、`../../shared/a.png`）在检查文件是否存在之前就抛 ValueError，即使文件不存在也让整次烘焙中止。`a93a9d7d` 之前这类引用会被跳过，网格照常转换。越界或绝对引用应按缺失贴图处理：不读取该文件，只移除对应贴图并保留网格。 | `b954c110..94e65090` |
| R-317 | 次要 | 代码核对 | `local_platform/scene_composition/service.py:76` `_components`、`:101` `_check_limits` | 场景节点的校验错误现在改为字典 `detail`（`{'message': ..., 'node_ids': [...]}`），供前端定位节点；前端 `api.ts` 会取出 `message`，但几处服务端调用方直接 `str(exc.detail)`：固定实例评测预览的 `reasons`（`resource_evaluation/service.py:197`）、组合任务试运行报告的 `error`（`composed_tasks/service.py:222`）以及资产检查报告和任务的 `error`（`asset_inspection/service.py:519`、`jobs.py:132`）。场景引用的资源身份不匹配或格式不支持时，这些位置保存并展示的是 Python 字典文本，例如 `{'message': '场景引用的资源身份不匹配', 'node_ids': ['cube']}`。这些调用方应读取 `message` 并单独保留 `node_ids`。 | `0748f799..831a7da4` |

## 运行时设置与本机安装

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-307 | 重要 | 复现 | `local_platform/app/api.py:85` `update_settings`；`local_platform/runtimes.py:32` `_paths` | 新设置页只提交改过的字段（PATCH），Python 输入框不再预填检测值，占位提示写着“留空使用默认解释器”。但 `_paths` 只要发现运行时条目存在，就用条目里的 `python`（缺省为空字符串）替换默认解释器。首次只填 RoboCasa 源码目录并保存后，`settings.json` 存成 `{"robocasa": {"source_path": ...}}`，RoboCasa 运行时随即显示“Python 环境尚未安装”，该基准不可用，只能再手动填写解释器路径。用桩 Manager 调用 PATCH 已复现。 | `94e65090..ece97af1` |
| R-308 | 次要 | 复现 | `local_platform/installation_paths.py:16` `installation_path`；`local_platform/runs/manager.py:83` `config` | `Manager.config()` 现在对每个运行时和 RoboTwin/RoboCasa 设置路径调用 `installation_path`，路径含 `..` 就抛 ValueError。旧版 PUT 保存的是 `Path.absolute()` 的结果，不会消去 `..`，例如 `/opt/envs/../libero/bin/python`。升级后这类设置让 `GET /api/settings` 和 PUT/PATCH（先读旧配置）返回 500，运行环境检查和创建运行也随之失败，且无法在页面上改正，只能手动编辑 `settings.json`。读取已保存的设置时应先规范化或给出可修复的错误，不应让整份配置不可读。 | `94e65090..ece97af1` |

## 模型登记与资格

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-309 | 次要 | 代码核对 | `local_platform/models/control.py:85` `list`、`:91` `libero_checkpoints`、`:129` `current_checkpoint_view` | 本机模式下 `list()` 和新增的 `libero_checkpoints()` 都对每个 VLA 登记调用 `current_checkpoint_view`，按算法各启动一次 `runtime_identity` 子进程（`python -I` 遍历全部已安装发行版，超时 20 秒），并重新计算实现源码摘要；缓存只在单次调用内有效。模型中心现在只在有 VALIDATING 模型时每 2.5 秒轮询，但 `libero_checkpoints()` 没有 `list()` 的 200 行上限，会处理全部历史 LIBERO 登记，而且 LIBERO 的 `/options` 和 `/model-options` 改由它提供，评测页在有模型验证期间同样每 2.5 秒请求。RoboTwin/RoboCasa 本机提交资格和 `PretrainedControl.close()` 仍在持锁时调用 `list()`，探测变慢会直接拖长持锁时间。`installation_catalog` 原注释说明这里不探测运行时，该约束已删除。 | `94e65090..ece97af1`；`0748f799..831a7da4` 更新 |
| R-315 | 次要 | 代码核对 | `apps/web/src/features/models/NativeModelBindings.tsx:44` `statusLabels`、`:75` `bindingDetails`、`:199` | 基准固定模型把服务返回的 `INSTALLED` 显示为绿色“已安装”，紧挨着“登记不代表安装完成”的说明，但后端并未核对权重文件：本机模式 `maniskill_execution/visual.installed()` 只读 `.models/maniskill-visual.json` 并换算路径，Simpler 的额外声明只读 `simpler-policies.json`、Octo 只看目录是否存在，集群模式 `paired_models` 仅凭路由配置就标记 INSTALLED。权重文件缺失或被移走时卡片仍显示绿色“已安装”，到预检才失败。另外 PPO 的 26 份权重折叠在两层 `<details>` 内、Octo 在一层内，卡片上看不到“待原生验收”，改动前每张卡片都直接显示该状态。 | `7dbfc86a..0748f799` |
| R-316 | 次要 | 代码核对 | `apps/web/src/features/models/NativeModelBindings.tsx:155`、`:221`；`local_platform/evaluation/lifecycle.py:253` `model_options` | 集群模式读取镜像策略目录返回 503 时，`model_options` 返回 200 和 `{"items": [], "error": ...}`。基准固定模型只读 `models.items`，`Options` 类型没有 `error` 字段，于是显示“0 个固定检查点，0 项登记”和“此基准尚无登记的固定模型组合”，既不提示错误也不提示重试；`NativeEvaluationsPanel` 已显示该错误。问题在本轮改动前已存在，本轮重写该组件时未处理。 | `7dbfc86a..0748f799` |

## 原生评测实时进度与运行历史

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-310 | 次要 | 复现 | `local_platform/robotwin_execution/reference.py:67` `PolicyClient.call`、`:56` `report_admitted`；`local_platform/native/live_progress.py:31` `EpisodeProgress.completed` | RoboTwin 在 `prepare_case` 分支开头调用 `report_admitted()`，位置在记录 `callback_errors` 的 try 之外。`completed` 只拦截录像身份读取和日志写入的 OSError/ValueError，`video.is_file()` 的其他错误、`json.dumps` 遇到非 bool 成功值、`print` 失败都会抛出。按代码注释，上游忽略 prepare/trial 回调异常，于是本回合的 `policy.prepare_case` 被跳过，`callback_errors` 仍为空，结果照常通过校验；`self.reported` 也不再前进，之后的回合都不再上报。返回前最后一次 `report_admitted()`（`:213`）抛错会丢弃已完成的原生结果；LIBERO、Simpler 在回合循环中直接调用 `completed`，同类异常会让整次评测失败。用桩策略调用 `prepare_case` 已复现：抛出 TypeError，`prepare_case` 未执行，`callback_errors` 为空。实时上报应在原生回调之后单独兜底，不能改变评测控制流。 | `ece97af1..7dbfc86a` |
| R-311 | 次要 | 复现 | `local_platform/runs/live_episodes.py:147` `live_progress`、`:84` `_maniskill` | 实时进度把归属不符、日志损坏、读到半写文件等任何错误都折算成 `{"completed_episodes": 0}`，丢弃已读到的有效回合，既不记录日志也不返回错误字段。按上游 RecordEpisode 实现推断，ManiSkill 每回合结束后原地重写 `test_videos/trajectory.json`；轮询碰上截断或写到一半时，列表与详情的进度跳回 0、回合列表消失，下一次轮询再恢复。临时目录中把 3 回合的 `trajectory.json` 截成空文件或前 40 字节，`live_progress` 都返回 0。读失败时应保留上次有效值或已读前缀，并让归属不符、日志损坏等真实故障可见。 | `ece97af1..7dbfc86a` |
| R-312 | 次要 | 代码核对 | `apps/web/src/shared/display.ts:26` `executionPhase`；`apps/web/src/features/runs/RunDetail.tsx:30` `RetainedEpisodes`、`:185` 执行阶段 | 取消运行只写 `status=cancelled`，此后 `Store.update` 拒绝改动终态运行，`phase` 停在取消时的值；`recover()` 标记失败的运行同理。`executionPhase` 只要 `phase` 非空且不是 queued 就优先显示 phase，评测中取消的 LIBERO 运行详情会一直显示“执行阶段：原生评测”。同时 `present_native_run` 现在为所有原生基准的取消和失败尝试读回已保存回合，`RetainedEpisodes` 却固定写“完整原生评测结果尚未发布”，而这类尝试永远不会发布。终态运行应显示终态或尝试台账中的阶段，并说明只保留了已保存的回合。 | `ece97af1..7dbfc86a` |
| R-313 | 次要 | 代码核对 | `apps/web/src/App.tsx:213` 运行详情轮询 | 本轮把“运行已终态且本次没有新日志就停止轮询”从 RoboCasa 扩展到所有运行。取消原生运行时，状态先变为 cancelled，工作线程随后才经 `_phase` 直接写入“正在回收执行资源”和“原生执行已结束”。回收策略进程超过一个轮询间隔（2 秒）时，中间一次空结果就让详情停止刷新，之后的平台事件要手动刷新才可见。原生运行应在阶段到达 finished 前继续轮询，或在终态后再轮询几次。 | `ece97af1..7dbfc86a` |
| R-314 | 次要 | 代码核对 | `local_platform/runs/presentation.py:129` `present_native_run`；`local_platform/runs/live_episodes.py:171` `live_video` | 运行历史每 5 秒轮询一次，列表中每个没有正式案例的非 RoboCasa 原生运行都会调用 `live_progress`，包括全部历史取消和失败尝试：每次都打开 `processes.json`，读取整份回合日志或解析最多 4 MiB 的 ManiSkill、RoboDojo 结果文件，没有缓存。RoboCasa 的同类读取已用 `ReadCache` 按文件状态缓存。`live_video` 对带摘要的录像在每个请求上全量计算 SHA-256，浏览器拖动进度条产生的每个 Range 请求都会重读整段录像。已结束尝试的读取结果可按文件状态缓存，录像摘要可按 inode、大小和修改时间只校验一次。 | `ece97af1..7dbfc86a` |
| R-318 | 次要 | 代码核对 | `local_platform/runs/manager.py:575` `Manager.delete`；`local_platform/native/execution_service.py:541` `assert_stopped` | 现在可以直接删除已结束的原生运行，删除前在持有全局 `proc_lock` 时调用 `assert_stopped`。它在进程登记的归属不符或旧监督进程仍存活时抛 `RuntimeError`，登记格式不对时 `reap_owned_processes` 抛 `ValueError`；应用没有对应的异常处理，删除接口返回 500，而不是可重试的 409。`reap_owned_processes` 还会遍历 `/proc` 下所有进程的文件描述符，并为残留进程最多等待 5 秒，这期间调度、取消等需要 `proc_lock` 的操作都要等待。回收检查应放到锁外，并把上述异常转换成 409。 | `0748f799..831a7da4` |
