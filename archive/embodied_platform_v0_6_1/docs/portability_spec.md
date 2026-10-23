# 0.5 可移植任务实施规范

## 1. 必须实现的需求与非目标

同一 TaskRelease 能绑定多个经过验证的后端。每个 GENERATION Job 或 SESSION 仅一个 compatibility_profile_id，所有分片继承同一 runtime/binding。更换后端要新建作业/会话。不存在 backend 数组、GenerationCampaign、热迁移、异引擎 fallback、强制数据混合，亦没有全平台只允许运行一个引擎的全局锁。

原生评测继续 NATIVE_TASK + NATIVE_WRAPPER。移植任务不冒充官方基准。本版公共 /evaluations 接收的 BenchmarkRelease 只组织已注册原生评测；可移植任务的完成判据与生成质量检查不是另一份官方分数。

## 2. 类与字段归属

| 对象 | 字段/契约 | 所有者 |
|---|---|---|
| TaskRelease | task_kind；native 字段与 portable_definition 互斥 | ENG/任务负责人 |
| PortableTaskDefinition | task_logic_id、角色、state/goal/init Schema、共同 evaluator 与阈值 | 任务负责人 + DATA |
| TaskBackendBinding | runtime/backend/IO/robot/controller、资产、映射、状态能力、生成器、validated_modes、证据 | 每后端 ENG |
| CompatibilityProfile | task_backend_binding_id；可执行选择入口 | BE 校验、ENG 发布 |
| GenerationRecipe | command_mode、goal_schema_id、required_goal_kinds、required_semantic_fields、源迁移策略 | DATA |
| TrainingPreset | 同一任务可允许多个 profile；共享成功语义、奖励版本和授权采样范围 | TRAIN/任务负责人 |
| RunSpec | 完整嵌入单个 binding，冻结后不查询 latest | BE/SCH |
| ExecutionProvenance | backend/runtime/binding/profile/IO/controller/recipe/RunSpec 摘要 | DATA/Worker |
| ReleaseBinding (proto) | 新增字段10绑定ID、11后端；供 SDK 握手比对 | ENG/SDK |

PortableTaskDefinition 内的 *_id 指向镜像内注册实现或经过发布验证的 Schema，不是任意 import 路径。初始化、资产、配置引用必须经摘要校验后才能使用。所有 artifact 解析需使用项目或已授权内部目录的有限授权；Worker 无权遍历桶。

## 3. 映射的精确定义

共享语义：米、秒、弧度，右手 Z-up；pose = xyz + quaternion(w,x,y,z)。世界位置 `p_c = R @ (s*p_native) + t`；R 必须正交、det=+1，s>0。原生 quaternion 顺序/方向转换由 binding_adapter 执行，不能仅调换位置分量。角色局部参考系偏移来自 role_frame_offsets_ref，未声明偏移不能凭 mesh 原点猜测。

关节 `q_c = scale*q_n + offset`，`dq_c=scale*dq_n`；控制目标反变换 `(q_c-offset)/scale`。每个语义角色均映射，缺失或重复在发布前失败。不同控制器不通过改 shared success 阈值弥补误差。

asset_manifest_ref 固定机器人、对象和场景资产文件与单位、collision/visual、质量惯量和版本。adapter_configuration_ref 受 adapter_configuration_schema_id 约束，至少包含 physics_step/solver、controller gains/limits、camera/renderer、reset/settle 参数。适配器负责校验具体 Schema；合同工具只校验 ArtifactRef，不冒称已核验引擎配置。

## 4. 初始化、目标与推进

1. 公共采样器产生语义初态参数。保存 artifact；需要跨运行对照时共享该 artifact，而不是只复用 seed。
2. 目标后端 apply_initial_state；按已冻结 settle 规则处理，不增加隐式计分步。
3. read_semantic_state 读取恢复结果；验收偏差并保存 realized_initial_state_ref。
4. 原 NATIVE_ACTION generator 可继续使用。SEMANTIC_GOAL generator 返回 kind、target_role、reference_frame、payload；必须匹配 goal_schema_id。
5. GoalController.to_environment_command 只产生环境命令，不推进物理。JOINT_POSITION 按命名关节使用 rad/m；EE_POSE 为指定参考系的 xyz/wxyz；GRIPPER_WIDTH 为米。V1 语义目标不是任意力控模式，增加新目标类型需升级并测试。
6. ManagedTaskRuntime.step 唯一地调用 backend.apply_environment_command + advance_control_period，然后读 Frame 与 SemanticState，调用共享 TaskLogic，返回 NativeTransition。物理 substeps 内部由唯一 backend owner 执行。
7. 记录环境实际请求的命令和实际反馈，不将末端目标当作已执行动作。成功保持按仿真时间处理一次，质量筛选只读取结果。

训练入口仍是环境动作，不运行 SemanticGenerator；策略前向与优化器在训练平台。共享生成逻辑可借 MetaSim Handler 实现，但不得导入原生引擎对象到公共逻辑。接触规划、约束运动和示范重定向仍需每个后端实测。

## 5. 准入与单引擎不变量

`portability.validate_binding` 被 RunSpec 和 HTTP 共同调用，校验 graph、模式、全部角色、state 字段、goal 类型、generator 支持。不存在“backend名字可用便自动接通”的分支。

生成的 recipe 与请求、profile.task、binding.task 必须一致；SESSION 的 preset/profile 与绑定也必须一致。恢复后仍使用原 spec，驱动/节点只能在已声明兼容范围内变化。不能将 retired 后端自动替换为新引擎；已有运行是否继续由版本保留策略控制，不能更改冻结输入。

0.5 新增的公共目录 kind 为 task-backend-bindings；其余 /generations、/sessions 路由与单选请求保持。前端按任务、模式、recipe/preset 筛选已发布 profile，显示 selected backend，未验证项不可选。不支持的组合在创建 Job 前返回 409，用户不能用任意 kwargs 绕过。

## 6. 数据、源示范与训练兼容性

新生成输出 internal.episode_shard.v2；字节容器仍为 ZIP/NPZ。v2 追加 provenance；旧 v1 不强行补未知绑定。T+1/T 不变；state__ 字段在 v2 为 T+1 特权状态，不能自动并入 obs__ 白名单。

可移植 episode 强制保存 initialization_parameters_ref、realized_initial_state_ref、initialization_mapping_id。每一分片只含同一个 execution_provenance；合并 run 或跨后端数据使用显式数据视图，当前接口不自动拼接。

扩增 SAME_BINDING 是默认；VALIDATED_RETARGET 必须有内部注册 retarget_adapter_id 和该源数据的配方资格。物体位姿、阶段与参考系转换后在目标后端闭环执行并重新记录，禁止盲目重放原始动作。缺少必要信息则拒绝或走补标流程，不伪造状态。

本版不以多引擎混训收益为验收标准。同任务不同后端的数据可独立使用；同模型跨后端复用还需 IO/机器人/控制周期匹配。source_family_id 与 TRAIN/DEV/TEST 划分跨后端保持，保留测试案例不进入训练 Reset 或源扩增。

## 7. 镜像、代码和依赖

共享 task-core、generator-core、semantic contract 使用同一源码/包版本；引擎实现分别有资产/控制/状态绑定。发布时检查同一 TaskRelease 的任务逻辑内容一致。单引擎镜像里可以包含多项自定义任务；是否增加便携镜像族取决于依赖隔离，非固定六类。模型权重、源示范、结果外置。

新增任务若只改变已支持的声明式配置和资产，可以不重建；修改任务 Python 逻辑、controller、generator 或依赖必须重建对应镜像并发布新 runtime/profile。运行容器不 git pull/pip install。

## 8. 工程验收（全部真实项仍待实施）

| 门 | 检查 | 证据 |
|---|---|---|
| P01 | 同一 TaskRelease 与共享 evaluator 在至少两个/目标三个后端逐一执行 | 每个 binding 的真实运行记录 |
| P02 | 单 Job/Session 全部 shard 只选一个 runtime | K8s spec、RunSpec、Describe、恢复日志 |
| P03 | 坐标、轴向、目标、控制周期对齐 | golden 状态/动作及容差报告 |
| P04 | 采样初态与实际恢复状态对应 | 初始化 artifact 与误差统计 |
| P05 | 所声明两类合成配方通过质量 gate | 目标数量、预算、拒绝原因、标准reader输出 |
| P06 | 各已声明后端训练侧完成采样与一次真实更新 | 训练端记录；仿真端无策略加载 |
| P07 | 基础设施故障后同绑定恢复；不跨引擎fallback | 故障注入证据 |
| P08 | 原生评测无行为回归 | native runner 对照，非移植成绩 |

初始阈值与任务预算由任务负责人登记为发布输入，不能写“足够快/足够准”。成功率、吞吐与视觉差异允许不同，前端必须如实显示，不保证位级相同或自动sim-to-real。

## 9. 本包可直接验证的内容

两个 MOCK binding 和三个真实后端 DRAFT 模板。MOCK 的后端字段始终为 MOCK；模板只通过结构/准入校验，不包含真实模型资产。`make generate && make test` 可验证选择、绑定、来源、Schema 和原有HTTP/gRPC行为。新生成Mock只产生冻结计划和BUILDING数据集，不运行生成器、不发布虚假READY数据。
