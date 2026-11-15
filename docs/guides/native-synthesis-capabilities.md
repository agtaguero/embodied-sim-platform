# G2 原生合成能力范围

2026-11-10 核实，2026-11-11 补充 PushT 官方历史位置控制器绑定。本表区分锁定官方源码中的能力、当前平台代码中的接入，以及当前环境
实际验收。源码存在、环境安装、CPU 测试或历史报告都不能替代本次原生轨迹验收。
逐文件 SHA-256、固定版本链接和版本锁摘要见
[`native-methods.json`](../../config/generation-workbench/native-methods.json)。
这些记录取自锁定 Git 对象及 ManiSkill 3.0.1 包／固定 PPO 源码，没有运行对方环境。

## 固定版本与方法

| 基准（当前任务目录） | 固定版本 | 官方原生方法和范围 | 平台接入配方 |
| --- | --- | --- | --- |
| ManiSkill（53） | mani-skill 3.0.1，SAPIEN 3.0.3；PushT 位置 PPO v2 另锁官方位置 IK `baab60e` | Panda/SO100/xArm6 规划器、PPO、轨迹回放；未在核对范围找到示范扩增入口 | 17 规划器 + 26 PPO + 18 回放 |
| RoboTwin（50） | `ea8b21121ebb3cd201ff5b3fe361944ac94eda3f` | `play_once` 专家及成功判定；官方采集第二阶段可重放保存的左右臂规划路径 | 100 专家（50 任务 × clean/randomized）；独立回放未接入 |
| RoboCasa（365） | `2ce1aecdd76e29b52d32fdb160436c5a3e230b07` | 数据集回放、MimicGen；该版文档称 64/65 原子任务配置了 MimicGen，不代表平台已接入全部 | 12 回放 + **43 MimicGen** |
| LIBERO（130） | `8f1084e3132a39270c3a13ebe37270a43ece2a01` | `create_dataset` 恢复初始状态、执行原动作；人工示范采集不属于自动专家 | 130 回放，覆盖五套任务集 |
| SimplerEnv（72） | `eddb5690749a1e34267807c0f7b5eede323918d7`；ManiSkill2_real2sim `ef7a4d4fdf4b69f2c2154db5b15b9ac8dfe10682` | 官方有 Fractal/Bridge 动作开环回放调试脚本，但目标是 `GraspSingleDummy-v0`，用于机器人轨迹对照，不是当前任务集成功示范 | 三类方法均未接入 |
| RoboDojo（42） | `f57e1633ffed59761bc8e568cfe7530c4b33381c` | README 明确为 `eval-only`；提供客户端、任务和评测结果，未提供本版三类合成入口 | 三类方法均未接入；保留 42 任务、54 配置、6,300 case 的原评测分母 |

RoboCasa 的 MimicGen 还绑定 robosuite `5ce6643f3092639d08f7b0f90ed1c6a84f50552c`、
MimicGen `b89c3b5e02927ceb8599401cc01551a8da21fbf8`、robomimic
`271a76c2d55c8b0f94d3d589f26fcae0d47f64a1`；依赖兼容性限制保留在
[`robocasa-mimicgen.json`](../../config/generation/robocasa-mimicgen.json)，不能据此宣称
已满足所有上游数值依赖。其他基准的引擎、子模块和资产版本保留在各自
`config/runtime-specs/<benchmark>/source.json` 中。

`not_found` 是本次锁定源码与入口审计的范围结论，不等于所有官方版本都没有该能力。
RoboTwin 随机化专家生成不归为示范扩增；LIBERO/RoboCasa 人工遥操作不归为自动专家；
通用 VLA 评测、RoboDojo 的 cuRobo 基础设施和 XPolicyLab 策略服务不归为已提供任务专家。
本版不实现跨引擎合成，也不将回放计为新的独立原始示范。

## 任务与机器人绑定

绑定由 `catalog.recipe_definitions()` 统一提供，不执行环境探测或资产加载。运行目录
和能力索引使用同一组声明；不是维护第二套可执行配方。API `/api/generation-capabilities`
的 `native_methods[].methods[].bindings` 列出每项配方的任务、机器人、后端、控制模式
与当前快照验证状态，前端“锁定来源与接入范围”可逐项查看。

- ManiSkill 规划器任务：DrawSVG、DrawTriangle、LiftPegUpright、PegInsertionSide、
  PickCube、PickCubeSO100、PlaceSphere、PlugCharger、PullCube、PullCubeTool、PushCube、
  StackCube、StackPyramid（均为对应 `-v1`）。机器人限定各配方中的 Panda、PandaWristCam、
  PandaStick、SO100 或 xArm6/Robotiq；不推断任意机器人可替换。
- ManiSkill PPO：AnymalC-Reach、LiftPegUpright、PickCube、PokeCube、PullCube、PushCube、
  PushT、RollBall、StackCube、TwoRobotPickCube、TwoRobotStackCube；机器人与控制模式
  受固定官方模型、动作维度及原生 controller 约束。
- ManiSkill 回放：AnymalC-Reach、LiftPegUpright、PokeCube、PullCube、PushCube、PushT、
  RollBall、TwoRobotPickCube、TwoRobotStackCube；共 18 种已接入源／控制模式组合。
- RoboTwin：50 个任务的 clean/randomized，当前生成接入为 `aloha-agilex`，共 100 配方。
  其他 embodiment 的评测支持不自动成为生成支持。
- RoboCasa：当前回放和 MimicGen 均为 `PandaOmron`、
  `HYBRID_MOBILE_BASE_OSC_POSE`；43 项 MimicGen 保留逐项重验要求。
- LIBERO：五套任务集使用 `Panda`，共 130 个任务绑定；相同源家族在数据转换后仍保持
  一致的训练／验证划分，不能把不同格式当作独立示范。

## 当前环境验证含义

当前 worktree 的 G2 原生验收已通过真实前端分批执行；完成项、未覆盖范围和
逐批证据见[原生合成进度](../progress/native-synthesis-progress.md)。能力索引不会把上述接入数显示为通过数。
仅当快照处于 ready、有检查时间、未过期／缓存恢复／刷新失败，且当前配方绑定和
有效验收身份匹配时，才计入“当前验证”。缺少记录、仅有 `available` 标记、过期结果、
不同机器人／provider／控制模式或不匹配身份均不计入。

该页面是只读投影，不启动探测或授予执行资格；冻结和运行仍须执行原来的严格预检。
版本锁变化会使官方方法审计失效并在页面报告需复核，不默默沿用旧版本结论。
正式 G2 验收仍需通过前端提交全量已声明支持的原生任务，实际获得成功轨迹、质检并
使用锁定官方 LeRobot v3 写入和读回；最终证据写入独立进度记录，不能用本表替代。

PushT 的 `pd_ee_delta_pos` PPO v1 在当前默认控制器下累计356次正式原生尝试无成功。
v2 已明确接入历史官方位置 IK，并在单元58通过前端提交的普通原生reset验收及官方LeRobot写入读回；首候选34步成功。该结果不表示成功率门槛或其他能力的全量验收完成。官方示范所用提交
`baab60ede2e89167c1b7aaed41a9aa8e690a9d1e` 的位置控制器调用三维位置雅可比的
伪逆，而锁定 ManiSkill 3.0.1 的当前实现使用六维雅可比和阻尼最小二乘。
隔离诊断中，相同源初态与权重在当前控制器下执行100步失败，调用精确历史官方
IK 方法后13步成功。该对照只定位控制器兼容性问题，不属于普通原生 reset 的
正式验收，也不证明完整历史运行时等价。v2 使用哈希固定的原始 `compute_ik` 方法，
在 native reset 后仅绑定当前环境实例，保留原生任务、物理、reset、动作裁剪／缩放、
成功判据与100步时限。它不覆盖已安装源码、不修改控制器类，也不采用源初态恢复。
位置动作不再额外约束姿态，轨迹 profile 和 provenance 明确记录此语义及控制器版本。
位姿／关节控制配方仍使用3.0.1的原始控制器；旧v1记录保留，不能登记为v2通过。

来源锁见[`pusht-position-controller.json`](../../config/runtime-specs/maniskill/pusht-position-controller.json)。
先取得该锁中固定提交的两份官方源码，再从已下载缓存离线安装；安装器拒绝摘要不符的
输入或已有损坏目标，不联网、不覆盖Python包：

```bash
.venv/bin/python scripts/setup/prepare_pusht_position_controller.py \
  --source-directory <含pd_ee_pose.py和kinematics.py的已核验缓存目录> \
  --runtime-root "$PWD"
```

代码或执行身份改变后，旧冻结计划失效，须重新冻结并按交接要求完成最终全量前端验收。
当前已完成的历史阶段结果见进度记录，不能用诊断或旧身份替代本轮正式证据。
