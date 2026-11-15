# 结构重构与重测准备（2026-11-15）

起点为已核验远程 `main@5f205cb7`。普通 fetch 因既有损坏的内部
`refs/codex/turn-diffs/checkpoints` 失败；`ls-remote` 核对远程 SHA，本地对象与
线性历史完整，按版本管理的恢复流程快进。内部引用保持原状。

用户明确授权完成剩余重构，并退役 `.local-data` 中的过往运行和测试数据，未来
全面重测。这个决定替代旧计划中“为了保留既有资格暂缓修改公共代码”的限制。
本轮代码回归不代表正式模型前向、仿真闭环、LeRobot 读回或完整基准成绩。

## 代码范围

- 21 个顶层模块和 8 个跨领域模块归入 `native`、`models`、`benchmarks`、`evaluation` 和 `runs`，
  导入、子进程模块名和明确的身份文件清单同步更新。
- 公共租约、JSON、进程环境、模型资格生命周期、策略错误/RNG 校验与文件校验
  下沉至原生共享层，RoboCasa 不再继承 RoboTwin 注册表，Simpler 不再借用
  RoboDojo 的文件校验实现。共享源码继续纳入资格和 preflight。
- 生成 worker 只绑定公共执行核心；所选 provider 在导入前独立核验。provider
  记录自身实现、参数表与导入的共享原生依赖，拒绝旧冻结身份和变化的代码。
- ManiSkill 的 12 组有限官方源、9 组同语义重放循环、11 组 PPO 加载/形状检查
  合并为共享实现。PushT、RollBall 和双臂等实际不同的控制/初态语义继续显式保存。
- App 拆出运行历史、创建、批次、详情、结果、轨迹和系统面板；测试加载器直接
  运行拆出的组件。124 个重复测试函数整理成 38 组参数化合同，断言保持，包含
  MimicGen fixture 的三个实际参数分支。共享 fixture 采用明确名称。
- 测试启用全部 pyflakes 规则、严格 native/gpu/egl 标记。标记用于选择，不自动
  将缺失环境改为通过。验收索引检查新增文件的命名、日期和 200 KiB 上限。

## 目录与历史

95 篇文档按 guides/design/benchmarks/progress/records 分组；当前布局集中在
[工程目录](../../project-layout.md)，旧迁移经过移入[历史说明](project-layout-history.md)。
历史 JSON 保持原名与字节，长进度记录按阶段拆分并保留原章节锚点索引。

## 重测边界

旧模型/生成证据不改写为当前摘要，不沿用旧 READY 作为新代码验收。重新执行前
须更新模型绑定、正式重新验证模型、生成新的冻结计划并逐配方做 NATIVE_VALIDATION
及所需 LeRobot 写入读回。原始源、模型、运行环境和 Python 安装材料保留。

本轮验收见[代码回归](../../validation/validation-structure-refactor-20261115.json)、
[测试迁移映射](../../validation/validation-test-case-migration-20261115.json)和
[数据退役结果](../../validation/validation-local-data-retest-reset-20261115.json)；
完整正式原生重测明确留待后续。
CI 与可安装控制面包属于可选工程化，当前任务不改变安装入口或引入自动运行费用。

调度审计提出的资源预留、持久导出队列和 Kubernetes 执行器是后续功能工程，
本轮结构重构不把单机租约提升为这些尚未实现的能力。

## 验收结果

- 完整控制面回归：`8183 passed, 8 skipped`，365 秒；数据目录隔离在本轮临时目录。
  跳过项为独立 LIBERO 指标环境、6 个独立 LeRobot 写入/读回测试，以及已随旧数据
  退役的可选冻结 LIBERO 样本。具体名称和原因保存在代码回归 JSON。
- 前端构建通过；全部 24 个前端测试文件通过。保留原有大 chunk 提示，未增加拆包功能。
- 静态检查通过，134 篇 Markdown 无失效链接，新增验收文件的命名、日期及体积检查通过。
  `runners/maniskill.py` 原有无效 noqa 提示不影响结果，未为消除提示改变无关执行源码。
- 用独立 headless Chrome 检查运行历史、批次、环境配置、运行前检查四个页面的 DOM
  和截图；空实例与未检查的运行环境显示正确。此项只证明页面渲染，未执行真实模型任务。
- worker 和全部 78 个 provider 身份变化；旧 gate、冻结基线及历史验收 JSON 保持原字节。
  公共原生依赖变化和符号链接替换均有拒绝路径回归。

## 数据退役与本机状态

清理前停下空闲服务、核对宿主进程参数/工作目录/打开文件/映射，保存逐文件清单和
摘要；清理后恢复服务及原 CPU/GPU UUID 容量配置。运行、模型、数据集、生成记录均为 0，
准入队列和执行中任务均为 0。保留的旧模型绑定仅是重建输入，尚未取得新代码资格。

删除 109648 个旧文件、28811 个符号链接和 39824 个目录。1425 份归档环境/模型重复
文件已与正式保留副本核对摘要；独有控制器源迁入 `.runtimes/sources/`，Python 安装
材料迁入 `.cache/retired-native-synthesis-20261113`。官方源 `.local-data/source-replay/`
继续保留，旧轨迹、录像、数据库及旧验收负载已退役，不再宣称可读回。

清理后 `.local-data` 约 99.64 GiB（主要为官方源），`.cache` 约 153.81 GiB
（安装包、下载和可重建缓存），`.runtimes` 约 218.54 GiB（环境、源、资产与工具）。
三处合计实际分配空间减少约 41.5 GiB；`.local-data` 减少约 42.0 GiB，差额主要是
保留的安装材料迁入缓存。详细分层占用、清理清单摘要和保留边界见数据退役 JSON。

本轮生成的测试目录及独立浏览器临时目录另按清单清理；只保留压缩验收结果、四张
页面截图和必要审计清单。正式重测必须生成新证据，历史通过记录不作为新代码验收。

## 路径迁移清单

源码均以 `local_platform/` 为根；旧路径不保留转发模块。

| 原路径 | 现路径 |
| --- | --- |
| `benchmark_catalog.py` | `benchmarks/catalog.py` |
| `benchmark_context.py` | `benchmarks/context.py` |
| `benchmark_rpc.py` | `benchmarks/rpc.py` |
| `evaluation_limits.py` | `evaluation/limits.py` |
| `evaluation_results.py` | `evaluation/results.py` |
| `model_control.py` | `models/control.py` |
| `model_profiles.py` | `models/profiles.py` |
| `policy_client.py` | `models/policy_client.py` |
| `policy_runtime.py` | `models/policy_runtime.py` |
| `runtime_identity.py` | `native/runtime_identity.py` |
| `media.py` | `runs/media.py` |
| `media_api.py` | `runs/media_api.py` |
| `native_policy_invocation.py` | `native/policy_invocation.py` |
| `native_processes.py` | `native/processes.py` |
| `native_input_identity.py` | `native/input_identity.py` |
| `native_rpc_invocation.py` | `native/rpc_invocation.py` |
| `native_execution_service.py` | `native/execution_service.py` |
| `native_episode_media.py` | `native/episode_media.py` |
| `native_policy_rpc.py` | `native/policy_rpc.py` |
| `native_runtime_tools.py` | `native/runtime_tools.py` |
| `native_execution_api.py` | `native/execution_api.py` |
| `generation/dataset.py` | `data_assets/dataset.py` |
| `generation/export_summary.py` | `data_assets/export_summary.py` |
| `generation/service.py` | `generation_control/service.py` |
| `generation/api.py` | `generation_control/api.py` |
| `generation_control/models.py` | `generation/contracts.py` |
| `vla/profile.py` | `integration/native_profile.py` |
| `vla/checkpoint_bridge.py` | `integration/checkpoint_mapping.py` |
| `generation/libero_registry_validation.py` | `generation_control/libero_registry_validation.py` |

文档路径以仓库根为准；历史 JSON 的路径保留原字节。

| 原路径 | 现路径 |
| --- | --- |
| `docs/model-version-inference.md` | `docs/guides/model-version-inference.md` |
| `docs/robotwin-demonstration-augmentation.md` | `docs/benchmarks/robotwin-demonstration-augmentation.md` |
| `docs/protocol-case-execution.md` | `docs/guides/protocol-case-execution.md` |
| `docs/native-synthesis-capabilities.md` | `docs/guides/native-synthesis-capabilities.md` |
| `docs/generic-policy-io.md` | `docs/guides/generic-policy-io.md` |
| `docs/native-evaluation-review-handoff.md` | `docs/records/2026-11/native-evaluation-review-handoff.md` |
| `docs/robocasa-source-generation.md` | `docs/benchmarks/robocasa-source-generation.md` |
| `docs/resource-dataset-consumption.md` | `docs/guides/resource-dataset-consumption.md` |
| `docs/teleoperation-scope.md` | `docs/design/teleoperation-scope.md` |
| `docs/generation-campaigns.md` | `docs/guides/generation-campaigns.md` |
| `docs/generation-libero-registry.md` | `docs/benchmarks/generation-libero-registry.md` |
| `docs/local-development.md` | `docs/guides/local-development.md` |
| `docs/native-demonstration-augmentation.md` | `docs/guides/native-demonstration-augmentation.md` |
| `docs/generation-route-index.md` | `docs/guides/generation-route-index.md` |
| `docs/robocasa-mimicgen-support-matrix.md` | `docs/benchmarks/robocasa-mimicgen-support-matrix.md` |
| `docs/dataset-composition.md` | `docs/guides/dataset-composition.md` |
| `docs/algorithm-benchmark-integration.md` | `docs/benchmarks/algorithm-benchmark-integration.md` |
| `docs/robocasa-current-frame-generation.md` | `docs/benchmarks/robocasa-current-frame-generation.md` |
| `docs/resource-files.md` | `docs/guides/resource-files.md` |
| `docs/data-capture.md` | `docs/guides/data-capture.md` |
| `docs/asset-inspection.md` | `docs/guides/asset-inspection.md` |
| `docs/runtime-layout.md` | `docs/guides/runtime-layout.md` |
| `docs/native-task-engine-ports.md` | `docs/guides/native-task-engine-ports.md` |
| `docs/protocol-plan-workbench.md` | `docs/design/protocol-plan-workbench.md` |
| `docs/generation-resume-20261024.md` | `docs/records/2026-11/generation-resume-20261024.md` |
| `docs/scene-composition.md` | `docs/guides/scene-composition.md` |
| `docs/data-workspace.md` | `docs/guides/data-workspace.md` |
| `docs/libero-pi05-official-regression.md` | `docs/benchmarks/libero-pi05-official-regression.md` |
| `docs/robotwin-generation-support.md` | `docs/benchmarks/robotwin-generation-support.md` |
| `docs/maniskill-native-evaluation.md` | `docs/benchmarks/maniskill-native-evaluation.md` |
| `docs/asset-task-scene-management.md` | `docs/design/asset-task-scene-management.md` |
| `docs/generation-batch-workbench.md` | `docs/guides/generation-batch-workbench.md` |
| `docs/native-provider-layout.md` | `docs/guides/native-provider-layout.md` |
| `docs/robocasa-wave2-generation.md` | `docs/benchmarks/robocasa-wave2-generation.md` |
| `docs/resource-native-trials.md` | `docs/guides/resource-native-trials.md` |
| `docs/generation-layout.md` | `docs/guides/generation-layout.md` |
| `docs/robocasa-native-execution.md` | `docs/benchmarks/robocasa-native-execution.md` |
| `docs/generation-libero-suite-replay.md` | `docs/benchmarks/generation-libero-suite-replay.md` |
| `docs/mimicgen-binding-repair.md` | `docs/records/2026-11/mimicgen-binding-repair.md` |
| `docs/robotwin-bilateral-execution.md` | `docs/benchmarks/robotwin-bilateral-execution.md` |
| `docs/platform-navigation-goals.md` | `docs/design/platform-navigation-goals.md` |
| `docs/benchmark-owned-execution.md` | `docs/benchmarks/benchmark-owned-execution.md` |
| `docs/robotwin-native-engine-ports.md` | `docs/benchmarks/robotwin-native-engine-ports.md` |
| `docs/generation-checkpoint-20261027-quota.md` | `docs/records/2026-11/generation-checkpoint-20261027-quota.md` |
| `docs/generation-source-replay.md` | `docs/guides/generation-source-replay.md` |
| `docs/protocol-result-comparison.md` | `docs/guides/protocol-result-comparison.md` |
| `docs/model-rollout-collection.md` | `docs/guides/model-rollout-collection.md` |
| `docs/robotwin-adjust-semantic-identity.md` | `docs/benchmarks/robotwin-adjust-semantic-identity.md` |
| `docs/generation-catalog-cache.md` | `docs/guides/generation-catalog-cache.md` |
| `docs/official-data-acquisition.md` | `docs/guides/official-data-acquisition.md` |
| `docs/model-training.md` | `docs/guides/model-training.md` |
| `docs/simpler-native-evaluation.md` | `docs/benchmarks/simpler-native-evaluation.md` |
| `docs/native-data-capture.md` | `docs/guides/native-data-capture.md` |
| `docs/data-generation-scope.md` | `docs/design/data-generation-scope.md` |
| `docs/maniskill-ycb-generation.md` | `docs/benchmarks/maniskill-ycb-generation.md` |
| `docs/native-synthesis-handoff.md` | `docs/records/2026-11/native-synthesis-handoff.md` |
| `docs/runtime-gpu-repair.md` | `docs/records/2026-11/runtime-gpu-repair.md` |
| `docs/robocasa-registry-generation.md` | `docs/benchmarks/robocasa-registry-generation.md` |
| `docs/native-synthesis-validation.md` | `docs/guides/native-synthesis-validation.md` |
| `docs/data-generation-acceptance-policy.md` | `docs/guides/data-generation-acceptance-policy.md` |
| `docs/composed-evaluation-plans.md` | `docs/design/composed-evaluation-plans.md` |
| `docs/evaluation-protocol-catalog.md` | `docs/guides/evaluation-protocol-catalog.md` |
| `docs/data-retention.md` | `docs/guides/data-retention.md` |
| `docs/data-generation.md` | `docs/guides/data-generation.md` |
| `docs/online-rl-simulation-scope.md` | `docs/design/online-rl-simulation-scope.md` |
| `docs/scheduling-deployment-audit.md` | `docs/design/scheduling-deployment-audit.md` |
| `docs/benchmarks.md` | `docs/benchmarks/benchmarks.md` |
| `docs/native-synthesis-progress.md` | `docs/progress/native-synthesis-progress.md` |
| `docs/validation-local.md` | `docs/guides/validation-local.md` |
| `docs/validation-generation-display-cache-20261026.md` | `docs/records/2026-11/validation-generation-display-cache-20261026.md` |
| `docs/structure-cleanup.md` | `docs/records/2026-11/structure-cleanup.md` |
| `docs/maniskill-so100-generation.md` | `docs/benchmarks/maniskill-so100-generation.md` |
| `docs/composed-tasks.md` | `docs/guides/composed-tasks.md` |
| `docs/data-generation-progress.md` | `docs/progress/data-generation-progress.md` |
| `docs/structure-improvement-plan.md` | `docs/design/structure-improvement-plan.md` |
| `docs/benchmark-evaluation-scope.md` | `docs/design/benchmark-evaluation-scope.md` |
| `docs/native-evaluation-acceptance.md` | `docs/guides/native-evaluation-acceptance.md` |
| `docs/visualization.md` | `docs/guides/visualization.md` |
| `docs/native-modules-progress.md` | `docs/progress/native-modules-progress.md` |
| `docs/generation-data-management.md` | `docs/design/generation-data-management.md` |
| `docs/data-generation-benchmark-plan.md` | `docs/design/data-generation-benchmark-plan.md` |
| `docs/generation-providers.md` | `docs/guides/generation-providers.md` |
| `docs/robodojo-native-readiness.md` | `docs/benchmarks/robodojo-native-readiness.md` |
| `docs/model-generation-history.md` | `docs/guides/model-generation-history.md` |
| `docs/validation-runtime-display-snapshot-20261026.md` | `docs/records/2026-11/validation-runtime-display-snapshot-20261026.md` |
| `docs/validation-generation-display-process-20261027.md` | `docs/records/2026-11/validation-generation-display-process-20261027.md` |
| `docs/validation-generation-display-io-20261027.md` | `docs/records/2026-11/validation-generation-display-io-20261027.md` |
| `docs/local-execution-capacity.md` | `docs/guides/local-execution-capacity.md` |
| `docs/resource-model-evaluation.md` | `docs/guides/resource-model-evaluation.md` |
| `docs/storage-layout-20261113.md` | `docs/records/2026-11/storage-layout-20261113.md` |
| `docs/structure-review-20261115.md` | `docs/records/2026-11/structure-review-20261115.md` |
| `docs/generation-robotwin-semantic-roles.md` | `docs/benchmarks/generation-robotwin-semantic-roles.md` |
| `docs/asset-capability-cards.md` | `docs/guides/asset-capability-cards.md` |
| `docs/platform-first-three-goals.md` | `docs/design/platform-first-three-goals.md` |
| `docs/vla-models.md` | `docs/guides/vla-models.md` |
