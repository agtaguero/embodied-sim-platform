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

## PPO 评测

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

PushT 的 pd_ee_delta_pos v2 需要固定官方历史位置 IK 实现，不直接换成当前六维 DLS。
源文件从 `.runtimes/sources/maniskill-pusht-controller/` 读取，准备工具为
`scripts/setup/prepare_pusht_position_controller.py`；只绑定任务实例，不修改已安装的公共控制器。

部分 ManiSkill 环境检查、PPO 评测/合成支持独占 GPU 租约，其他入口不能据此推断可并行。
当前准入须按[重测安排](../status.md)重新建立。
