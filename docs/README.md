# 文档导航

- [当前运行环境布局与独立性](runtime-layout.md)：envs/sources/overlays 分层、独立环境、
  离线依赖复用、缓存去重以及带账本的迁移与恢复。

## 功能规划（逐项确认）

- [数据合成工作区](data-workspace.md)：新建生成、统一任务、数据集与来源管理四个入口，固定版本详情、历史归属与父关系核对。
- [任务级数据生产路线索引](generation-route-index.md)：统一查找专家、模型、扩增及已有数据入口，保留任务级证据、阻塞与用户暂缓状态。
- [模型采集计划历史](model-generation-history.md)：全部历史的分页与筛选、独立加载及所选详情，沿用现有冻结计划和采集账本。
- [统一数据生产批次工作台](generation-batch-workbench.md)：组合已有冻结子计划，管理有限累计预算、控制权、取消收尾、持久恢复与分单位产量；真实混合批次、双专家并发及模型取消重启恢复已验收并合入主线，见[验收记录](validation/validation-generation-batch-workbench-20261102.json)。

- [资源原生试运行](resource-native-trials.md)：首个 MuJoCo + Panda 模板的实际配置范围、完整初态与执行身份、试运行 API 和容器迁移边界。
- [资产交互预览与原生检查](asset-inspection.md)：MJCF/URDF 实际加载、短步诊断、紧凑网格预览及 GLB 本地材质支持范围。
- [场景可视编辑与原生组合](scene-composition.md)：固定资产组合、三维位姿与配置编辑、实际 MuJoCo 编译、短步诊断和版本边界。
- [组合任务与可恢复实例](composed-tasks.md)：真实模型绑定、初始化、完整状态保存与恢复，以及独立的配置试运行证据。
- [固定实例数据生成与托管数据资产](resource-dataset-consumption.md)：真实初态恢复、专家轨迹、发布核验、来源划分与独立读回。
- [固定实例真实模型采集](model-rollout-collection.md)：独立采集计划、成功与正常失败轨迹、数据资产检查、双相机回放和完整交付；本地串行。
- [固定官方数据原文件获取](official-data-acquisition.md)：固定来源、累计预算、断点获取、独立格式检查与原文件读回；不以格式通过代替原生任务成功。
- [托管数据集组合与交付](dataset-composition.md)：固定任务/profile 兼容检查、实际数组去重、父来源保护、独立发布与真实数据读回。
- [固定实例的真实模型评测](resource-model-evaluation.md)：恢复原生初态、双相机观测、模型动作闭环、冻结计划与可恢复批次。
- [官方协议目录与案例计划](evaluation-protocol-catalog.md)：固定来源、完整与子集案例、协议差异和明确的原生执行缺口。
- [π0.5 的 LIBERO 作者入口回归](libero-pi05-official-regression.md)：固定作者源码、独立仿真环境和四套件 2,000 回合的结果对比口径。
- [Benchmark 官方规则与模型适配边界](benchmark-owned-execution.md)：各基准拥有的执行条件、LIBERO 原生串行任务会话及中断恢复规则。
- [固定协议计划与任务集工作台](protocol-plan-workbench.md)：保存、复制、归档、案例分页与完整导出，保留历史版本和全部缺项。
- [模型版本与独立推理接入](model-version-inference.md)：仅三个算法入口，固定版本、部署修订、真实 I/O 准入、独立会话及原生评测。
- [固定协议案例的真实执行](protocol-case-execution.md)：精确保存初态与种子、模型绑定、原生结果、持久尝试和取消恢复。
- [冻结协议执行结果比较](protocol-result-comparison.md)：完整分母、实际条件核对、持久重试历史与同快照报告下载。
- [组合评测计划](composed-evaluation-plans.md)：多个模型版本与协议的独立成员、冻结定义、可恢复组合运行、部分执行和完整导出。
- [本地执行容量与所有权](local-execution-capacity.md)：持久预算、排他与共享租约、控制面接管、取消收尾和首个 Panda 双任务并发范围。
- [RoboDojo 原生接入前提](robodojo-native-readiness.md)：按用户要求暂缓接入、下载与原生验证；保留环境及失败证据，不改宿主驱动，待用户明确恢复。
- [RoboTwin 双臂原生执行](robotwin-bilateral-execution.md)：新版串行规则、候选账本、资格队列与独立工作台；真实Easy/Hard回合、取消/重启/恢复及主线集成已验收，不代表完整长测成绩。
- [RoboCasa 原生执行与恢复边界](robocasa-native-execution.md)：v2完整计划、三相机12维π0.5与独立种子流；run3历史与run4失败保留；有限同状态重绘后的run5有界闭环、最终main新资格与保留/页面复核已通过；完整长测另行记录。
- [前三项功能实施目标](platform-first-three-goals.md)：首批本地G1–G4已验证，见[总体收口](validation/validation-first-three-local-closeout-20261102.json)；训练、PICO遥操为下一阶段，五项本地功能完成后再实施容器化与K8s。
- [前三项功能的导航与资源关系改进](platform-navigation-goals.md)：U0–U4 分步目标；三个业务入口、独立二级页面、固定版本关系及页面验收。
- [资产与任务场景管理](asset-task-scene-management.md)：已讨论的功能范围、随机化与实例、引擎适配及模块边界；属于目标设计，不代表全部已实现。
- [多开源 Benchmark 模型评测](benchmark-evaluation-scope.md)：官方协议、完整与子集评测、多本体、并行执行及结果复现；当前仅三个算法，RoboDojo用户暂缓，更多引擎/模板及全量长测另行推进。
- [数据合成与数据集管理](data-generation-scope.md)：四条数据路线、官方数据集独立标记、官方与自定义范围、并行生产及质量和版本管理；各 Benchmark 仅接入自身明确支持的能力。
- [训练平台对接与大规模并行仿真交互](online-rl-simulation-scope.md)：面向现有训练平台的在线 RL 动作与观测交互、批量环境、会话资源及运行监控；推理和模型更新由训练侧负责，不含离线训练。
- [遥操设备接入与示范采集](teleoperation-scope.md)：PICO 头显与双手柄必需支持、型号待定；控制标定、头显内反馈、状态管理及示范交付，裸手追踪与动捕为可选能力。

## 当前工作台

- [资产能力卡片与固定版本缩略图](asset-capability-cards.md)：资产子类型筛选、固定适配、历史阶段与当前依赖区分、摘要核验后的几何缩略图；19项真实页面与4项主线冒烟通过，已合入主线并完成清理。
- [资源文件存储与静态检查](resource-files.md)：实际文件上传、固定版本读回、有限静态检查、受引用保护的字节回收与崩溃恢复。

- [工程目录与路径约定](project-layout.md)：文件放置、路径迁移和本机数据边界；[Home 依赖收口与恢复](project-layout.md#home-依赖收口与恢复2026-11-03)记录工程内 Python、工具、资产、缓存及系统依赖边界。
- [Git 版本管理](version-control.md)：本地分支、提交范围、验证和远程同步约定。
- [五套基准接入](benchmarks.md)：当前任务范围、依赖、源码和资产要求。
- [模型与 Benchmark 接入](algorithm-benchmark-integration.md)：评测协议、接口和兼容性。
- [数据合成与示范扩增](data-generation.md)：生成作业、真实轨迹合同、示范导入、MuJoCo / Isaac Sim 绑定及逐任务覆盖路线。
- [批量数据生产](generation-campaigns.md)：有预算的多批次派发、断点恢复和多服务节点部署边界。
- [数据合成后续推进记录](data-generation-progress.md)：逐项完成条件、实施安排与验收范围。
- [数据导出与保留管理](generation-data-management.md)：HDF5、受约束的 robomimic 离线布局、动作映射、保留预览和安全删除。
- [原生示范采集](data-capture.md)：Portable MuJoCo 的键鼠、手柄与外部设备输入协议。
- [官方示范重放](generation-source-replay.md)：固定官方来源、原生动作重放、有限候选和同源划分保护。
- [LIBERO 全任务来源登记](generation-libero-registry.md)：固定 130 任务映射、分阶段断点下载和独立 2→20 原生验收；登记不代表可用。
- [ManiSkill 原生扩增](native-demonstration-augmentation.md)、[RoboTwin 原生扩增](robotwin-demonstration-augmentation.md)：逐任务的源语义、对象参考系变换、恢复边界和原生验收。
- [本地开发](local-development.md)：启动、配置及历史开发说明；注意各节的版本适用范围。
- [公开 VLA 模型](vla-models.md)：权重、验证和原模型对照协议。
- [模型训练](model-training.md)、[可视化](visualization.md)：包含前期阶段记录，支持范围以项目 README 为准。

## 验收与历史材料

- [JSON 验收报告](validation/)：集中保存已有验证结果，报告内容保持原样。
- [工程运行依赖迁移记录](validation/validation-self-contained-runtime-20261103.json)：Python、工具、资产和缓存迁入工程；记录隔离 home 的核心验证、回归结果、恢复材料及未覆盖范围。
- [RoboCasa MimicGen 资产本地化与待重验记录](validation/validation-mimicgen-runtime-localization-20261103.json)：资产内容全量核对、42个清单绑定更新；43项正式生成资格按用户限定范围保留为待重验，历史证据另存原字节。
- [运行记录管理验证](validation/validation-run-history.json)：分页、联删、完整回归与本地服务重启检查。
- [早期本地验证说明](validation-local.md)。
- [历史参考工程退役与恢复](project-layout.md#历史参考工程退役)：早期设计、SDK、部署与合同联调保留在 Git 检查点中。
- [协议文件](../contracts/)：原有 RPC 和历史合同描述。

截图在 `assets/`；本机完整日志、录像和执行产物仍在 `.local-data/` 与 `validation-local/`。
