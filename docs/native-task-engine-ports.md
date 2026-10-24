# 原生任务的引擎适配

`maniskill.PushCube-v1.mujoco.port.v1` 使用 ManiSkill 3.0.1 的原版 Panda
URDF、完整碰撞网格、惯性、关节坐标和 SRDF 碰撞排除，以及原版机器人/桌面视觉资产。
它是明确标记的 `native_asset_port.v1` 任务绑定，使用 MuJoCo 3.16.0 物理和相机。
当前只验收这一项 MuJoCo 绑定；Isaac Sim、其他任务及 RoboTwin 原生任务仍需分别实现。

## 与原生任务保持一致的语义

- 桌面高度为世界坐标 z=0，机器人基座为 `[-0.615, 0, 0]`；方块边长 0.04 m、
  密度 1,000 kg/m³，质量 0.064 kg。桌面碰撞尺寸和原版视觉姿态均保留。
- 方块初始 XY 在 `[-0.1, 0.1]²`，目标 XY 为初始方块 XY 加 `[0.2, 0]`。
  Panda rest 姿态、0.02 rad 关节噪声和初始手指张开量 0.04 m 均保留。
  使用显式 NumPy 随机流，不声称与原生 SAPIEN 相同 seed 逐值相等。
- 物理 100 Hz、控制 20 Hz。`pd_joint_pos` 的前七维为绝对关节角度 rad，
  第八维夹爪 `[-1, 1]` 映射为两手指 `[-0.01, 0.04]` m；负闭合目标保留。
  机器人重力补偿、驱动 kp=1,000、kd=100、力上限 100 和关节限位显式设置。
- 成功判据严格为 `norm(cube_xy - goal_xy) < 0.1` 且 `cube_z < 0.025`，
  不额外增加速度门槛。每个控制周期后的结果从实际物理状态计算。
- 原版相机 eye `[0.3, 0, 0.6]`、target `[-0.1, 0, 0.1]`、90° 垂直视场，
  输出 128×128 RGB。采集不推进物理，保存 T 个命令与 T+1 个观测。

MuJoCo 接触求解、摩擦混合及渲染不同于 SAPIEN。规划器保持原专家的闭合、移动到
方块后方、向目标推三个阶段，使用适配层有界 Jacobian IK 与插值，未冒称直接运行
mplib 原专家。奖励是用于诊断的负 XY 距离。资产、语义和成功条件的保留不表示跨引擎
动力学或官方成绩等价，配方及每条轨迹都标记 `official_benchmark_score: false`。

## 准备资产和验收

从主仓库安装的固定 ManiSkill 3.0.1 环境离线准备一次，不启动仿真器或下载文件：

```bash
.runtimes/generation-maniskill/bin/python scripts/setup/prepare_maniskill_native_port.py \
  --source "$PWD/.runtimes/maniskill/lib/python3.12/site-packages/mani_skill" \
  --destination "$PWD/.runtimes/assets/generation-native-ports/maniskill-panda-push-v1"
```

已有目标目录会拒绝覆盖。工具保存源文件摘要，将 GLB 的几何变换、颜色与基础纹理
转换为 OBJ/PNG；原始安装资产不修改。运行目录内的 manifest 和每个输出文件均有
SHA-256，URDF/视觉引用限定为已校验成员。创建计划和执行时校验快照，变化后的资产
必须重新正式验收；报告和旧快照保留。

使用独占 GPU 窗口及独立验收目录：

```bash
MUJOCO_GL=egl .venv/bin/python scripts/validation/validate_generation_capability.py \
  --recipe-id maniskill.PushCube-v1.mujoco.port.v1 --runtime-root "$PWD" \
  --data-dir "$PWD/.local-data/validation/native-port-mujoco" \
  --episodes 20 --max-candidates 40 --max-wall-seconds 120 --max-steps 250 \
  --evidence-output "$PWD/.local-data/validation/native-port-mujoco-evidence.json"
```

本轮实际验收为 20/20，3,789 控制周期、3,809 帧 RGB，训练 reader 读回一致。
861 项平台完整回归通过，详见
[原生资产 MuJoCo 绑定验收](validation/validation-generation-native-port-mujoco.json)。
正常生成继续使用生成中心的计划、预算、发布、导出与生命周期接口。
