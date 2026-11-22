# ManiSkill

正式任务、合法机器人、控制模式、观测和 CPU/CUDA 条件见[规格](../../config/runtime-specs/maniskill/)。
任务采用自身原生默认，不统一强制 Panda 或单一控制模式；渲染和资产条件按任务检查。
当前固定 ManiSkill 3.0.1 的 74 个注册环境中，收录 62 个任务，包含 9 个官方控制任务。
控制任务按原生回报评价；上游没有提供 `info.success` 时，成功率保持为空，不补造成功阈值。
Cartpole、Hopper、Ant 使用任务内置机器人类，保留原生构造默认，不将其标签当作注册机器人 ID 传入。
另外 12 个 Empty、自由绘画及场景模板没有可评分任务目标，列在规格的 `excluded_tasks` 中。
ManiSkill 2 软体任务和外部 ManiSkill-HAB 不属于此固定运行时，不能用场景模板冒充接入。
覆盖范围可对照[官方任务目录](https://maniskill.readthedocs.io/en/latest/tasks/index.html)和
[控制任务表](https://maniskill.readthedocs.io/en/latest/tasks/control/index.html)。

## 默认视觉评测

在评测方案中选择「七任务视觉评测 7×100」，再选择已安装的策略。任务、机器人、种子、步数和计分口径见[已确认协议](default-evaluation-protocols.md#maniskill)。每个支持的任务占用一个独立资源租约，在同一进程中串行完成回合。执行中断后保留已封存的回合和录像，重试从该任务首回合开始。七个任务全部完成后发布平台七任务均值。

部署方在运行时根目录下的 `.models/maniskill-visual.json` 登记可信的 TorchScript 模型。键为模型 ID，值含 `name`、模型文件的绝对 `path`、`sha256` 和支持的任务 ID 列表 `tasks`。平台按所选 ID 核验模型字节、原生源码、资产和驱动。每个部署单独登记其安装路径。模型只覆盖部分任务时，执行页列出不支持的任务，保留完整计划的预算。

策略入口为 `forward(obs: Dict[str, Tensor], instruction: str) -> Tensor`。每个原生相机对应一个 `rgb/<相机名>` 张量，布局为 `[1,H,W,3]`、类型为 uint8。本体与目标字段按实际观测提供，字段前缀为 `agent/` 或 `extra/`。输出为 `[K,A]` 动作块，每回合清空未执行动作，有状态策略可导出 `reset_episode()` 清空历史。默认 `action_adapter=native`，动作须落在任务的原生空间内。

**2026-11-18 本机验收。** 使用公开的 PickCube RGB SAC 权重与原生 Panda 基座相机，动作适配器 `panda_ee_delta_pos` 将末端位移转换为关节增量并保留夹爪动作。可用[导出脚本](../../scripts/setup/export_maniskill_pickcube_rgb.py)将固定原始权重转换为平台策略。权重取自[发布仓库的固定版本](https://github.com/ajaykumaar/RL_RobotArm/tree/a7caf1598bfc36a4dafe48a17f02ca3e31027f69)。

完整计划为 700 回合，这次模型覆盖 PickCube。第 28、66、85 回合触发原生 `success_once`，三个回合的 `success_at_end` 均为假。第 85 回合结束后取消，三个成功回合的录像均已解码，队列、等待和活动租约归零。停跑后以最终读取器核对 85 个完整回合及对应录像，并离线复核导出策略输出和独立随机流。完整七任务成绩留空。

## PPO 参考评测

固定 PPO 候选见[checkpoint 清单](../../config/runtime-specs/maniskill/ppo-checkpoints.json)，
目前登记 26 组任务/机器人/控制模式组合。原版 PPO 入口执行环境、reset 和评分，
原生扁平 state 输入与实际动作维度逐项核对；双机器人动作由原生 wrapper 展平。

结果同时保留 success_once 和 success_at_end，比较以 success_once 为主，不能把二者合并。
跨不同任务/配置的合计不能冒充官方统一榜单。
同设备动作或轨迹对照只证明所覆盖的冻结配置；CPU/GPU 数值差异和官方发布成绩可比性分别处理。

## 数据与控制

原生规划器、官方 PPO 及官方源回放分别登记于 `config/generation/`。
共同源读取、有限候选绑定、同语义回放循环和 PPO 加载共用代码，任务特有初态与控制语义仍保留。
YCB、SO100 等任务按实际机器人、相机、资产和来源配置，不套用其他任务的动作布局。

2026-11-20 修复前对 `maniskill.PickCube-v1.script.v1`（Panda、`pd_joint_pos`）做了单回合验收。
工作台主种子 42 派生的首个候选种子为 3844042475。将该候选种子直接交给 ManiSkill 3.0.1
官方规划器后，两边都在第 93 步首次成功。前 93 条动作和含初态在内的 94 帧基座相机 RGB、
关节位置、速度及所核对的场景状态逐值相同。平台在首次成功时结束，官方在第 94–96 步继续
更新关节目标，夹爪指令维持 -1，最后一步仍成功。官方环境步数上限为 50，平台计划为 250，
因此共同轨迹第 50–93 步的 `truncated` 标记不同。整回合零容差对照未通过。

工作台原生生成验收通过，LeRobot v3 导出读回 1 回合、93 条训练样本，含当前与下一帧相机字段；
随后用相同预算创建的普通生成计划为 `READY`。逐字段计数、最后三条动作及产物摘要见
[PickCube 单回合验收记录](../validation/validation-maniskill-pickcube-synthesis-20261120.json)。

同日的修复前基线覆盖 61 项数据合成配方，包括 17 项运动规划、26 项 PPO 和 18 项官方源回放。
每项均取得一个原生成功回合并完成 LeRobot 读回，共 3,370 条训练样本。59 项取得原版参考轨迹，
两个绘图任务的官方构造接口失败，另有适配后的诊断结果。逐配方的步数、动作与图像差异、
末步成功和对照卡点见[完整验收矩阵](../validation/validation-maniskill-synthesis-matrix-20261120.md)。

当前运动规划录到官方求解器返回，源回放执行所选演示的全部动作，两者均检查末步原生成功。
运动规划的 `max_steps` 是录制上限，求解器轨迹超过时该候选以 `step_budget` 拒绝。
PPO 先执行到配方时限，再按官方发布脚本保留到最后一次成功，整段从未成功时排除。
因此 PPO 生成计划的 `max_steps` 不能小于该时限，否则计划直接阻止。
`rollout_steps` 和 `success_at_horizon` 记录裁切前步数和时限末步状态。参见
[ManiSkill 3.0.1 官方 PPO 演示后处理](https://github.com/haosulab/ManiSkill/blob/v3.0.1/scripts/data_generation/process_rl_trajectories.py)。
质量记录中的 `first_success_step` 从 1 起算，
`success_at_end` 记录最后一步的原生结果。PPO 标签为控制器接收的原始策略动作。
绘图任务采用官方相机尺寸，源回放使用原始首帧物理状态和恢复后采样的首帧观测。

第 `t` 条训练转移对应的官方信号位于原生数组
`state__native_success[t+1]`、`state__native_terminated[t+1]`、`state__native_truncated[t+1]`。
初态的三个占位值为假。LeRobot 中分别读取 `next.privileged_state.native_success`、
`next.privileged_state.native_terminated` 和 `next.privileged_state.native_truncated`。
平台的 `terminated`、`truncated` 保留数据集回合边界语义，历史数据按原格式读取。
2026-11-20 验收时 60 个配方完成同种子逐帧对照和 LeRobot 读回。PushT 位置控制源回放 v1 使用 3.0.1 默认 IK 单环境重放全部 888 条源演示，末步成功数为 0。当天的逐任务结果及历史 IK 诊断见
[修复后验收矩阵](../validation/validation-maniskill-full-trajectories-20261120.md)。

### 官方配方覆盖核查

2026-11-20 核对 ManiSkill 3.0.1 的任务专用规划入口、官方演示发布仓库的固定提交
`d674485bbffdd533914e52d272fdda34c0515608` 和扩展前的平台配方定义。当时的 61 个配方 ID
与上次验收矩阵完全一致。三个官方规划入口的任务集合均已登记（Panda 系列 12、xArm6 4、
SO100 1）。官方发布的 26 份 PPO 权重均与平台清单的 SHA-256 相同，任务和控制模式均有策略生成配方。
参见[固定版官方采集脚本](https://github.com/haosulab/ManiSkill/tree/v3.0.1/scripts/data_generation)
和[固定版演示文件目录](https://huggingface.co/datasets/haosulab/ManiSkill_Demonstrations/tree/d674485bbffdd533914e52d272fdda34c0515608/demos)。

公开目录包含 36 对 HDF5 和 JSON。逐份读取元数据，并用源文件路径及摘要匹配平台回放绑定，
其中 18 对在该基线中已有配方。下表列出本次补充的另外 18 对，回合数来自发布元数据。

| 演示来源 | 任务 | 原始控制模式 | 发布回合数 |
|---|---|---|---:|
| RL | PickCube-v1 | `pd_ee_delta_pos` / `pd_ee_delta_pose` / `pd_joint_delta_pos` | 1,022 / 1,013 / 997 |
| RL | StackCube-v1 | `pd_ee_delta_pos` / `pd_ee_delta_pose` / `pd_joint_delta_pos` | 902 / 995 / 932 |
| RL | LiftPegUpright-v1 | `pd_ee_delta_pose` | 1,015 |
| RL | RollBall-v1 | `pd_ee_delta_pos` | 688 |
| RL | PegInsertionSide-v1 | `pd_joint_delta_pos` | 1,000 |
| 运动规划 | DrawTriangle-v1、PegInsertionSide-v1、PickCube-v1、PlugCharger-v1、PullCubeTool-v1、PushCube-v1、StackCube-v1、StackPyramid-v1 | `pd_joint_pos` | 每项 1,000 |
| 遥操作 | PickCube-v1 | `pd_joint_pos` | 10 |

PickCube 的规划和遥操作演示控制模式相同，来自两份独立源文件。PegInsertionSide 的公开 RL
演示按回合元数据登记为关节增量控制，官方训练脚本另列末端位姿控制。在该固定演示仓库中
未找到对应 PegInsertionSide PPO 权重。AnymalC-Spin-v1、UnitreeG1PlaceAppleInBowl-v1
和 UnitreeG1TransportBox-v1 也有训练命令，该固定发布仓库未提供对应权重。上述 18 项
原始回放入口按已发布轨迹计数。
PushT 位置控制回放 v1 的 1.1.0 版本已通过工作台普通生成准入。

官方 IL 基线还列出 13 个派生数据配置（6 个 state、7 个 RGB）。其中规划源重放会转换
到指定末端控制模式，PushT 的两项使用 `--use-env-states`。这些配置复用上述公开源，
本轮为这组预设分别登记独立配方。参见
[官方 IL 重放脚本](https://github.com/haosulab/ManiSkill/blob/v3.0.1/scripts/data_generation/replay_for_il_baselines.sh)。

新增登记后，ManiSkill 配方共 92 个，其中运动规划 17 个、策略生成 26 个、公开源原动作回放 36 个、IL 派生回放 13 个。每条新增配方按自己的源、控制器和观测模式独立登记工作台资格。两个 PushT 派生模式使用原有 RL 源文件。采集器调用固定版本的官方 `replay_trajectory.main` 和 `RecordEpisode`，按官方 JSON 的回合顺序选源。源归档、HDF5 和 JSON 摘要、原始控制器、目标控制器、仿真后端与观测模式见[绑定清单](../../config/generation/maniskill-public-replays.json)。

原始源重放从官方源状态 0 初始化物理。ManiSkill 3.0.1 的 CPU 记录器在该恢复之后先切除第一条状态，再写 HDF5 的首帧，所以官方文件首个特权状态取自源索引 1，初始观测仍对应源索引 0。发布记录同时注明两个索引。逐步原生成功、terminated、truncated 存入 T+1 状态列，平台回合边界沿用原格式。state 派生模式保留官方扁平状态观察，RGB 派生模式保留相机像素和其他原生观察字段。

PegInsertionSide 的 RL 源保存单环境物体名 `peg_0` 与 `box_with_hole_0`，3.0.1 按合并后的对象名 `peg` 与 `box_with_hole` 恢复。固定源的回合副本重命名这两个 HDF5 键，原始源摘要及名称映射进入生成记录。独立诊断逐帧核对了源索引 42–73 的物体状态值，官方 CPU 重放在该组 32 条中接受 30 条。

工作台的一回合验收使用单环境。官方脚本的 CPU 配置用 10 个独立进程分摊不同演示，两个 PushT GPU 配置分别指定 1024 个 state 环境和 256 个 RGB 环境。单环境参考报告记录实际环境数与官方批宽。独立对照支持使用 `--published-batch` 选取同一源回合所在的连续批次，并按官方脚本设置环境数。原始回放档案准备与独立对照可通过以下入口复现。

```sh
.venv/bin/python scripts/setup/prepare_maniskill_public_replays.py PickCube-v1 "$ARCHIVE"
.runtimes/envs/generation-maniskill/bin/python scripts/validation/compare_maniskill_public_replay.py "$DATASET" "$REPORT" --gpu "$JOB_GPU_UUID"
```

2026-11-20，新增的 31 个配方各生成一个成功回合，工作台用 LeRobot 0.4.4 导出并读回全部 3,299 个动作步。独立官方单环境回放的所有对照字段逐帧零容差一致。11 个 CPU 模仿学习预设分别用 10 个进程回放同一批源演示，选中回合也逐帧一致。[逐配方参考结果](../validation/validation-synthesis-maniskill-comparisons-20261120.json)

PushT 的两个 GPU 预设在官方批宽下均保留了工作台选中的成功回合，动作序列完全一致。RGB 批次保存 235/256 个源回合，选中回合的 101 个观测帧中有 94 帧图像不同，100 步中有 35 步奖励不同。state 配置使用 1,024 个环境处理全部 719 个不同源回合，保存 694 个。选中回合的 101 帧策略状态均有差异，42 步奖励和 21 步原生成功、终止信号有差异。两个回合在官方批回放末步均成功。[逐字段计数与首个差异](../validation/validation-synthesis-maniskill-comparisons-20261120.json)

PushT 的 PPO 位置控制 v2 和原始位置控制源回放 v1（配方版本 1.1.0）使用演示采集提交的三维位置 IK。
源文件从 `.runtimes/sources/maniskill-pusht-controller/` 读取，准备工具为
`scripts/setup/prepare_pusht_position_controller.py`；只绑定任务实例，不修改已安装的公共控制器。

#### 旧 PushT 位置源回放复验（2026-11-21）

配方 ID 为 `maniskill.PushT-v1.panda_stick.source_replay.pd_ee_delta_pos.v1`。演示元数据指向 `baab60ede2e89167c1b7aaed41a9aa8e690a9d1e`。该版本用平移雅可比伪逆计算关节增量。原配方使用 3.0.1 默认六维阻尼求解，位置动作相同也会得到不同关节目标。旧对照中 `traj_50` 在第 27 步首次成功，到第 97 步末步失败，平台与默认官方回放的 13 个字段逐帧相同。

1.1.0 在单环境重置并恢复源初态后，对该机器人实例绑定经过 SHA-256 核对的采集版本位置 IK。任务、物理和成功判定使用 ManiSkill 3.0.1，完整执行演示的原始动作，以末步原生成功为准。

| 正式工作台验收项 | 结果 |
|---|---|
| 原生任务 `gen-00f54aa94cb04b5a9b58` | 配方种子 130 选择 `traj_155`，源初态种子 1254460376。1 个候选、1 个成功回合。第 28 步首次成功，第 60 步末步成功 |
| 独立官方单环境回放 | 相同源、初态及采集版本位置 IK。60 步动作、奖励与 3 项原生逐步信号，61 帧 RGB、关节位置/速度与 5 项场景状态，共 13 个字段逐帧零差异 |
| LeRobot v3 | 数据集 `dataset-gen-00f54aa94cb04b5a9b58`，官方读取器 0.4.4 读回 1 回合、60 条训练转移，覆盖当前与下一帧相机图像。工作台下载 ZIP 通过 CRC 检查 |
| 普通生成 | 登记新执行身份后，从正式工作台冻结普通 `DATASET` 计划 `gplan-59c0b2d541dc45379a8e`，状态 `READY`，开始生成按钮可用 |

位置 IK 提取到共享目录后，3 个 PushT PPO 配方的执行身份也更新。正式工作台分别为关节位置（`gen-e4ce427b485d4c7f930b`）、末端位姿（`gen-6afb798e9dc048d5a527`）和末端位置（`gen-6fae1fd890614e08b148`）各重新生成一个成功回合，均通过 LeRobot 读回和新身份登记。

正式目录扫描逐项对照上次验收的 454 个配方，仅本项新增普通生成资格。ManiSkill 为 92/92，全平台为 394/454。

验收种子选自历史诊断中末步成功的源。此次实跑覆盖一个回合，888 条源在修复后的总体成功率尚未测量。

部分 ManiSkill 环境检查、PPO 评测/合成支持独占 GPU 租约，其他入口不能据此推断可并行。
当前准入须按[重测安排](../status.md)重新建立。
