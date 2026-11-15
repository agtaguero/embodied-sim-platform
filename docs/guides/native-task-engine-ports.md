# 原生任务的引擎适配

`maniskill.PushCube-v1.mujoco.port.v1` 与 `maniskill.PushCube-v1.isaacsim.port.v1`
使用 ManiSkill 3.0.1 的原版 Panda
URDF、完整碰撞网格、惯性、关节坐标和 SRDF 碰撞排除，以及原版机器人/桌面视觉资产。
它们是明确标记的 `native_asset_port.v1` 任务绑定，分别使用 MuJoCo 3.16.0 物理/相机
和 Isaac Sim 6.2.0.0 的 PhysX/RTX。其他任务及 RoboTwin 原生任务仍需分别实现。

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

两种引擎的接触求解、摩擦混合及渲染不同于 SAPIEN。规划器保持原专家的闭合、移动到
方块后方、向目标推三个阶段，使用适配层有界 Jacobian IK 与插值，未冒称直接运行
mplib 原专家。奖励是用于诊断的负 XY 距离。资产、语义和成功条件的保留不表示跨引擎
动力学或官方成绩等价，配方及每条轨迹都标记 `official_benchmark_score: false`。

## Isaac Sim 绑定的执行与计量

Isaac 路径将原始质量、质心、主惯性轴、关节原点及碰撞排除写入 USD/PhysX。
没有质量的固定坐标帧保留为运动学坐标，不虚构单位质量刚体。地面以 100×100 m
有限薄板实现，顶面与原地面高度一致；适用任务工作区内的桌面碰撞保持原尺寸。
原始 GLB 转换后的网格、基础颜色与纹理用于 RTX，材质光照效果不是 SAPIEN 等价图像。

USD 的角度驱动增益采用每 degree 单位，写入时将原 rad 增益乘以 π/180；手指
平移驱动保持每 metre 单位。启动后读取 PhysX 九个 DOF 的实际增益，全部必须满足
kp=1,000、kd=100。每帧读取 PhysX 关节、刚体姿态和速度；TCP 由实测手部姿态及
原始固定偏移得到，另外逐帧将实际刚体位置与原始运动链 FK 对照，偏差超过 0.5 mm
即拒绝。MuJoCo 在这一绑定中只负责原资产解析、FK/Jacobian 和 IK，没有动力学步进。

Isaac 初始化有 5 个显式稳定子步，初始化期间观察到的总步数另存 provenance；
记录时间从初始化后开始。随后每个控制周期严格执行 5 个 PhysX 步，不写回机器人
或方块状态。RTX 采图使用零时间增量，同时核对物理步数、时间及全部记录状态不变。
首次观测若已经成功则拒绝，避免把初始化状态误当成生成示范。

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

当前身份的 MuJoCo 与 Isaac 绑定各完成 20/20，分别为 3,789/3,750 控制周期、
3,809/3,770 帧 RGB；训练 reader 与独立状态/时序/驱动审计全部一致。Isaac 真实
机器人 link 与原资产 FK 的最大位置偏差为 9.94e-7 m，九个 DOF 实际 kp/kd
均为 1,000/100。实现树完整回归 863 项通过；与官方源重放及 RoboTwin 扩增集成后，
完整平台 909 项通过，均为零跳过。

同轮修正 Portable Isaac 角度驱动增益的 degree/rad 换算，读取实际 PhysX 增益
核对共享契约。因 Portable 包身份变化，MuJoCo/Isaac 的脚本和扩增四配方全部
重新完成各 20/20，共 80 条、9,600 控制周期、115,200 物理步；历史证据保留。
详见[当前双引擎与驱动验收](../validation/validation-generation-native-engine-ports-20261024.json)。
[早期 MuJoCo 验收](../validation/validation-generation-native-port-mujoco.json)仅记录当时身份。
正常生成继续使用生成中心的计划、预算、发布、导出与生命周期接口。

可对发布的数据集独立复核源判据、驱动映射、T+1、物理时间和 Isaac 实测增益：

```bash
.venv/bin/python scripts/validation/validate_native_task_port.py \
  <数据集目录> --report <新审计报告路径.json>
```

审计不启动物理引擎，不覆盖已有报告。
