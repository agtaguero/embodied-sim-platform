# 仿真示范采集

工作台“示范采集”支持键鼠、浏览器 Gamepad 与外部输入协议。
任务清单以 `/api/capture-options` 为准；已登记 Portable Panda/MuJoCo、
ManiSkill PushCube/PickCube 和 RoboTwin stack_blocks_two.clean 的专用绑定。
采集使用独立门禁，目录登记与生成能力通过均不等于当前采集已验收。
Portable 使用 `portable.panda_push_cube.mujoco.capture.v1`，旧自动合成入口已退役。

本地选项仅展示任务和控制方式，标记 `preflight_required=true`、`available=false`，
浏览页面不扫描运行资产，也不授予执行资格。点击“预检并开始采集”后实时核验依赖、身份与
独立采集证据；不满足准入时拒绝创建并显示原因。首次严格预检可能需要较长时间。
云端选项保留目标镜像/profile 的资格状态；创建时仍重新核验。

## 从任务或保存的实例开始操控

在 ManiSkill 任务页点击“打开 PickCube 键鼠采集”。
工作台自动选中 Panda 的 `PickCube-v1` 采集配方，按指定 seed 预检并开始。首帧来自这一次原生 reset；
零控制步时可核对实测末端、方块及目标位置。目标位置来自原生状态，未必出现在 RGB 中。
采集会话的实时状态与输入合同见下文。

首次使用自建推块任务时，在任务概览点击“检查并采样实例”，填写实例名称与种子并完成原生采样。
在资源工作台打开用 `composed_panda_push_v1` 任务采样并保存的**任务实例**，选择要查看的固定版本，
在概览点击“打开保存的初态”。系统按实例引用核对场景与任务版本、模型、运行时和快照摘要，
恢复保存时的完整 MuJoCo 积分状态，读回基线观测，在第一个物理步之前渲染实际相机画面。
关闭并重开同一版本可对照保存快照、恢复状态和原生首帧 RGB 摘要。

在同一实例概览点击“开始键鼠操控”。从保存的初态开始，按住空格和方向键控制末端：
W/S 为世界坐标 X 正/负，A/D 为 Y 正/负，Q/E 为 Z 正/负。鼠标按住屏幕方向按钮也可移动。
推块时先降低末端到方块侧面，再朝目标水平移动；可用当前末端、方块位置和累计接触步核对结果。
每个输入包只执行一个原生控制周期，MuJoCo 用机械臂关节伺服和接触力推动方块。
松开方向键、空格或鼠标后停止发送新动作。在途周期完成后，心跳只续租，仿真时钟、步数和画面停在最后一帧。
关闭操控会话后再打开该实例版本，将重新恢复保存时的状态。

通过 `POST /api/capture-sessions/composed-initial-state` 提交固定 `instance` 引用。
`mode` 默认为只读预览 `initial_state`；选择 `keyboard_control` 可向同一会话的 `/input`
发送 `local-capture-input.v1` 世界系平移速度。未启用或全零速度只确认输入序号，不推进仿真。
控制周期和物理子步数由保存版本的任务参数决定。状态、心跳和取消沿用采集会话的 token 与路径。
自建任务轨迹保存列入下一阶段。

2026-11-20 的[原生首帧与浏览器验收记录](../validation/validation-capture-initial-state-20261120.json)
包含 PickCube 的 seed 42、42、43 对照，以及两个不同布局的自建实例按 A → B → A 重开后的状态和像素对照。
[自建实例键鼠验收记录](../validation/validation-composed-keyboard-control-20261120.json)列出了同一实例上
空格 + W 与鼠标方向按钮分别产生的方块位移、MuJoCo 受力接触步、松开后的心跳读回和重开后首帧比对。

## 网页操作

选择任务、设备、seed、TRAIN/DEV 和预算，开始后按住启用键再发送动作。
Portable 键盘空格启用，W/S、A/D、Q/E 分别控制世界 X/Y/Z；屏幕方向按钮按住启用。
Gamepad 按钮 0 启用，左摇杆平移、右摇杆纵向控制高度；使用前确认设备映射。
在示范采集工作台，达到任务原生成功条件后可结束并校验保存。松开启用键不推进物理，
保持零速度且启用可等待物体稳定。固定实例的键鼠入口遇到零速度时暂停。

失焦清空输入，离页或已连接手柄断开时请求取消。本机会话收到首帧后开始计算 8 秒失联租约。
其他会话等待首帧期间仍可发送心跳。租约到期后停止进程并清理未发布轨迹。
单会话控制步数 1–1200、时间 10–600 秒、输出 1–128 MiB。资源忙时拒绝开始，
未达到成功条件的结束操作为 rejected。实际成功、RGB 和完整轨迹通过后才发布。

## 会话协议

`POST /api/capture-sessions` 创建并返回 id/token；后续使用 X-Capture-Token，
不能把凭据放到 URL、日志或共享链接。
`.../{id}/input` 接收连续 sequence、deadman 和控制输入，`heartbeat` 续租，
`finish` 校验保存，`cancel` 停止清理；GET 状态不会续租。
最近一包完全相同的重试只返回状态，跳序或不同内容的重复包拒绝。客户端串行等待应答。

| 协议 | 控制语义 |
| --- | --- |
| `local-capture-input.v1` | 世界系三维 velocity_m_s。Portable 每包一个 0.05 秒控制窗口，内部 12 个物理步。自建推块保持任务的末端姿态与夹爪配置，每个非零且启用的输入执行一个任务控制周期 |
| `local-capture-input.v2` | 世界系速度、angular_velocity_rad_s、gripper；Panda arm=single，Aloha arm=left/right，每包只控制一臂 |

v2 平移每轴 ≤0.1 m/s、合速度 ≤0.15 m/s，角速度每轴 ≤0.5 rad/s、合速度 ≤0.75 rad/s。
gripper 为 [-1,1] 目标（-1 闭合、1 张开），不是测量值。ManiSkill 当前平移控制器拒绝非零角速度。
RoboTwin 在逐物理子步检查所选臂 IK、限位、速度和 FK，其他关节保持命令目标。
纯输入预检失败可修正；已经进入原生物理调用后发生异常则结束会话，不能当成未推进物理重试。

外部设备自行完成标定、坐标变换、限速与启用开关。本接口不控制真机；
PICO、VR 和实物设备仍需单独集成与验证，见[后续工作](../design/roadmap.md)。

## 数据与验收

保存 T+1 个实际观测和 T 个控制窗口，设备请求、控制命令、测量状态分别记录。
保留原生 dtype、仿真时钟、成功判据、运行/资产/采集身份以及 source_family_id 和划分。
quality_origin=native_teleoperation；HUMAN_TELEOPERATION/EXTERNAL_DEVICE_INPUT
仅标识输入通道，不认证操作者或硬件真实性。

完整候选已写出但发布失败时返回 recovery_directory，保留供核验后恢复；
未完成输出、正常取消和失联按会话清理。已发布数据独立保存。
采集成功不自动说明可用于扩增，仍由对应来源适配器检查。

离线验收工具为 `scripts/validation/validate_native_capture.py`、`validate_capture_batch.py`，
使用新目录、小批与独立正式批次，保留原生输入、完整输出及数据审计。
自动 HTTP 输入与网页事件检查不能代替实物手柄/VR 或人工操作验收。
当前代码身份须重新验证，历史记录不授予新准入。
