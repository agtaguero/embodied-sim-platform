# 通用算法与 Benchmark 接口

更新：2026-10-24。本页描述当前实现；此前以 LIBERO 五个输入字段和七维动作为公共边界的实现已迁移。三个本地检查点仍来自 LIBERO，训练分布没有因此改变。

## 数据流与职责

参考 [XPolicyLab 的标准数据格式](https://github.com/XPolicyLab/XPolicyLab/blob/main/README_zh.md#-标准数据格式)，两侧通过带语义的观测和动作交换数据。这里采用项目自己的版本化协议，没有引入 XPolicyLab 运行依赖；四元数顺序明确为 **xyzw**。

```mermaid
flowchart LR
    E[原生引擎] --> B[Benchmark adapter]
    B --> O[robot-observation.v1]
    O --> C[检查点 bridge]
    C --> M[算法原生预处理与推理]
    M --> C
    C --> A[robot-action.v1]
    A --> B
    B --> E
```

- `benchmarks/*` 读取原生相机、机器人状态与实际坐标变换，将物理动作转换为原生控制器命令。它不拼装模型的 LIBERO 输入，也不读取动作中的源七维向量来驱动引擎。
- `integration/schema.py` 定义公共语义，`integration/wire.py` 负责编解码和边界校验。
- `vla/checkpoint_bridge.py` 封装当前三个检查点共用的 Panda/LIBERO 约定。π0.5、OpenVLA-OFT、GR00T N1.7 各自原有预处理、归一化及后处理继续由其算法 adapter 承担。
- `integration/bindings.py` 冻结检查点、机器人、控制器、相机缺失策略、参考点、坐标映射和执行时序。映射内容参与 SHA256，运行前再次核验。
- `policy_runtime.py` 拥有动作块和重放缓存；runner 只传递公共结构、调用原生执行入口并记录证据。

新增算法需要定义其检查点与公共语义之间的映射；新增 Benchmark 需要实现原生状态和控制器之间的映射。特殊机器人语义仍需显式适配，但不需要复制模型×环境的组合代码。

## 公共观测与动作

观测使用命名字典，不固定成五个字段或七维状态：

```python
observation = {
    "schema_version": "robot-observation.v1",
    "images": {"front": {"data": rgb_uint8_hwc, "role": "front", "orientation": "upright"}},
    "state": {
        "arm": {"kind": "ee_pose", "values": [x, y, z, qx, qy, qz, qw],
                "frame": "robot_base", "reference_point": "panda_hand_tcp", "units": "m,xyzw"},
        "gripper": {"kind": "gripper_opening", "values": [opening_fraction], "units": "fraction"},
    },
    "frames": {"world_from_robot_base": measured_transform_4x4},
    "instruction": task_instruction,
    "provenance": {"benchmark": "maniskill", "robot": "panda", "controlled_arm": "right"},
}
```

图像保留原生尺寸和明确朝向；需要的缩放在模型侧完成。绝对姿态必须使用单位四元数，变换必须是有效刚体变换，未知参考点不能冒充已标定 TCP。LIBERO 原生观测的朝向标记为 `libero_raw`，保持既有检查点输入一致。

动作由命名的类型组组成。当前三个检查点输出被解码为 `ee_delta_pose`（米、旋转向量弧度、坐标系、参考点、相对实测姿态）和 `gripper_direction`（-1 张开、0 保持、+1 闭合）。夹爪方向不再当作绝对开度使用。动作携带源控制周期和源观测序号；可选 `source` 仅用于追溯检查点输出。

schema 也能表达关节位置/增量/速度/力矩、绝对末端姿态、底盘速度和夹爪开度。**能够表达不等于已实现执行**：当前五个执行 adapter 只接收已登记的末端增量和夹爪方向组合，遇到未实现类型直接拒绝。

## 当前三算法与五 Benchmark 的边界

| Benchmark | 已登记控制路径 | 时序与额外约束 |
|---|---|---|
| LIBERO | Panda / OSC_POSE | 保留源 20 Hz 和模型动作块执行长度；要求两路原生 256 RGB 与实测手指关节 |
| ManiSkill | 合法任务中的 panda、panda_wristcam、fetch / pd_ee_delta_pose | 优先真实腕部相机；每步重新观测；仍受任务机器人列表和资产状态约束 |
| SimplerEnv | Google Robot、WidowX（含 sink camera setup）各自的原生控制器 | 使用真实任务相机；按各自原生控制周期执行 |
| RoboCasa | PandaOmron / OSC_POSE | 操作臂受控，底盘及躯干保持；不保证需要移动的任务能够成功 |
| RoboTwin | aloha-agilex / native_ee，左右臂可选 | 单臂推理，另一臂保持初态；一次命令可能执行整段轨迹，记录实际规划状态与模拟时间 |

以上路径由三个模型共用，资产缺失、未登记机器人或控制模式仍会明确阻止运行。双模型 session 协同双臂、任意机器人控制器和第三方模型包装器没有在本次实现。

跨 Benchmark 的桥接均为实验性迁移。当前检查点依赖 LIBERO 世界坐标下的状态；跨环境输入先转到目标机器人基座，再映射到冻结的虚拟 LIBERO 基座。参考值来自已固定源码的 LIBERO-10 task 0 / init 0 原生测量，位置为 `[-0.51, 0, 0.42]`，完整来源与文件指纹保存在 bridge 中。原生 LIBERO 直接使用其真实世界状态，不套用该虚拟基座。

目标 TCP 与 LIBERO 混合参考点（位置取 grip site、朝向取 right hand）之间没有完成物理标定，因此明确冻结为 `experimental_identity_tcp`；这仍可能影响模型效果。跨环境四元数选择靠近源参考姿态的等价表示，避免 q/-q 使原生轴角预处理发生跳变。缺失腕部相机时可以复用真实前视相机，图像等比例缩放并补边，不能据此声称摄像机已对齐训练分布。上述策略进入 binding，而不是隐藏在 runner 中。

输出按源控制器的 0.05 米 / 0.5 弧度幅值解码，再旋转到目标声明坐标系。目标 adapter 按实际控制器参数缩放或裁剪，并记录裁剪、接受/拒绝、原生命令和实际推进时间。不同原生控制周期没有被伪装成源 20 Hz。

LIBERO 原生 OSC 还有一个保留的执行例外：旋转命令全零时继续保持上一姿态目标，非零时才相对实测姿态更新。每步转换诊断记录 `zero_rotation_keeps_native_goal` 和实际 `rotation_reference`；RoboCasa 的已登记控制器则使用实测姿态。这一差异没有通过修改上游控制器来抹平。

## 协议版本与历史记录

- gRPC 仍为独立 `PolicyInferenceV2`，传输版本 `2.0.0`；输入/输出 profile 改为 `robot-observation-v1` / `robot-action-v1`，binding 为 `algorithm-benchmark-binding.v2`，运行时为 `local-vla-policy.v3`。
- 观测元信息编码为有界 JSON tensor，图像作为独立 UINT8 tensor；历史命名的 v2 `source_action` 字段承载带新 profile 的语义动作 tensor。客户端同时校验身份、profile、binding hash、动作语义及源观测序号，不将它当作旧七维数组。
- 动作记录升级为 `model-executed-actions.v3`，保存语义动作、原生指令、转换诊断、chunk/source 序号、实际物理时间和成功判据证据。完整 case ID 留在结果里，RPC episode ID 使用其 SHA256，避免合法长任务名超过传输限制。
- 历史 v1 binding 和 v2 trace 继续可读；新执行入口拒绝历史 binding。旧 manifest 不原地修改。模型代码身份变化后必须用原本地权重创建新验证记录，通过真实前向后再评测。

## 验证范围

单元与协议测试覆盖错误单位/坐标系/参考点、夹爪方向、相机缺失、等比例缩放、关节维度、重复请求、动作块消费、旧协议隔离和原生控制转换。真实闭环验收另行记录模型身份、任务、步数、trace hash 和视频状态；短闭环只验证接入及数据流，不代表整个 Benchmark 的任务成功率。

[2026-10-24 验收记录](validation/validation-generic-policy-io.json)：644 项后端测试通过；三个模型使用原本地权重创建新 READY 记录；三算法 × 五 Benchmark 的 15 项真实闭环全部完成并通过 HTTP 导出、trace 校验和视频完成检查，共 30 条原生命令，未裁剪、未被控制器拒绝。另有 8 个原生探针、25 条命令，覆盖 ManiSkill 腕部相机两种读取路径、WidowX 夹爪保持和 RoboTwin 不可达目标拒绝。验收过程中发现并修复的 v3 trace 下载 404 已复核，初始导出失败报告保留，未为导出重复推理。
