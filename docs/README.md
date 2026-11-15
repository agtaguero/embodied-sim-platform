# 文档导航

- [当前工程布局](project-layout.md)：代码、环境与数据职责的唯一总览。
- [本轮结构重构与重测准备](records/2026-11/structure-refactor-20261115.md)：变更、验证与旧数据退役。
- [验收资料索引](validation/README.md)：历史命名保留及新增文件检查。

- [当前运行环境布局与独立性](guides/runtime-layout.md)：envs/sources/overlays 分层、独立环境、
  离线依赖复用、缓存去重以及带账本的迁移与恢复。

## 功能规划（逐项确认）

- [数据合成工作区](guides/data-workspace.md)：新建生成、统一任务、数据集与来源管理四个入口，固定版本详情、历史归属与父关系核对。
- [任务级数据生产路线索引](guides/generation-route-index.md)：统一查找专家、模型、扩增及已有数据入口，保留任务级证据、阻塞与用户暂缓状态。
- [模型采集历史说明](guides/model-generation-history.md)：已退役接口的历史记录；旧数据仍可在数据集页面读回。
- [统一数据生产批次工作台](guides/generation-batch-workbench.md)：组合已有冻结子计划，管理有限累计预算、控制权、取消收尾、持久恢复与分单位产量；真实混合批次、双专家并发及模型取消重启恢复已验收并合入主线，见[验收记录](validation/validation-generation-batch-workbench-20261102.json)。

- [资源原生试运行](guides/resource-native-trials.md)：首个 MuJoCo + Panda 模板的实际配置范围、完整初态与执行身份、试运行 API 和容器迁移边界。
- [资产交互预览与原生检查](guides/asset-inspection.md)：MJCF/URDF 实际加载、短步诊断、紧凑网格预览及 GLB 本地材质支持范围。
- [场景可视编辑与原生组合](guides/scene-composition.md)：固定资产组合、三维位姿与配置编辑、实际 MuJoCo 编译、短步诊断和版本边界。
- [组合任务与可恢复实例](guides/composed-tasks.md)：真实模型绑定、初始化、完整状态保存与恢复，以及独立的配置试运行证据。
- [固定实例数据生成与托管数据资产](guides/resource-dataset-consumption.md)：真实初态恢复、专家轨迹、发布核验、来源划分与独立读回。
- [固定实例真实模型采集](guides/model-rollout-collection.md)：独立采集计划、成功与正常失败轨迹、数据资产检查、双相机回放和完整交付；本地串行。
- [固定官方数据原文件获取](guides/official-data-acquisition.md)：固定来源、累计预算、断点获取、独立格式检查与原文件读回；不以格式通过代替原生任务成功。
- [托管数据集组合与交付](guides/dataset-composition.md)：固定任务/profile 兼容检查、实际数组去重、父来源保护、独立发布与真实数据读回。
- [固定实例的真实模型评测](guides/resource-model-evaluation.md)：恢复原生初态、双相机观测、模型动作闭环、冻结计划与可恢复批次。
- [官方协议目录与案例计划](guides/evaluation-protocol-catalog.md)：固定来源、完整与子集案例、协议差异和明确的原生执行缺口。
- [π0.5 的 LIBERO 作者入口回归](benchmarks/libero-pi05-official-regression.md)：固定作者源码、独立仿真环境和四套件 2,000 回合的结果对比口径。
- [Benchmark 官方规则与模型适配边界](benchmarks/benchmark-owned-execution.md)：各基准拥有的执行条件、LIBERO 原生串行任务会话及中断恢复规则。
- [固定协议计划与任务集工作台](design/protocol-plan-workbench.md)：保存、复制、归档、案例分页与完整导出，保留历史版本和全部缺项。
- [模型版本与独立推理接入](guides/model-version-inference.md)：仅三个算法入口，固定版本、部署修订、真实 I/O 准入、独立会话及原生评测。
- [固定协议案例的真实执行](guides/protocol-case-execution.md)：精确保存初态与种子、模型绑定、原生结果、持久尝试和取消恢复。
- [冻结协议执行结果比较](guides/protocol-result-comparison.md)：完整分母、实际条件核对、持久重试历史与同快照报告下载。
- [组合评测计划](design/composed-evaluation-plans.md)：多个模型版本与协议的独立成员、冻结定义、可恢复组合运行、部分执行和完整导出。
- [本地执行容量与所有权](guides/local-execution-capacity.md)：持久预算、排他与共享租约、控制面接管、取消收尾和首个 Panda 双任务并发范围。
- [RoboDojo 原生接入前提](benchmarks/robodojo-native-readiness.md)：按用户要求暂缓接入、下载与原生验证；保留环境及失败证据，不改宿主驱动，待用户明确恢复。
- [RoboTwin 双臂原生执行](benchmarks/robotwin-bilateral-execution.md)：新版串行规则、候选账本、资格队列与独立工作台；真实Easy/Hard回合、取消/重启/恢复及主线集成已验收，不代表完整长测成绩。
- [RoboCasa 原生评测与恢复边界](benchmarks/robocasa-native-execution.md)：v3原始 evaluator、独立策略进程、整段重试及开发验证范围；v2执行入口与核心已退役。
- [前三项功能实施目标](design/platform-first-three-goals.md)：首批本地G1–G4已验证，见[总体收口](validation/validation-first-three-local-closeout-20261102.json)；训练、PICO遥操为下一阶段，五项本地功能完成后再实施容器化与K8s。
- [前三项功能的导航与资源关系改进](design/platform-navigation-goals.md)：U0–U4 分步目标；三个业务入口、独立二级页面、固定版本关系及页面验收。
- [资产与任务场景管理](design/asset-task-scene-management.md)：已讨论的功能范围、随机化与实例、引擎适配及模块边界；属于目标设计，不代表全部已实现。
- [多开源 Benchmark 模型评测](design/benchmark-evaluation-scope.md)：官方协议、完整与子集评测、多本体、并行执行及结果复现；当前仅三个算法，RoboDojo用户暂缓，更多引擎/模板及全量长测另行推进。
- [数据合成与数据集管理](design/data-generation-scope.md)：四条数据路线、官方数据集独立标记、官方与自定义范围、并行生产及质量和版本管理；各 Benchmark 仅接入自身明确支持的能力。
- [训练平台对接与大规模并行仿真交互](design/online-rl-simulation-scope.md)：面向现有训练平台的在线 RL 动作与观测交互、批量环境、会话资源及运行监控；推理和模型更新由训练侧负责，不含离线训练。
- [遥操设备接入与示范采集](design/teleoperation-scope.md)：PICO 头显与双手柄必需支持、型号待定；控制标定、头显内反馈、状态管理及示范交付，裸手追踪与动捕为可选能力。

## 当前工作台

- [资产能力卡片与固定版本缩略图](guides/asset-capability-cards.md)：资产子类型筛选、固定适配、历史阶段与当前依赖区分、摘要核验后的几何缩略图；19项真实页面与4项主线冒烟通过，已合入主线并完成清理。
- [资源文件存储与静态检查](guides/resource-files.md)：实际文件上传、固定版本读回、有限静态检查、受引用保护的字节回收与崩溃恢复。

- [工程目录与路径约定](project-layout.md)：文件放置、路径迁移和本机数据边界；[Home 依赖收口与恢复](records/2026-11/project-layout-history.md#home-依赖收口与恢复2026-11-03)记录工程内 Python、工具、资产、缓存及系统依赖边界。
- [Git 版本管理](version-control.md)：本地分支、提交范围、验证和远程同步约定。
- [五套基准接入](benchmarks/benchmarks.md)：当前任务范围、依赖、源码和资产要求。
- [模型与 Benchmark 接入](benchmarks/algorithm-benchmark-integration.md)：评测协议、接口和兼容性。
- [数据合成与示范扩增](guides/data-generation.md)：生成作业、真实轨迹合同、示范导入、MuJoCo / Isaac Sim 绑定及逐任务覆盖路线。
- [批量数据生产](guides/generation-campaigns.md)：有预算的多批次派发、断点恢复和多服务节点部署边界。
- [数据合成后续推进记录](progress/data-generation-progress.md)：逐项完成条件、实施安排与验收范围。
- [数据导出与保留管理](design/generation-data-management.md)：HDF5、受约束的 robomimic 离线布局、动作映射、保留预览和安全删除。
- [原生示范采集](guides/data-capture.md)：Portable MuJoCo 的键鼠、手柄与外部设备输入协议。
- [官方示范重放](guides/generation-source-replay.md)：固定官方来源、原生动作重放、有限候选和同源划分保护。
- [LIBERO 全任务来源登记](benchmarks/generation-libero-registry.md)：固定 130 任务映射、分阶段断点下载和独立 2→20 原生验收；登记不代表可用。
- [ManiSkill 原生扩增](guides/native-demonstration-augmentation.md)、[RoboTwin 原生扩增](benchmarks/robotwin-demonstration-augmentation.md)：逐任务的源语义、对象参考系变换、恢复边界和原生验收。
- [本地开发](guides/local-development.md)：启动、配置及历史开发说明；注意各节的版本适用范围。
- [公开 VLA 模型](guides/vla-models.md)：权重、验证和原模型对照协议。
- [模型训练](guides/model-training.md)、[可视化](guides/visualization.md)：包含前期阶段记录，支持范围以项目 README 为准。

## 专题、进度与阶段记录

以下文档此前没有从本页列出；按主题补全索引，内容不变。带日期的记录描述当时状态，当前范围以各分组的现行说明为准。

### 工程、环境与数据保留

- [数据保留与运行实例](guides/data-retention.md)：当前平台实例、共享官方源、验证资料与退役归档的入口和保留规则。
- [清理后存储结构（2026-11-13）](records/2026-11/storage-layout-20261113.md)：常驻实例、官方源、安装材料与运行环境的职责和体积来源。
- [工程结构改进计划](design/structure-improvement-plan.md)：结构评审 10 项改进的完成状态，以及剩余事项的现状、约束、做法与需要用户决定的事项。
- [工程结构评审与低风险整理（2026-11-15）](records/2026-11/structure-review-20261115.md)：结构问题清单、已实施的导航/静态检查/约定，第二轮的测试按后端领域分包、前端分目录与测试间环境泄漏修正，以及 CI 等暂缓事项。
- [工程精简与控制面分层（2026-11-13）](records/2026-11/structure-cleanup.md)：`server.py` 拆分、控制面归组及暂缓的原生迁移。
- [生成模块局部整理（2026-11-13）](guides/generation-layout.md)、[独立原生 provider 分批整理](guides/native-provider-layout.md)、[MimicGen 小范围输入修复与整理](records/2026-11/mimicgen-binding-repair.md)：按身份依赖分批迁移的范围与验收。
- [固定环境修复与双卡执行](records/2026-11/runtime-gpu-repair.md)：2026-11-14 至 11-15 的环境修复、双卡执行及验证。
- [调度、部署与 LeRobot v3 审计](design/scheduling-deployment-audit.md)：可变资源与后续 Kubernetes 部署的差距和实施顺序。

### 评测接入、验收与交接

- [算法与原生 Benchmark 接口](guides/generic-policy-io.md)：按检查点、机器人、观测和动作语义登记的组合。
- [新版评测验收清单](guides/native-evaluation-acceptance.md)：第一阶段十项要求的证据定位与剩余工作。
- [原生评测与数据合成改造进度](progress/native-modules-progress.md)、[评测改造暂停交接](records/2026-11/native-evaluation-review-handoff.md)：执行 ID、队列接续点与暂停时状态。
- [ManiSkill 原生 PPO 评测接入](benchmarks/maniskill-native-evaluation.md)、[Simpler 原生 Octo 接入进度](benchmarks/simpler-native-evaluation.md)：各基准接入边界与未授予的准入。

### 数据合成：规划、政策与公共机制

- [官方数据生成接入计划与阶段 goal](design/data-generation-benchmark-plan.md)、[数据生成验收政策](guides/data-generation-acceptance-policy.md)：2026-10-28 起的阶段安排与准入规则。
- [数据生成器登记与执行身份](guides/generation-providers.md)、[生成目录的字节校验与解析缓存](guides/generation-catalog-cache.md)：provider 注册、源码身份与展示缓存。
- [LeRobot v3 数据导出](lerobot-export.md)、[原生 benchmark 示范采集](guides/native-data-capture.md)。
- [G2 原生合成能力范围](guides/native-synthesis-capabilities.md)、[原生合成验收入口](guides/native-synthesis-validation.md)、[原生任务的引擎适配](guides/native-task-engine-ports.md)。
- [G2 原生数据合成改造进度](progress/native-synthesis-progress.md)、[原生数据合成并行交接](records/2026-11/native-synthesis-handoff.md)。

### 数据合成：按基准

- RoboCasa：[官方示范重放](benchmarks/robocasa-source-generation.md)、[多来源原生重放](benchmarks/robocasa-registry-generation.md)、[第二批八来源](benchmarks/robocasa-wave2-generation.md)、[同帧采样与控制器原点修复](benchmarks/robocasa-current-frame-generation.md)、[官方 MimicGen 支持矩阵与 G2 批次](benchmarks/robocasa-mimicgen-support-matrix.md)。
- LIBERO：[跨 suite 官方示范重放](benchmarks/generation-libero-suite-replay.md)。
- ManiSkill：[SO100 原生专家数据生成](benchmarks/maniskill-so100-generation.md)、[YCB 几何规划器](benchmarks/maniskill-ycb-generation.md)。
- RoboTwin：[官方专家生成边界与验收接续](benchmarks/robotwin-generation-support.md)、[原版资产跨引擎重放](benchmarks/robotwin-native-engine-ports.md)、[adjust_bottle 语义资产绑定](benchmarks/robotwin-adjust-semantic-identity.md)、[randomized 语义录制](benchmarks/generation-robotwin-semantic-roles.md)。

### 阶段检查点与专项验证记录

- [数据合成暂停与接续记录](records/2026-11/generation-resume-20261024.md)、[额度收尾检查点（2026-10-27）](records/2026-11/generation-checkpoint-20261027-quota.md)。
- [运行环境展示与严格检查分离](records/2026-11/validation-runtime-display-snapshot-20261026.md)、[配方历史展示缓存](records/2026-11/validation-generation-display-cache-20261026.md)、[展示缓存磁盘等待修复](records/2026-11/validation-generation-display-io-20261027.md)、[目录后台扫描隔离验证](records/2026-11/validation-generation-display-process-20261027.md)。

## 验收与历史材料

- [JSON 验收报告](validation)：集中保存已有验证结果，报告内容保持原样。
- [工程运行依赖迁移记录](validation/validation-self-contained-runtime-20261103.json)：Python、工具、资产和缓存迁入工程；记录隔离 home 的核心验证、回归结果、恢复材料及未覆盖范围。
- [RoboCasa MimicGen 资产本地化与待重验记录](validation/validation-mimicgen-runtime-localization-20261103.json)：资产内容全量核对、42个清单绑定更新；43项正式生成资格按用户限定范围保留为待重验，历史证据另存原字节。
- [运行记录管理验证](validation/validation-run-history.json)：分页、联删、完整回归与本地服务重启检查。
- [早期本地验证说明](guides/validation-local.md)。
- [历史参考工程退役与恢复](records/2026-11/project-layout-history.md#历史参考工程退役)：早期设计、SDK、部署与合同联调保留在 Git 检查点中。
- [协议文件](../contracts)：原有 RPC 和历史合同描述。

文档截图在 `assets/`。2026-11-15 之前的本机运行与测试负载已退役；当前实例、
官方源及本轮必要审计材料的保留边界见[当前工程布局](project-layout.md)。

## 放置与命名约定

本节约束 2026-11-15 之后新增的文档与验收资料。已有验收 JSON 保持原名和原位置：代码
（如 `local_platform/generation/capture_catalog.py`）、`config/generation/capability-gate.json`、
测试基线和历史报告按原路径引用它们，改名或移动需要按身份和证据规则另行评估。

**文档（`docs/**/*.md`）**

- 每篇新文档都要从本页对应分组链接；`tests/tooling/test_doc_links.py` 检查没有遗漏，并检查所有
  Markdown 相对链接和标题锚点（也可运行 `scripts/dev/static_checks.sh`）。
- 按用途命名：现行说明用 `<领域>-<主题>.md`；范围与规划用 `-scope`、`-plan`、`-goals`
  后缀；进度与交接用 `-progress`、`-handoff` 后缀；一次性阶段记录在文件名末尾加
  `-YYYYMMDD`，正文写明基点提交和适用范围。
- 现行说明只写当前状态，迁移经过放入阶段记录并互相链接，避免同一事实在多篇文档中各自更新。
- 进度文档超过约 1,000 行时结束当前阶段，新阶段另建文件，旧文件末尾链接到新文件。

**验收资料（`docs/validation/`）**

- 验收结果命名为 `validation-<领域>-<主题>-YYYYMMDD.json`；计划、基线、状态等非结果
  资料命名为 `<领域>-<主题>-<plan|baseline|status>-YYYYMMDD.json`。
- 只保存精简结论、命令、摘要和逐项状态，单文件原则上不超过 200 KB；逐帧、逐文件明细
  放在 `.local-data/` 的对应目录，报告中记录路径和 SHA-256。
- 报告写入后不回写；新的执行结果另存新报告。
