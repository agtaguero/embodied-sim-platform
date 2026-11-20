# ManiSkill 完整轨迹验收

逐项覆盖 61 个已登记配方。60 项取得一个末步原生成功回合，工作台发布、官方参考逐帧零容差比较、LeRobot 0.4.4 导出读回及普通生成准入均通过，共 5122 条已核对训练转移。

| 方法 | 登记数 | 全部通过 | 已核对步数 |
|---|---:|---:|---:|
| 运动规划 | 17 | 17 | 2682 |
| PPO | 26 | 26 | 1514 |
| 源回放 | 18 | 17 | 926 |

PushT 末端位置控制源包含 888 条演示。官方 32 环境批量重放有 5 条末步成功，这 5 条在正式单环境设置下均未保持成功。固定 3.0.1 单环境按原始初态和完整动作筛查全部 888 条，末步成功数为 0。工作台普通计划为 BLOCKED。

对曾在第 27 步成功的源演示 traj_50，工作台录制路径与官方 RGB 参考的全部 97 步、13 个字段逐帧零差异，双方末步均失败。将同一组 5 条批量成功演示改用公开源元数据所指提交的官方历史位置 IK，单环境有 2 条成功。历史控制器实验单独记录，当前 v1 配方保持其固定运行身份。

PPO 对照固定种子的单环境官方策略执行。逐项从官方完整参考回合运行发布脚本中的原始回合处理代码，核对最后成功步及生成的动作、物理状态和逐步标记。平台额外提供的观测和奖励按原始回合的同一时间段核对。原生相机及 LeRobot 图像分别逐帧检查。13 个 Panda 系列和 SO100 规划配方的官方参考未记录奖励，4 个 xArm6 规划配方的奖励已逐帧核对。DrawTriangle 与 DrawSVG 使用官方求解器和适配后的 PandaStick 构造接口。PushT 末端位置控制 v2 使用配方绑定的历史官方 IK。

60 个 RoboCasa 配方按当前定义、执行身份及实际验收读取器复核，原验收记录与产物均有效。普通生成计划另作抽查，均为 READY。本轮未生成 RoboCasa 数据。

官方逐步信号位于动作后的状态帧。初态单独保存。逐项证据含候选种子、源回合、逐字段帧数及产物摘要，见[机器可读记录](validation-maniskill-full-trajectories-20261120.json)。

| 配方 | 验收结果 | 首次成功步 | 完整回合步数 | 卡点或参考入口 |
|---|---|---:|---:|---|
| maniskill.PickCube-v1.script.v1 | 通过 | 93 | 96 | 官方 3.0.1 |
| maniskill.PushCube-v1.script.v1 | 通过 | 65 | 75 | 官方 3.0.1 |
| maniskill.StackCube-v1.script.v1 | 通过 | 118 | 123 | 官方 3.0.1 |
| maniskill.PegInsertionSide-v1.script.v1 | 通过 | 173 | 186 | 官方 3.0.1 |
| maniskill.PlugCharger-v1.script.v1 | 通过 | 162 | 166 | 官方 3.0.1 |
| maniskill.PlaceSphere-v1.script.v1 | 通过 | 125 | 129 | 官方 3.0.1 |
| maniskill.PullCubeTool-v1.script.v1 | 通过 | 192 | 216 | 官方 3.0.1 |
| maniskill.LiftPegUpright-v1.script.v1 | 通过 | 162 | 170 | 官方 3.0.1 |
| maniskill.PullCube-v1.script.v1 | 通过 | 56 | 67 | 官方 3.0.1 |
| maniskill.DrawTriangle-v1.script.v1 | 通过 | 200 | 208 | 官方求解器＋构造适配 |
| maniskill.DrawSVG-v1.script.v1 | 通过 | 313 | 475 | 官方求解器＋构造适配 |
| maniskill.StackPyramid-v1.script.v1 | 通过 | 187 | 191 | 官方 3.0.1 |
| maniskill.PickCubeSO100-v1.script.v1 | 通过 | 114 | 131 | 官方 3.0.1 |
| maniskill.PickCube-v1.xarm6_robotiq.script.v1 | 通过 | 95 | 98 | 官方 3.0.1 |
| maniskill.PushCube-v1.xarm6_robotiq.script.v1 | 通过 | 65 | 83 | 官方 3.0.1 |
| maniskill.StackCube-v1.xarm6_robotiq.script.v1 | 通过 | 84 | 88 | 官方 3.0.1 |
| maniskill.PlugCharger-v1.xarm6_robotiq.script.v1 | 通过 | 179 | 180 | 官方 3.0.1 |
| maniskill.PickCube-v1.panda.ppo.pd_joint_delta_pos.v1 | 通过 | 17 | 50 | 官方 3.0.1 |
| maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pos.v1 | 通过 | 18 | 50 | 官方 3.0.1 |
| maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pose.v1 | 通过 | 14 | 50 | 官方 3.0.1 |
| maniskill.PushCube-v1.panda.ppo.pd_ee_delta_pos.v1 | 通过 | 10 | 50 | 官方 3.0.1 |
| maniskill.PushCube-v1.panda.ppo.pd_ee_delta_pose.v1 | 通过 | 6 | 50 | 官方 3.0.1 |
| maniskill.PushCube-v1.panda.ppo.pd_joint_delta_pos.v1 | 通过 | 12 | 26 | 官方 3.0.1 |
| maniskill.PullCube-v1.panda.ppo.pd_ee_delta_pos.v1 | 通过 | 8 | 14 | 官方 3.0.1 |
| maniskill.PullCube-v1.panda.ppo.pd_ee_delta_pose.v1 | 通过 | 6 | 10 | 官方 3.0.1 |
| maniskill.PullCube-v1.panda.ppo.pd_joint_delta_pos.v1 | 通过 | 12 | 20 | 官方 3.0.1 |
| maniskill.PokeCube-v1.panda.ppo.pd_ee_delta_pos.v1 | 通过 | 40 | 40 | 官方 3.0.1 |
| maniskill.PokeCube-v1.panda.ppo.pd_ee_delta_pose.v1 | 通过 | 33 | 45 | 官方 3.0.1 |
| maniskill.PokeCube-v1.panda.ppo.pd_joint_delta_pos.v1 | 通过 | 18 | 50 | 官方 3.0.1 |
| maniskill.RollBall-v1.panda.ppo.pd_ee_delta_pos.v1 | 通过 | 41 | 45 | 官方 3.0.1 |
| maniskill.RollBall-v1.panda.ppo.pd_ee_delta_pose.v1 | 通过 | 24 | 26 | 官方 3.0.1 |
| maniskill.RollBall-v1.panda.ppo.pd_joint_delta_pos.v1 | 通过 | 49 | 55 | 官方 3.0.1 |
| maniskill.StackCube-v1.panda_wristcam.ppo.pd_ee_delta_pos.v1 | 通过 | 17 | 50 | 官方 3.0.1 |
| maniskill.StackCube-v1.panda_wristcam.ppo.pd_ee_delta_pose.v1 | 通过 | 10 | 34 | 官方 3.0.1 |
| maniskill.StackCube-v1.panda_wristcam.ppo.pd_joint_delta_pos.v1 | 通过 | 12 | 50 | 官方 3.0.1 |
| maniskill.LiftPegUpright-v1.panda.ppo.pd_ee_delta_pose.v1 | 通过 | 11 | 50 | 官方 3.0.1 |
| maniskill.LiftPegUpright-v1.panda.ppo.pd_joint_delta_pos.v1 | 通过 | 12 | 49 | 官方 3.0.1 |
| maniskill.PushT-v1.panda_stick.ppo.pd_ee_delta_pos.v2 | 通过 | 34 | 100 | 官方策略＋历史 IK |
| maniskill.PushT-v1.panda_stick.ppo.pd_ee_delta_pose.v1 | 通过 | 38 | 100 | 官方 3.0.1 |
| maniskill.PushT-v1.panda_stick.ppo.pd_joint_delta_pos.v1 | 通过 | 34 | 100 | 官方 3.0.1 |
| maniskill.TwoRobotPickCube-v1.panda_wristcam.panda_wristcam.ppo.pd_joint_delta_pos.v1 | 通过 | 33 | 100 | 官方 3.0.1 |
| maniskill.TwoRobotStackCube-v1.panda_wristcam.panda_wristcam.ppo.pd_joint_delta_pos.v1 | 通过 | 16 | 100 | 官方 3.0.1 |
| maniskill.AnymalC-Reach-v1.anymal_c.ppo.pd_joint_delta_pos.v1 | 通过 | 60 | 200 | 官方 3.0.1 |
| maniskill.PokeCube-v1.source_replay.v1 | 通过 | 15 | 15 | 官方 3.0.1 |
| maniskill.RollBall-v1.source_replay.v1 | 通过 | 50 | 53 | 官方 3.0.1 |
| maniskill.AnymalC-Reach-v1.source_replay.v1 | 通过 | 66 | 200 | 官方 3.0.1 |
| maniskill.PushT-v1.source_replay.v1 | 通过 | 23 | 99 | 官方 3.0.1 |
| maniskill.TwoRobotPickCube-v1.source_replay.v1 | 通过 | 35 | 100 | 官方 3.0.1 |
| maniskill.TwoRobotStackCube-v1.source_replay.v1 | 通过 | 16 | 82 | 官方 3.0.1 |
| maniskill.PokeCube-v1.panda.source_replay.pd_joint_delta_pos.v1 | 通过 | 14 | 40 | 官方 3.0.1 |
| maniskill.PokeCube-v1.panda.source_replay.pd_ee_delta_pose.v1 | 通过 | 36 | 50 | 官方 3.0.1 |
| maniskill.RollBall-v1.panda.source_replay.pd_ee_delta_pose.v1 | 通过 | 27 | 28 | 官方 3.0.1 |
| maniskill.PushT-v1.panda_stick.source_replay.pd_ee_delta_pose.v1 | 通过 | 17 | 100 | 官方 3.0.1 |
| maniskill.PushT-v1.panda_stick.source_replay.pd_ee_delta_pos.v1 | 未通过 | — | — | 成功筛选，官方单环境 0/888，未进入导出 |
| maniskill.PullCube-v1.panda.source_replay.pd_ee_delta_pose.v1 | 通过 | 5 | 8 | 官方 3.0.1 |
| maniskill.PullCube-v1.panda.source_replay.pd_ee_delta_pos.v1 | 通过 | 6 | 10 | 官方 3.0.1 |
| maniskill.PullCube-v1.panda.source_replay.pd_joint_delta_pos.v1 | 通过 | 11 | 19 | 官方 3.0.1 |
| maniskill.PushCube-v1.panda.source_replay.pd_ee_delta_pos.v1 | 通过 | 5 | 50 | 官方 3.0.1 |
| maniskill.PushCube-v1.panda.source_replay.pd_joint_delta_pos.v1 | 通过 | 12 | 22 | 官方 3.0.1 |
| maniskill.LiftPegUpright-v1.panda.source_replay.pd_joint_delta_pos.v1 | 通过 | 17 | 38 | 官方 3.0.1 |
| maniskill.PushCube-v1.panda.source_replay.pd_ee_delta_pose.v1 | 通过 | 6 | 12 | 官方 3.0.1 |
