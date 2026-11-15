# 场景可视编辑与 MuJoCo 原生组合

本入口把固定版本的真实 MJCF/URDF 资产组成一个 MuJoCo 模型，提供编译几何、短步物理诊断和初态证据。
它属于[前三模块计划](../design/platform-first-three-goals.md)的场景能力；任务控制器、成功判据和执行资格由[组合任务模块](composed-tasks.md)独立提供，不由组合检查授予。

## 编辑、版本与真实几何

在“资产与场景”的场景详情中选择资产及具体版本，增删节点，以拖拽或数值编辑位置、单位 `wxyz` 四元数、角色和参数；相机、灯光、随机化和约束可随场景保存。
草稿只改变编辑视图。保存通过原有资源版本 API 创建不可变版本，并检查 `expected_version_id`，不会覆盖旧版本。
“保存并原生预览”先保存再运行；保存成功而预览失败时，该版本仍存在，可显式重试。已有证据始终属于保存版本，不能证明后续草稿有效。
未编译节点仅显示原点标记；视口采用编辑照明，相机和灯光辅助线不是最终相机图像。编译几何来自 `mj_forward` 后、短步前的真实初态。
`geometry.geoms[].node_id` 标识资产归属；`geometry.node_poses` 是本次采样的放置 frame 位姿，不重复包含资产内部根变换。修改草稿位姿时以该 frame 为基准施加增量。
当前几何预览导出原生 primitive 和 mesh，纹理省略并使用材质颜色；不支持的几何、skin/flex 或超限结果会明确标记不完整。

## 固定依赖与编译方式

节点 `asset` 与可选 `adaptation` 都采用 `{kind,resource_id,version_id,content_sha256}` 精确引用；资产发布新版本不会改变旧场景。
未适配资产必须声明米、右手 Z 向上，且格式为 `mjcf`、`urdf` 或明确支持的 `primitive`。GLB 等其他文件需先提供可消费的 MuJoCo 适配。
适配必须绑定同一个资产版本，指定 `engine=mujoco`，入口为 XML/URDF，`engine_version` 必须与实际运行库一致；源资产的单位转换应已落实在适配文件中，不由此入口猜测。
服务逐版本解析依赖、检查文件声明与静态引用，并逐文件复核长度/SHA 后只读暂存；同一版本被多个节点引用时文件只暂存一份。
worker 为每个节点独立解析 `MjSpec`，以 `node_id + '/'` 命名空间和带位姿的父 frame 执行 `MjSpec.attach`，再编译整个模型；静态 world 几何和自由根一起接受放置变换。
匿名 body/joint/geom 等获得明确名称，报告记录 body、joint、actuator 映射。完整模型的关联 mesh、执行器等随附着进入编译，并未替换成外观相似的 primitive。
MuJoCo 支持解析、编辑、附着和编译模型；默认附着会移动/共享子对象，因此这里每个节点重新加载子模型。[模型编辑文档](https://mujoco.readthedocs.io/en/stable/programming/modeledit.html#attachment)、[Python 附着 API](https://mujoco.readthedocs.io/en/stable/python.html#attachment)。

## 支持配置与拒绝边界

| primitive 声明 | 行为 |
|---|---|
| `shape=box`、`half_size_m=[x,y,z]` | 三个正半尺寸的实际碰撞箱体 |
| `shape=sphere`、`radius_m` | 正半径球体 |
| `shape=plane` | 静态平面 |
| `shape=goal_marker`、`radius_m` | 静态薄圆柱标记，关闭碰撞；本身不定义成功判据 |
| 机器人 `builtin_id=panda_7dof_primitive_pusher_v1` | 复用 portable Panda 的机器人子树、执行器和自碰撞排除，移除其方块、地面、目标、相机和灯光；仍是原有 primitive 近似 |

常规 primitive 仅额外接受布尔 `dynamic`；默认 object 动态，其他类别静态，plane/goal_marker 始终要求静态。尺寸范围为 `[0.00001,1000]` m。
上述 builtin 仅接受这个精确 ID，不能附加任意声明。未知 shape、builtin 或声明字段明确失败；primitive 不可携带未消费文件。
节点 `parameters` 仅接受 `mass_kg` 与 `friction`：质量 `[0.000001,100000]` kg 仅能覆盖恰好一个有质量动态 body 的资产，同步缩放惯性并复编译核实；不能整体修改多体机器人的质量。
摩擦标量 `[0,10]` 覆盖 geom 滑动摩擦，保留扭转/滚动分量；节点值优先于全局值，源模型显式 contact pair 的参数仍按 MuJoCo 定义工作。
`physics` 必须包含 `engine=mujoco`、三分量 `gravity_m_s2`（各分量 ±10000 内）、`timestep_seconds`（`[0.0001,0.02]` s），可选 `friction`；其他字段明确拒绝。
所有子模型全局 `option` 统一为场景显式值加当前 MuJoCo 默认值，原值差异列于 `source_option_overrides`；其他附着诊断保存在 `attachment_diagnostics`。子模型 compiler 设置由原生附着处理。
相机位置/目标转换为真实相机四元数并设置 FOV；灯光创建为真实点光源，设置位置、RGB 和强度。源资产自带相机灯光保持其命名空间，场景新增项使用 `scene/` 前缀。

## 采样、物理与初态证据

`seed` 是 `0..2^63-1` 整数；同一版本、运行身份和 seed 使用确定的随机序列。支持 `position.x/y/z` 与 `yaw`；yaw 是相对保存四元数的世界 Z 轴旋转偏移，单位弧度。
`minimum_distance` 比较节点原点三维距离，`above_support` 比较两节点原点 Z 差，最多拒绝采样 32 次。它们不是网格表面距离、碰撞间隙或稳定支撑测试。
编译后先执行 `mj_forward`，保存初态几何，再以默认零控制推进指定物理步；源 keyframe 不自动激活，也没有任务初始化或 settling 流程。
报告分开记录引擎加载、有限数值、warning、实际初末接触及时间推进。已有穿透不因“短步通过”而被宣称无碰撞或任务成功，`task_execution` 恒为 `not_checked`。
`model.composition` 保存实际采样位姿、配置、约束、映射、规范化 XML 摘要及资源/文件身份；暂存绝对路径在 XML 摘要输入中替换为逻辑资源身份。
`compiled_initial_state` 保存完整 `mjSTATE_INTEGRATION` 值与 SHA，绑定组合模型和代码/运行库身份，最多 4096 个值。本检查接口将它保存为检查证据，不直接创建资源实例；可恢复任务实例由[组合任务模块](composed-tasks.md)执行任务初始化与采样后另行保存。

## API 与资源上限

| 方法与路径 | 作用 |
|---|---|
| `GET /api/scene-compositions/capabilities` | 查询格式、字段、限制；`task_qualification=false` |
| `POST /api/scene-compositions/{resource_id}/versions/{version_id}` | 对固定场景版本检查；JSON 为 `{"steps":10,"seed":0}`，返回检查报告 |
| `GET /api/scene-compositions/{resource_id}/versions/{version_id}` | 读取当前版本最近的检查记录 |
| `GET /api/scene-compositions/reports/{report_id}/geometry` | 校验版本及几何 SHA 后读取编译几何 |

场景最多 64 节点；选中原生源去重后最多 1024 文件、1 GiB，且每个资源仍受文件服务自身限制；worker 请求 JSON ≤8 MiB。
单次检查 1–100 物理步；报告 ≤1 MiB、几何 ≤16 MiB。编译模型受 body/geom/joint 等计数 10000、速度自由度 2048、位置维度 4096、网格顶点/三角形各 1000000 等限制，状态上限可能先触发。
检查历史通常每版本保留最近 10 条，尚未安全清理的记录另行保留；没有异步队列、自动重试或持续交互仿真会话。

## 生命周期、恢复与部署

`SceneCompositionService` 复用资产检查的持久报告、版本 pin、私有暂存、文件清单、清理和子进程生命周期；共享数据库表通过 `inspection_type=scene/asset` 区分。
恢复只查询自身 scope，几何读取也检查 scope，避免资产服务把场景请求误判为中断。默认两类服务使用不同工作目录与锁。
父进程与 worker 继承同一个 flock 描述符；只有取得执行锁、确认无活跃持有者后才恢复或清理。中断记录标为 interrupted，必须显式重新检查。
清理先持久化逐文件清单、验证保留 blob，再删除确认未变化的暂存副本；所有权、目录或文件变化会保留暂存与版本保护引用，并阻止继续检查，不能静默丢失输入。
`SIM_PLATFORM_SCENE_WORK_DIR` 配置工作目录，默认 `<data_dir>/scene-compositions`；`SIM_PLATFORM_SCENE_PYTHON` 配置解释器，依次回退 `SIM_PLATFORM_RESOURCE_PYTHON`、API 当前解释器。
worker 使用 Linux CPU 45 秒、地址空间 2 GiB、55 秒 alarm、父进程死亡联动和输出上限；服务端等待上限 65 秒。它是受限本地子进程，不具备容器 namespace、远程调度或网络隔离。
后续容器应固定代码与 Python/MuJoCo/NumPy，映射持久资源库和私有工作目录，维持路径、锁、身份与清理合同。当前未交付镜像、PVC/K8s、跨机恢复或持久任务领取。
首批文件 Panda 推物已通过[组合任务与精确恢复验收](../validation/validation-composed-tasks-20261102.json)，包含控制器、观测、成功与终止规则、任务初始化和资源实例。
固定实例随后接入[专家生成](resource-dataset-consumption.md)与[真实模型评测](resource-model-evaluation.md)。这些资格属于各自冻结任务和执行合同，不能从本页的零控制组合检查推导；其他任务／引擎及[平台计划](../design/platform-first-three-goals.md)的 G2/G3 扩展继续独立验收。
已有[portable Panda 任务试运行](resource-native-trials.md)仍遵守原模板边界；组合检查通过不能赋予任意资产该模板的执行资格。
