# ManiSkill 数据合成配方验收

ManiSkill 3.0.1 注册表共 61 项。每项以 1 条原生成功回合为目标，首轮主种子为 42。xArm6 PlugCharger 与 Panda PokeCube PPO 末端位置控制均用完首轮 12 个候选，改用主种子 43 后分别在第 3 和第 1 个候选成功。Panda PickCube 规划使用同日已有验收，其余配方使用工作台新建的原生验收计划。LeRobot v3 使用 0.4.4 官方读写器，普通计划就绪状态单独核对。

| 方法 | 配方 | 生成读回通过 | 完成官方逐帧对照 | 共同字段及回合长度一致 |
|---|---:|---:|---:|---:|
| 运动规划 | 17 | 17 | 15 | 0 |
| PPO 策略 | 26 | 26 | 26 | 0 |
| 源轨迹回放 | 18 | 18 | 18 | 0 |

61 个成功回合共读回 3,370 条训练样本。每项验收后创建的普通生成计划均为 `READY`。59 个配方取得原版参考轨迹，平台回合均短于参考轨迹。共同时间段内，57 项的动作和 58 项的原生 RGB 逐值相同。RGB 统计使用相机原始帧，LeRobot 的视频单独按官方读回流程验收。

## 差异与数据影响

- **成功筛选和收尾。** 59 个原版对照中，58 个配方的官方首次成功步与平台最后一步相同，19 个官方回合的最后一步未保持成功。按首次成功采集会缩短数据并改变成功样本选集。复刻官方完整回合时，应保留规划器收尾、策略时限或源动作全长，并分别记录首次成功和末步成功。12 个运动规划配方的共同前缀还存在原生 `truncated` 差异，平台将请求预算传给了环境时限。
- **Panda PickCube PPO 关节增量控制。** 17 条动作都有至少一个分量不同，计 49 个分量。实测平台标签逐值等于官方原始动作裁剪到 [-1, 1] 后的值；第一条动作的第一个分量从 1.1000286 变成 1。共同 RGB 和物理状态一致。需要学习原始策略输出时，应保存裁剪前标签。
- **PandaStick PushT PPO 末端位置控制 v2。** 原版 3.0.1 控制器运行 100 步未成功；配方绑定的历史位置 IK 在第 34 步成功。保持相同权重、初态种子和动作采样，只切换到配方绑定的历史 IK 后，34 步共同前缀的动作、RGB、策略观测、奖励、状态和终止标记全部相同。该配方产物应保留历史控制器版本信息。
- **18 项源回放。** 平台发布的动作全部与公开 HDF5 对应前缀逐值一致。与本机官方重放相比，全部共同 RGB、动作、奖励和成功终止标记一致。每项均只有第 0 帧机器人物理状态不同：官方录制器将源状态写入首帧，平台保存恢复后从模拟器读出的状态。从第 1 帧开始本机双方的共同物理状态逐值相同。与原始公开 HDF5 直接比较时，18 项均至少有一个物理状态字段不同。需要保留源文件精确初态时，可同时记录源首帧和模拟器恢复读数。
- **DrawTriangle 和 DrawSVG。** 两个官方规划入口都在创建 PandaStick 求解器时出错。单独应用平台已有的构造接口适配后，共同动作、关节和场景状态逐值相同，官方参考分别为 208 和 475 步，平台为 200 和 313 步。官方基座相机为 320×240，平台为 128×128，原始 RGB 数组尺寸不同。需要复刻绘图图像时，应保留官方相机尺寸。

## 对照口径

- 运动规划使用对应机器人的官方采集入口、实际成功候选种子、CPU 物理和 RGB 观测。官方入口按求解器收尾，默认不写奖励。共同字段涵盖动作、相机、关节、场景状态和终止标记。
- PPO 使用冻结的官方权重和 ppo_fast.py 中的 Agent.actor_mean，在相同种子、机器人和控制模式下独立运行单环境 GPU 回合至原生时限。参考使用官方 RecordEpisode，另采样逐帧本体观测和 RGB。这次比较固定种子的单回合策略输出。
- 源轨迹回放使用平台实际选中的官方 HDF5 回合和源种子。官方 GPU 回放恢复首帧物理状态，再执行源动作。回放对照和公开 HDF5 的动作、状态对照分别记载。源包缺少在线 RGB 时，以官方重放采样为图像基准。
- 逐帧对照使用零容差。步数为动作数，初态另占一帧。共同字段相同指所核对字段及回合长度均一致。字段范围、差异数、首个差异位置、产物摘要及未对照字段见[机器可读记录](validation-maniskill-synthesis-matrix-20261120.json)。

## 运动规划

| 配方 ID | 候选数 | 平台 / 官方步数 | 生成及读回 | 官方末步成功 | 官方逐帧核对 |
|---|---:|---:|---|---|---|
| maniskill.PickCube-v1.script.v1 | 1 | 93 / 96 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.PushCube-v1.script.v1 | 1 | 65 / 75 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.StackCube-v1.script.v1 | 1 | 118 / 123 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.PegInsertionSide-v1.script.v1 | 5 | 173 / 186 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.PlugCharger-v1.script.v1 | 2 | 162 / 166 | 通过 | 是 | 差异涉及长度 |
| maniskill.PlaceSphere-v1.script.v1 | 2 | 125 / 129 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.PullCubeTool-v1.script.v1 | 1 | 192 / 216 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.LiftPegUpright-v1.script.v1 | 1 | 162 / 170 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.PullCube-v1.script.v1 | 1 | 56 / 67 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.DrawTriangle-v1.script.v1 | 1 | 200 / — | 通过 | — | 官方入口或记录失败，见卡点 |
| maniskill.DrawSVG-v1.script.v1 | 1 | 313 / — | 通过 | — | 官方入口或记录失败，见卡点 |
| maniskill.StackPyramid-v1.script.v1 | 1 | 187 / 191 | 通过 | 是 | 差异涉及长度 |
| maniskill.PickCubeSO100-v1.script.v1 | 1 | 114 / 131 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.PickCube-v1.xarm6_robotiq.script.v1 | 1 | 95 / 98 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.PushCube-v1.xarm6_robotiq.script.v1 | 1 | 65 / 83 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.StackCube-v1.xarm6_robotiq.script.v1 | 5 | 84 / 88 | 通过 | 是 | 差异涉及长度、truncated |
| maniskill.PlugCharger-v1.xarm6_robotiq.script.v1 | 3 | 179 / 180 | 通过 | 是 | 差异涉及长度 |

## PPO 策略

| 配方 ID | 候选数 | 平台 / 官方步数 | 生成及读回 | 官方末步成功 | 官方逐帧核对 |
|---|---:|---:|---|---|---|
| maniskill.PickCube-v1.panda.ppo.pd_joint_delta_pos.v1 | 1 | 17 / 50 | 通过 | 是 | 差异涉及长度、动作 |
| maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pos.v1 | 1 | 18 / 50 | 通过 | 是 | 差异涉及长度 |
| maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pose.v1 | 1 | 14 / 50 | 通过 | 是 | 差异涉及长度 |
| maniskill.PushCube-v1.panda.ppo.pd_ee_delta_pos.v1 | 1 | 10 / 50 | 通过 | 是 | 差异涉及长度 |
| maniskill.PushCube-v1.panda.ppo.pd_ee_delta_pose.v1 | 1 | 6 / 50 | 通过 | 是 | 差异涉及长度 |
| maniskill.PushCube-v1.panda.ppo.pd_joint_delta_pos.v1 | 1 | 12 / 50 | 通过 | 否 | 差异涉及长度 |
| maniskill.PullCube-v1.panda.ppo.pd_ee_delta_pos.v1 | 3 | 8 / 50 | 通过 | 否 | 差异涉及长度 |
| maniskill.PullCube-v1.panda.ppo.pd_ee_delta_pose.v1 | 1 | 6 / 50 | 通过 | 否 | 差异涉及长度 |
| maniskill.PullCube-v1.panda.ppo.pd_joint_delta_pos.v1 | 1 | 12 / 50 | 通过 | 否 | 差异涉及长度 |
| maniskill.PokeCube-v1.panda.ppo.pd_ee_delta_pos.v1 | 1 | 40 / 50 | 通过 | 否 | 差异涉及长度 |
| maniskill.PokeCube-v1.panda.ppo.pd_ee_delta_pose.v1 | 1 | 33 / 50 | 通过 | 否 | 差异涉及长度 |
| maniskill.PokeCube-v1.panda.ppo.pd_joint_delta_pos.v1 | 1 | 18 / 50 | 通过 | 是 | 差异涉及长度 |
| maniskill.RollBall-v1.panda.ppo.pd_ee_delta_pos.v1 | 2 | 41 / 80 | 通过 | 否 | 差异涉及长度 |
| maniskill.RollBall-v1.panda.ppo.pd_ee_delta_pose.v1 | 1 | 24 / 80 | 通过 | 否 | 差异涉及长度 |
| maniskill.RollBall-v1.panda.ppo.pd_joint_delta_pos.v1 | 1 | 49 / 80 | 通过 | 否 | 差异涉及长度 |
| maniskill.StackCube-v1.panda_wristcam.ppo.pd_ee_delta_pos.v1 | 2 | 17 / 50 | 通过 | 是 | 差异涉及长度 |
| maniskill.StackCube-v1.panda_wristcam.ppo.pd_ee_delta_pose.v1 | 1 | 10 / 50 | 通过 | 否 | 差异涉及长度 |
| maniskill.StackCube-v1.panda_wristcam.ppo.pd_joint_delta_pos.v1 | 1 | 12 / 50 | 通过 | 是 | 差异涉及长度 |
| maniskill.LiftPegUpright-v1.panda.ppo.pd_ee_delta_pose.v1 | 1 | 11 / 50 | 通过 | 是 | 差异涉及长度 |
| maniskill.LiftPegUpright-v1.panda.ppo.pd_joint_delta_pos.v1 | 1 | 12 / 50 | 通过 | 否 | 差异涉及长度 |
| maniskill.PushT-v1.panda_stick.ppo.pd_ee_delta_pos.v2 | 1 | 34 / 100 | 通过 | 否 | 差异涉及长度、动作、RGB、本体/策略观测、场景状态、奖励、terminated |
| maniskill.PushT-v1.panda_stick.ppo.pd_ee_delta_pose.v1 | 1 | 38 / 100 | 通过 | 是 | 差异涉及长度 |
| maniskill.PushT-v1.panda_stick.ppo.pd_joint_delta_pos.v1 | 1 | 34 / 100 | 通过 | 是 | 差异涉及长度 |
| maniskill.TwoRobotPickCube-v1.panda_wristcam.panda_wristcam.ppo.pd_joint_delta_pos.v1 | 1 | 33 / 100 | 通过 | 是 | 差异涉及长度 |
| maniskill.TwoRobotStackCube-v1.panda_wristcam.panda_wristcam.ppo.pd_joint_delta_pos.v1 | 1 | 16 / 100 | 通过 | 是 | 差异涉及长度 |
| maniskill.AnymalC-Reach-v1.anymal_c.ppo.pd_joint_delta_pos.v1 | 1 | 60 / 200 | 通过 | 是 | 差异涉及长度 |

## 源轨迹回放

| 配方 ID | 候选数 | 平台 / 官方步数 | 生成及读回 | 官方末步成功 | 官方逐帧核对 |
|---|---:|---:|---|---|---|
| maniskill.PokeCube-v1.source_replay.v1 | 1 | 16 / 50 | 通过 | 否 | 差异涉及长度、场景状态 |
| maniskill.RollBall-v1.source_replay.v1 | 1 | 50 / 53 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.AnymalC-Reach-v1.source_replay.v1 | 1 | 65 / 200 | 通过 | 否 | 差异涉及长度、场景状态 |
| maniskill.PushT-v1.source_replay.v1 | 7 | 29 / 100 | 通过 | 否 | 差异涉及长度、场景状态 |
| maniskill.TwoRobotPickCube-v1.source_replay.v1 | 1 | 35 / 100 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.TwoRobotStackCube-v1.source_replay.v1 | 1 | 16 / 100 | 通过 | 否 | 差异涉及长度、场景状态 |
| maniskill.PokeCube-v1.panda.source_replay.pd_joint_delta_pos.v1 | 1 | 14 / 40 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.PokeCube-v1.panda.source_replay.pd_ee_delta_pose.v1 | 1 | 36 / 50 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.RollBall-v1.panda.source_replay.pd_ee_delta_pose.v1 | 1 | 35 / 39 | 通过 | 否 | 差异涉及长度、场景状态 |
| maniskill.PushT-v1.panda_stick.source_replay.pd_ee_delta_pose.v1 | 1 | 17 / 100 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.PushT-v1.panda_stick.source_replay.pd_ee_delta_pos.v1 | 2 | 27 / 97 | 通过 | 否 | 差异涉及长度、场景状态 |
| maniskill.PullCube-v1.panda.source_replay.pd_ee_delta_pose.v1 | 1 | 5 / 8 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.PullCube-v1.panda.source_replay.pd_ee_delta_pos.v1 | 1 | 6 / 10 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.PullCube-v1.panda.source_replay.pd_joint_delta_pos.v1 | 1 | 11 / 19 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.PushCube-v1.panda.source_replay.pd_ee_delta_pos.v1 | 1 | 5 / 50 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.PushCube-v1.panda.source_replay.pd_joint_delta_pos.v1 | 1 | 12 / 22 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.LiftPegUpright-v1.panda.source_replay.pd_joint_delta_pos.v1 | 1 | 17 / 38 | 通过 | 是 | 差异涉及长度、场景状态 |
| maniskill.PushCube-v1.panda.source_replay.pd_ee_delta_pose.v1 | 1 | 6 / 18 | 通过 | 否 | 差异涉及长度、场景状态 |

## 卡点

- maniskill.DrawTriangle-v1.script.v1：ManiSkill 3.0.1 官方 PandaStick 规划器向 BaseMotionPlanningSolver 构造函数传入 9 个位置参数，接口最多支持 8 个。官方求解器在首个动作前退出，无法进行原版轨迹逐帧核对。
- maniskill.DrawSVG-v1.script.v1：ManiSkill 3.0.1 官方 PandaStick 规划器向 BaseMotionPlanningSolver 构造函数传入 9 个位置参数，接口最多支持 8 个。官方求解器在首个动作前退出，无法进行原版轨迹逐帧核对。
