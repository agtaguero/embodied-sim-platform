# 算法与 Benchmark 多对多接入设计

设计日期：2026-10-23。状态：首版五 Benchmark 接入已实现；具体控制器覆盖与尚未实现的扩展见第 12 节，真实验收见[跨基准记录](validation/validation-model-benchmark-integration.json)。第 1–11 节保留整体设计目标，不表示其中全部扩展均已实现。

目标是一套算法实现尽可能复用于多个 Benchmark，复用当前本地权重。是否训练过目标任务、预计成功率、是否达到公开榜单成绩，不作为接入门槛。存在可执行的观测与控制转换链就允许评测；成功率为零也可以是有效实验结果。

本方案借鉴 LeRobot 的 policy/environment 双侧 processor，以及 XPolicyLab 的独立模型服务、环境客户端和语义化观测动作。保留当前项目的独立 Python 运行时、gRPC、离线模型加载、身份绑定与动作幂等机制。下面的兼容解析、实验降级规则和目录结构是本项目的设计，不代表两个上游已经自动解决所有跨机器人适配。

## 1. 接入单元与边界

| 接入单元 | 内容 | 何时新增 |
| --- | --- | --- |
| `AlgorithmAdapter` | 模型加载、原生预处理/后处理、推理、会话状态、动作块 | 新算法实现或新推理后端 |
| `CheckpointSpec` | 本地权重身份、算法配置、真实输入输出布局、归一化、原训练机器人语义 | 新检查点或同权重的另一个已定义输出模式 |
| `BenchmarkAdapter` | 任务目录、创建环境、reset、原生观测、step、成功条件、render | 新 Benchmark |
| `RobotProfile` / `ControllerProfile` | 机器人运动学、相机与坐标、关节名、控制模式、动作尺度与频率 | 新机器人或控制器；同机器人可跨基准复用 |
| `Processor` | 可组合的图像、状态、坐标、动作、频率转换 | 现有转换组件不能表达的新语义 |
| `BindingPlan` | 某检查点与某任务/机器人配置的确定转换方案 | 解析器按配置生成；通常不新增 Python 代码 |
| `EvaluationProtocol` | 任务/初态/种子、时长、预热、成功判据、结果聚合 | 新评测协议，与算法实现分离 |

算法实现里不写 `if benchmark == ...`，Benchmark 实现里不写 `if algorithm == ...`。例外适配放入有版本的 processor 或配置，避免出现 `pi05_maniskill.py`、`oft_maniskill.py` 这样的模型×环境代码矩阵。

算法实现数与环境实现数尽量按 N+M 增长；新的机器人、控制器和特殊语义仍可能需要代码，不能承诺任意 N×M 组合零配置可用。

```mermaid
flowchart LR
    E[Benchmark 原生环境] --> B[BenchmarkAdapter]
    B --> O[标准观测与机器人状态]
    O --> I[输入 Binding processors]
    I --> P[AlgorithmAdapter + CheckpointSpec]
    P --> A[带语义与时间的 ActionChunk]
    A --> C[输出 Binding processors / 原生控制器]
    C --> E
    R[兼容解析器] -.生成并冻结 BindingPlan.-> I
    R -.生成并冻结 BindingPlan.-> C
```

模型进程拥有模型和模型专属变换，环境进程拥有仿真、机器人运动学和控制器。两端共同执行一份冻结的 BindingPlan，明确每个变换在哪端执行，避免重复归一化、翻转图像或反转夹爪。

## 2. 兼容性按转换能力判断

兼容性与运行资源分开存储。

| 兼容状态 | 含义 | 是否开放运行 |
| --- | --- | --- |
| `DIRECT` | 输入与动作语义可直接对应，仅需原生模型处理 | 是 |
| `ADAPTED` | 经已定义的坐标、单位、关节映射、FK/IK 等转换可执行 | 是 |
| `EXPERIMENTAL` | 相机替代、已声明的输入填充、部分自由度控制等有损适配 | 是，默认可见可选，展示适配说明 |
| `INCOMPATIBLE` | 无法构造必要输入，或无法把输出转成任何有定义的目标控制 | 否，返回具体缺口 |

另设 `readiness=READY|NEEDS_PROBE|MISSING_ASSETS|MISSING_RUNTIME|ADAPTER_PENDING`。适配器尚未编写、模型未注册成功或环境缺资产，不等于算法理论上不兼容。有完整静态方案的 `NEEDS_PROBE` 组合允许提交，先做有界前置验证，验证通过后继续同一评测任务；不要求人工逐个批准。

以下不能单独成为 INCOMPATIBLE 的理由：训练 Benchmark 不同、机器人品牌不同、任务未见、场景视觉差异、预计成绩差、成功率为零、相机数量不同、原始向量维数不同。

真正的结构性阻断包括：必须的视觉输入无法获得且无支持的替代；模型输出的动作含义未知；关节策略既无可定义的关节映射，也无源机器人运动学可转换；目标只接受力矩且没有所需位置/速度控制器；任务没有任何可由当前策略输出驱动的执行器。遇到新转换实现可重新解析，不维护永久 Benchmark 黑名单。

解析按每个任务的合法机器人/控制器候选逐项进行：校验模型输出语义 → 匹配观测 → 选择控制转换 → 处理额外自由度 → 确定动作时间语义 → 冻结计划。优先 DIRECT，再 ADAPTED，再 EXPERIMENTAL；相同优先级使用稳定排序，不通过试跑成功率挑选配置，也不依据评测目标真值挑机械臂。未确认单位、坐标或关节顺序时返回待配置，不能只依据 shape 猜测。

## 3. 标准观测与动作契约

标准契约是一组有类型、有语义的命名字段，不固定成一个 7 维或 14 维向量。数组布局只在最终进入模型或原生控制器时组装。

观测至少包含：

```text
ObservationEnvelope
  schema_version, episode_id, observation_seq, sim_time_ns
  instruction: text + source + locale
  images[camera_id]: RGB uint8 HWC + role + orientation + optional calibration
  robots[robot_id]:
    joints: names + positions + optional velocities
    arms[arm_id]: ee_pose + frame + optional gripper joint positions
    grippers[gripper_id]: opening + units + limits
    optional base_pose / base_velocity
  validity: 字段来源、缺失标记、派生或替代信息
```

标准 RGB 朝向由环境适配器明确声明并转换；绝对姿态使用米与 `xyz + quaternion_xyzw`，旋转增量明确为旋转向量及参考坐标系。接 XPolicyLab 时显式转换其 wxyz 四元数顺序。相机外参未知可以为空，不伪造单位矩阵作为已知标定。

模型只收到 BindingPlan 中选择的字段，不自动传入仿真的物体真值、成功条件内部状态或目标位姿。任务没有自然语言时可用登记的任务描述生成固定指令，并记录来源。

```text
ActionChunk
  schema_version, session_id, chunk_id, source_observation_seq
  prediction_horizon, execution_horizon, sample_period_ns
  reference: per_step | chunk_start | absolute
  groups[group_id]:
    kind: ee_delta_pose | ee_pose | joint_position | joint_delta |
          joint_velocity | joint_effort | base_twist | gripper_open_fraction
    values[T, D], axes_or_joint_names, frame, units, limits
  provenance: checkpoint/processor/output_profile identities
```

夹爪在通用层使用 `0=闭合、1=张开`，在模型/环境边界分别转换。归一化动作先依据检查点的真实动作定义解码；例如当前 LIBERO 的 [-1,1] 控制量仍需要原控制器的尺度定义，不能直接解释为米或弧度。

保留 joint/EE/velocity 等不同动作类型。EE 是跨单臂环境的重要通用路径，但不是所有算法的唯一标准动作空间。

## 4. 核心接口草案

以下是 Python 逻辑接口，跨进程由有版本的 RPC 承载；方法名不要求复制上游。

```python
class AlgorithmAdapter:
    def load(self, checkpoint, runtime): ...
    def describe(self) -> PolicySpec: ...
    def open_session(self, binding, seed) -> Session: ...
    def reset(self, session, episode_context): ...
    def observe(self, session, observation): ...  # 有历史需求时启用
    def predict(self, session, observation) -> ActionChunk: ...
    def close_session(self, session): ...
    def close(self): ...

class BenchmarkAdapter:
    def list_tasks(self) -> list[TaskSpec]: ...
    def describe(self, task_id, robot, controller) -> EnvironmentSpec: ...
    def create(self, task_id, configuration): ...
    def reset(self, case) -> ObservationEnvelope: ...
    def step(self, native_command) -> Transition: ...
    def render(self, camera_id): ...
    def close(self): ...

class BindingResolver:
    def resolve(self, policy_spec, environment_spec, options) -> BindingPlan: ...

class BoundProcessors:
    def reset(self, episode_context): ...
    def encode_observation(self, observation) -> PolicyObservation: ...
    def decode_command(self, scheduled_action, current_observation) -> NativeCommand: ...
```

`Transition` 保留原生 reward、terminated、truncated、命名 success 指标和推进的模拟时间；Benchmark 特有的预热、异常恢复和成功检测留在环境实现或协议中。通用 runner 负责会话生命周期、步数、录像和结果，不复制五份模型调用循环。

LeRobot shim 将 reset/select_action 或 predict_action_chunk 映射到此接口；XPolicyLab shim 在一次原子 predict 内调用 update_obs/get_action。二者属于可选模型侧包装器，不要求安装它们才能运行当前三个原生 adapter。

`PolicySpec` 还声明观测历史长度、采样时间间隔、首帧填充规则和 `needs_observation_updates`。需要维护记忆的模型在执行动作块期间也接收按其采样规则产生的观测，不能只在重规划时更新。observe 按 observation_seq 去重；predict 可原子地接收尚未消费的当前观测，不能让同一帧被两个入口重复加入历史。对于无历史的现有适配器，observe 可以是 no-op。多相机或历史不足优先使用 adapter 明确支持的填充规则。

每个 adapter 声明 `chunk_owner=platform|native`：原生 select_action 自带队列时，对平台暴露 T=1 并保留原生缓存；平台持有完整动作块时，由统一调度器消费。禁止两层同时截取或重复缓存动作块。

## 5. 可复用转换组件

| 场景 | 转换方式 | 判定 |
| --- | --- | --- |
| 图像尺寸、颜色顺序、上下方向不同 | 有来源的 rotate/flip/resize/crop/channel 转换；原生模型 crop 只执行一次 | ADAPTED |
| 缺腕部相机 | 优先模型原生 mask；否则按检查点配置复用真实外部相机；无原生缺失约定时不随意塞黑图 | EXPERIMENTAL |
| proprio 排列不同 | 按字段名重排；末端位姿可由真实 qpos 与 FK 派生；夹爪开度按登记范围映射 | ADAPTED |
| 缺非必需状态 | 使用 adapter 已声明的 neutral/mask 规则，记录填充值 | EXPERIMENTAL |
| delta 与 absolute 不同 | 使用明确的当前/块起始位姿，按 SE(3) 合成旋转和平移 | ADAPTED |
| EE 动作、目标只接受 qpos | 目标机器人的原生 IK 或可用规划器，将目标位姿转换到关节目标 | ADAPTED；需通过真实控制探针 |
| joint 策略跨机器人 | 有语义关节映射时重排；否则可用源 FK→目标 IK，前提是源运动学与动作定义都已知 | ADAPTED/EXPERIMENTAL；无法定义时阻断 |
| 单臂策略→双臂环境 | 绑定指定臂，另一臂与未控制关节保持当前回合的保持目标 | EXPERIMENTAL，可运行 |
| 单臂策略→带底盘机器人 | 操作臂执行策略；底盘/躯干使用原生保持控制 | EXPERIMENTAL，可运行 |
| 两臂复用一个单臂模型 | 共享权重，两个独立 session 与 arm binding，合并同一时刻控制 | EXPERIMENTAL，可选后续实现 |
| 平行夹爪→灵巧手 | 有登记的手指协同开闭映射时可试；不能凭关节数推导该映射 | EXPERIMENTAL；无映射则待适配 |

“保持”按控制器语义实现：位置控制使用测得的保持目标，速度控制使用定义好的保持策略，力矩控制须有闭环保持器。对所有额外通道填零不是通用保持方案。

动作限幅、IK 失败、丢弃的输出通道和保持的执行器都写入执行记录。IK 无解按配置执行有界 hold/截断并记录，不返回上一次推理作为新预测；持续无法形成有效控制则明确终止。单次任务失败或阶段性无解不永久判该模型不兼容。

控制频率分成模型采样周期、环境控制周期和仿真积分周期。保持原生 Benchmark 控制周期，调度器根据 action kind 与 reference 合成/采样目标轨迹。绝对目标可保持，增量轨迹按时间与姿态组合重采样；不能机械重复同一个增量动作或无条件按频率比缩放。未实现某种重采样时保持原频率的已定义路径或标记待适配。

环境另外声明 `step_semantics=tick|trajectory`。RoboTwin 原生 ee 调用可能执行时长不等的规划轨迹，首批采用 `trajectory + execution_horizon=1`：把模型一个增量解释为几何目标，执行完原生轨迹后重新观测和推理，丢弃该次未执行的后续预测。记录真实经过的模拟时间，标记为实验性时间语义变换，不把一次 take_action 记成一个固定 20 Hz 控制步。后续若实现固定周期伺服，使用另一个 controller profile，不悄悄替换此模式。

这一路径要求 adapter 支持强制重新预测或显式清空未执行动作队列。原生 select_action 虽只返回 T=1，仍可能取自旧缓存；它不能自动满足“每条轨迹后重新推理”。不具备此能力的包装器先补接口，再开放该绑定，不用 reset 整个模型历史来代替单独清动作队列。

## 6. 配置驱动绑定示例

以下配置只说明结构，不是现有可执行配置；标识和字段将在实现时定稿。路径沿用登记的本地检查点，推理不下载任何资产或权重。

```yaml
checkpoint:
  id: pi05-libero
  algorithm: pi05-native-jax
  local_ref: registered-checkpoint:pi05-libero
  input_profile: pi05-libero-input-v1
  output_profile: libero-panda-osc-output-v1
  normalization: checkpoint
  training_domains: [libero]  # 描述信息，不用于禁止其它 benchmark

binding_defaults:
  allowed_levels: [DIRECT, ADAPTED, EXPERIMENTAL]
  camera_fallback: [native_mask, reuse_real_camera]
  state_fallback: [derive_from_robot, adapter_declared_neutral]
  uncommanded_actuators: hold
  arm_selection: configured_then_stable_first
  network_downloads: false

evaluation:
  checkpoint_id: pi05-libero
  benchmark_id: robotwin
  task_id: beat_block_hammer
  protocol_id: robotwin-clean-experimental-v1
  binding_overrides:
    arm_mode: single_arm
    controlled_arm: left
    other_arm: hold
    target_controller: native_ee
    output_pipeline: [libero_osc_decode, delta_pose_to_target, robotwin_ee_pack]
```

解析生成的 `BindingPlan` 保存具体相机 ID、状态布局、源/目标 frames、真实尺度、控制器参数、模型/处理器/源码版本、动作队列与频率策略、实验降级说明、所有配置的 SHA。解析时允许显式覆盖；开始运行后不因目录更新自动改变方案。

同样的 checkpoint 换成 ManiSkill 的合法 Panda 任务时，仍使用同一个 AlgorithmAdapter；主要改变环境配置和输出 processor。新权重不需要重复实现整个算法，新任务也不要求复制模型代码。

## 7. 五套 Benchmark 的落地范围

| Benchmark | 首批接入方式 | 接入边界 |
| --- | --- | --- |
| LIBERO | 五套件全部进入解析器；复用 Panda 观测/OSC 控制，按任务协议决定 horizon | 三种权重均可尝试所有同接口任务；训练范围只标注 |
| ManiSkill | 遍历任务合法 robot/controller，优先已支持的 EE 控制；按机器人 profile 转换 | 单臂先接；双臂可部分控制；灵巧手需手指映射；纯四足等无对应控制链的任务单独拒绝 |
| SimplerEnv | 分别登记 Google/WidowX，映射原生图像、状态、夹爪与时间语义 | 不要求下载对应微调权重，先开放冻结权重迁移 |
| RoboCasa | 读取 PandaOmron 动作布局，操作臂接模型，底盘/躯干使用保持控制 | 需要移动的任务仍可运行并自然失败；界面展示“底盘固定”模式 |
| RoboTwin | 使用上游 `take_action(..., action_type='ee')` 路径，指定臂执行，另一臂保持 | 本地上游存在左右臂规划接口；需验证 IK、姿态/夹爪格式及规划依赖，尚未实测模型闭环 |

RoboTwin 的本地源码确有 `ee` 与 `qpos` 两种输入路径，当前平台只使用 qpos。因此这里是可实施的接口扩展，不应因当前单臂模型缺少双臂协调能力整套禁用。两 session 复用权重作为第二阶段模式，不能在现有单会话核心中直接混用两臂历史和随机数。

“能接五套 Benchmark”在产品中显示具体任务可运行数和模式；同一 Benchmark 内少数完全不兼容任务不阻止其余兼容任务提交。

## 8. 运行、API 与前端

沿用注册成功模型列表；不把未注册成功的模型重新展示出来。模型 READY 与目标任务接入状态分开。

拟增接口：

- `GET /api/algorithms`：算法实现与所需运行时。
- `GET /api/models/{id}/compatibility?benchmark_id=...`：逐任务兼容级别、运行准备状态、可选机器人/模式与原因；不启动 GPU 推理。
- `POST /api/evaluation-plans`：冻结模型、任务集、绑定、协议与案例；返回可执行成员、待验证成员、排除项及原因。
- `POST /api/evaluation-plans/{id}/runs`：执行已冻结计划，包括有界前置探针。
- `GET /api/evaluation-batches/{id}`：逐任务执行、覆盖、成功率、适配说明与日志；现有 environment batches 保持原用途。

默认计划只提交可执行或可做前置探针的任务，显式返回不兼容/缺资产/未实现的排除项。计划冻结后不再静默跳过；分母同时保留原请求任务数、可评测任务数、已完成案例数。请求“所有模型×所有 benchmark”时按组合分别计划与报错，避免一个不兼容任务挡住其他全部任务。

前置探针使用独立 episode/session 与记录。探针结束后重新按正式 case reset 环境、策略 RNG、模型历史、processor 参考状态与动作队列；无法可靠 reset 的环境重建进程。探针动作、录像、模拟时间不计入正式案例，也不能把探针成功后的状态作为正式初态。

前端流程：选择已注册模型 → 选择 Benchmark/套件/任务 → 默认自动适配 → 提交。DIRECT/ADAPTED/EXPERIMENTAL 都开放；实验模式显示“替代相机”“固定底盘”“仅左臂”等具体信息，默认不要求额外确认。高级设置可以选机械臂、控制器、相机和动作块策略。环境缺资产与模型接口不兼容分开展示。

效果作为结果呈现，不反向修改模型 READY 或关闭接入。记录任务成功率、执行覆盖、推理/控制异常和适配模式即可；本阶段不把官方榜单资格做成运行门槛。

## 9. 保留现有执行保障

当前 protobuf 已支持命名 Tensor，限制主要在固定 profile、动作 shape 和客户端校验。新方案保留 gRPC；参考 XPolicyLab 的接口无需换成 WebSocket。

当前 v1 `environment_action` 表示可直接交给环境的指令。v2 若返回标准语义动作，必须新增独立的 `PolicyInferenceV2` 服务/消息，明确 schema、ActionSpec 与 BindingPlan identity；不能改变 v1 字段的解释。v1 服务和生成文件继续服务已有运行，新生成工具版本遵循仓库既有 protobuf 兼容要求。

v2 每次请求绑定 run/episode/session、模型身份、BindingPlan SHA、观测序号和请求指纹。相同请求重放只返回缓存结果，不重新推理、不推进 RNG 或动作队列。转换控制器的缓存/参考状态与 chunk 消费都按执行步骤提交；查询结果不会再次计算并消费一次增量动作。

环境只在确认本步骤未执行时调用一次原生 step。进程崩溃导致是否已执行不明确时，停止该回合并保留证据，不承诺跨崩溃自动恢复或再次执行。模型服务重启导致会话丢失也应结束该回合。

一个模型实例可串行服务多任务，避免每个案例重新加载大权重；每回合 reset RNG、模型历史、观测历史、控制器参考、夹爪状态和动作队列。共享权重多 session 仅在 adapter 明确支持隔离后开放，当前阶段可继续单会话串行执行，不要求增加 GPU 并发。

执行追踪同时记录模型原动作与原生已执行指令（至少保存关联 ID、转换参数与内容摘要），区分预测数量、实际消费动作数、原生 step 数和模拟时间。保留现有权重/源码/运行时/视频与动作文件校验。

## 10. 代码组织与迁移

拟新增结构：

```text
local_platform/
  integration/
    schemas.py            # observation / action / policy / environment spec
    registry.py           # algorithm, benchmark, processor registration
    resolver.py           # compatibility and deterministic binding plans
    processors/           # images, state, frames, grippers, kinematics, timing
    profiles/             # versioned checkpoint / robot / controller profiles
  algorithms/
    base.py
    pi05.py
    groot17.py
    oft.py
    lerobot_bridge.py     # optional
    xpolicylab_bridge.py  # optional
  benchmarks/
    base.py
    libero.py
    maniskill.py
    simpler.py
    robocasa.py
    robotwin.py
  evaluation/
    plans.py
    runner.py
    scheduler.py
    results.py
```

初期可直接包装已有 `local_platform/vla` 和 `runners`，不做大范围物理移动。纯 schema/descriptor 可由控制面导入；模型与环境重依赖只在各自子进程延迟导入。

已有模型 manifest 冻结了适配器和输入样本身份，不能原地改成新语义后沿用原验证结果。新 adapter/profile 版本建立独立登记并重新做本地前向验证，复用同一份已校验权重；旧 manifest、运行证据和 legacy adapter 版本保留。

| 现有位置 | 迁移方式 |
| --- | --- |
| `local_platform/vla/catalog.py` | 拆出算法实现注册与本地检查点登记 |
| `local_platform/vla/profile.py` | 保留 legacy profile；新协议采用通用 schema + 可配置 robot/controller profile |
| `local_platform/vla/policy.py`、三模型 Adapter | 从固定 LIBERO 五张量/7维校验改为读取 CheckpointSpec；保留已验证原生预处理 |
| `local_platform/policy_client.py`、`policy_runtime.py` | 添加 v2 descriptor 驱动的校验和会话；保留 v1 路径 |
| `local_platform/runners/*`、`worker.py` | 抽环境 adapter，由通用 runner 分派模型评测 |
| `local_platform/server.py`、`batches.py` | 添加评测计划和独立模型批次；不将环境检查记录改成模型成绩 |
| `apps/web/src/ModelCenter.tsx` | 去掉 LIBERO-10 硬编码，按兼容结果展示所有可运行目标 |

实施顺序：

1. 完成 schema、registry、binding 与 processor 骨架；包装三个当前模型与 LIBERO，验证原有 LIBERO-10 路径未改变，再开放五套件。
2. 加入统一 runner、评测计划与批次，支持模型一次加载、多案例串行，前端按兼容接口工作。
3. 接 ManiSkill 单臂、Simpler 两类机器人，再接 RoboCasa 操作臂与 RoboTwin 单臂保持模式。模式完成输入转换、前向和短闭环后即可开放，不等待任务成功。
4. 扩 ManiSkill 其它有控制映射的机器人、双 session 双臂模式，以及 LeRobot/XPolicyLab 第三方算法包装器。

每阶段验收：真实观测可编码；本地模型真实前向输出有限且满足登记语义；原生控制指令合法且物理确实推进；终止/截断/成功检测来自原生环境；跨回合 reset 无状态串扰；重放不重复消费；原始与转换后动作可追踪。测试坐标/旋转/夹爪/频率边界、错误映射拒绝和中断语义。**不设置任务成功率下限。**

## 11. 核查依据

LeRobot 将 policy 配置、实现、前后 processor 分开；Benchmark 用 gym.Env/EnvConfig 暴露创建与处理接口。其链路由环境预处理接模型预处理，输出反向经过两侧后处理。[Benchmark 接入](https://github.com/huggingface/lerobot/blob/main/docs/source/adding_benchmarks.mdx)、[算法接入](https://github.com/huggingface/lerobot/blob/main/docs/source/bring_your_own_policies.mdx)。

XPolicyLab 使用独立模型与环境进程，Model 提供 reset/update_obs/get_action，动作块以带语义字段的字典返回；检查点、任务、机器人配置与动作类型分开。[Model 模板](https://github.com/XPolicyLab/XPolicyLab/blob/main/model_template.py)、[部署示例](https://github.com/XPolicyLab/XPolicyLab/blob/main/policy/demo_policy/deploy.py)、[格式与配置](https://github.com/XPolicyLab/XPolicyLab#standard-data-formats)。上述均为调研时的 main 文档，实现前应锁定实际采用版本。

当前仓库依据：`local_platform/vla/profile.py`、`local_platform/vla/policy.py`、`local_platform/policy_client.py`、`local_platform/policy_runtime.py`、`local_platform/worker.py`、`local_platform/runners/robotwin.py`，以及 `contracts/policy.proto`。RoboTwin 原生 ee 路径见本地固定源码 `.runtimes/robotwin-source/envs/_base_task.py` 的 take_action，与 `.runtimes/robotwin-source/envs/robot/robot.py` 的左右臂规划/位姿接口。这里的源码存在性证据不代表本方案已完成真实闭环验收。

## 12. 已落地接口（2026-10-23）

首版复用三套本地 VLA 的官方预处理和现有权重，通过 `integration/bindings.py`、`integration/processors.py`、`benchmarks/*` 与 `runners/model_evaluation.py` 实现算法和环境解耦。新增 `policy_v2.proto` 使用独立服务名、明确的输入/输出 profile 和 `source_action` 字段；旧 v1 保留。该版本仍是已有三模型的明确语义接入，并非任意 tensor / 任意机器人自动转换器。

| Benchmark | 本版执行方式 | 边界 |
| --- | --- | --- |
| LIBERO | 五套件、原生 Panda OSC、官方初态、20 Hz | 模型仍使用各自原预测与执行块长度 |
| ManiSkill | Panda / Panda wristcam / Fetch；state_dict 加原生 RGB 渲染 | 其它尚未实现的机器人标 `ADAPTER_PENDING`；无匹配单臂控制语义的灵巧手/运动任务标 `INCOMPATIBLE` |
| Simpler | Google Robot / WidowX；原生末端控制及夹爪映射 | 每次原生控制步重新推理；保留原生频率与预设 |
| RoboCasa | PandaOmron 操作臂；底盘/躯干保持 | 不自动规划底盘导航；任务仍可执行并记录原生失败 |
| RoboTwin | aloha-agilex 指定单臂；原生绝对末端轨迹 | 另一臂保持初始末端目标及夹爪目标；原生 IK 可能调整关节，不宣称关节锁死 |

跨环境复用真实相机、实际末端姿态与夹爪状态。缺腕部相机时复用真实外部相机，并在绑定和来源记录；不构造虚假传感器数据。跨环境执行窗口为 1，由模型进程唯一管理动作缓存。RoboTwin 一次轨迹命令可能执行多个物理步，分别记录命令数、物理步数和实际模拟时间。

前端“模型评测”只展示每种算法最新的 READY 记录，可选择 Benchmark、单任务或套件，查看兼容性和缺资源原因，创建/执行计划、跟踪和取消批次。READY 卡提供“重新验证”：适配代码身份改变后必须复用本地权重重新做真实前向验证，历史 manifest 不原地修改。

HTTP 接口：

- `GET /api/algorithms`：当前本地算法适配登记。
- `GET /api/models/{id}/compatibility?benchmark_id=...`：每任务兼容级别、就绪状态和绑定。
- `POST /api/evaluation-plans`：冻结模型、任务、初态/随机种子、环境选项、适配参数与执行代码；返回 `items`、`excluded`、`requested_tasks`、`runnable_tasks`。
- `GET /api/evaluation-plans/{id}`：读取并验证冻结计划。
- `POST /api/evaluation-plans/{id}/runs`：原子创建可执行子任务，同计划重复提交返回原批次。支持 `Idempotency-Key`。
- `GET /api/evaluation-batches/{id}`、`POST /api/evaluation-batches/{id}/cancel`：读取进度和取消；原 `/api/batches` 仍用于环境检查。

例如请求体：

```json
{
  "model_id": "已完成验证的模型ID",
  "benchmark_id": "maniskill",
  "task_ids": ["PickCube-v1"],
  "episodes": 1,
  "seed": 42,
  "max_steps": 100,
  "capture_mode": "video"
}
```

资产未就绪的任务保留在排除清单和请求分母中，其他任务可先运行；资产就绪后重新创建计划，不悄悄修改原计划。`coverage` 是已完成/可执行任务，`requested_coverage` 是已完成/原请求任务。未完成、基础设施失败或取消的批次不提供完整成功率；原生任务失败记为合法 0 分，不改变模型注册状态。已接收的策略执行错误记失败案例，并保留原生曾成功的独立证据。

动作记录 `model-executed-actions.v2` 每行对应一次已执行原生命令，同时保存源动作、物理转换、原生动作和时间。控制面校验案例顺序、真实推进时间、行数、文件大小及 SHA256 后接纳结果；记录上限统一为 64 MiB。跨环境结果标记 `experimental_transfer`，不作为官方榜单复现。双 session 双臂、其它机器人控制器、第三方 LeRobot/XPolicyLab 模型包装器仍为后续扩展。

实际验收：三套本地权重内容摘要与更新前一致，均重新通过真实前向验证；π0.5 在五套 Benchmark、OFT 在 ManiSkill、GR00T 在 Simpler 的七次两步评测全部完成，动作记录与视频完成状态校验通过。最终本地回归 478 项通过。前端使用真实 API 验证了五基准切换、最新 READY 去重、已有批次恢复和 RoboTwin randomized 缺资产禁用。上述短闭环不代表完整任务或全量控制器验收。

资产更新后复查：RoboTwin clean/randomized 均已通过 50/50 项资产准入；三套现有模型分别完成新增物体、随机背景、左臂控制的三步短闭环。`adjust_bottle / randomized / seed=42` 发生原生 `UnStableError`，保留为无成绩的初始化失败，seed=0 是单独的新运行。ManiSkill 仍有 5 项缺资产，模型桥接可运行范围仍为 14/53。详见[资产更新后的评测验收](validation/validation-model-benchmark-assets-refresh.json)。

显式 `GET /api/models/{id}/compatibility?...&refresh=true` 和新建评测计划会重新探测资产；普通兼容查询继续使用缓存。兼容摘要和内部绑定共用就绪状态，并在展示可运行前检查渲染/CUDA 物理条件、RoboCasa RPC 依赖及模型运行时身份。前端刷新、重试及配置变更会清除旧计划摘要；已保存计划仍保持原始冻结范围。该修复通过 486 项本地回归及前端刷新交互检查。
