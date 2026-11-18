# SimplerEnv

原生便捷别名、场景条目和脚本提取预设见[规格](../../config/runtime-specs/simpler/)。
预设固定机器人、相机、场景及初始化网格，短环境检查不代表完整矩阵。

默认选择 [Visual Matching](../../config/evaluation-protocols/simpler-visual-matching.v1.json)。每个待评模型独立创建执行，Google Robot 2,592 回合、WidowX 288 回合。各组的次数、步数和计分见[默认协议](default-evaluation-protocols.md#simplerenv)。248 个官方配置与策略 seed 0、2、4 组成 744 个可独立调度的调用。同一调用共享策略随机流，按原生顺序串行执行，取消保留已完成回合的录像、动作图和结果。

仿真与策略使用各自的解释器。部署可用 `SIM_PLATFORM_RUNTIME_ROOT` 指定模型和环境安装根。已安装的 Octo-small/base 可以直接选择，Google 与 WidowX 分别使用其原生 `google_robot`、`widowx_bridge` 动作适配。固定两权重的 [Octo Bridge 参考协议](../../config/evaluation-protocols/simpler-octo-bridge.v1.json) 可单独选择。

其他已训练策略由部署在安装根的 `.models/simpler-policies.json` 登记，例如：

```json
{"my-policy":{"name":"My policy","runtime":"policy-my-policy","robots":["Google Robot","WidowX"]}}
```

模型包位于 `.models/simpler/my-policy/`，包含权重与 `policy.py`。独立解释器位于 `.runtimes/envs/policy-my-policy/bin/python`。工厂 `load_policy(package, setup, seed)` 每个配置与 seed 调用一次，返回提供 `reset(task_description)`、`step(image, task_description)`、`visualize_epoch(raw_actions, images, save_path)` 的策略。原生 evaluator 将 RGB 和语言传给策略；`step` 返回原始动作及包含 `world_vector`、`rot_axangle`、`gripper`、`terminate_episode` 的处理后动作。每回合重置模型历史，策略 RNG 跨回合连续。模型声明支持的机器人决定可入队范围，未覆盖的配置保留在完整分母内。

历史检查发现跨进程严格数值差异，原生直接重复也有差异；同实例 RPC 对照通过不证明独立进程可复现。
当前需用新输入重验并定位，不能用接近上游参考分数来补足流程证据。
上游发布参考未提供与本机一致的全部输入身份，不能直接宣布官方成绩复现。

当前未登记三类原生合成方法；这是平台接入范围，不代表已证明上游没有这些能力。
统一状态见[工程状态](../status.md)。

2026-11-18 停跑验收使用 Octo-base。完整 744 个调用入队，试跑开放一个 GPU 槽位。Google 抓罐在 seed 0 的 19 个已结束回合中取得 3 次原生成功，第 3 次后整批取消。3 段成功录像均完整解码，队列、活动及等待租约归零。本次逐一对照了上游脚本展开值和两种机器人的 248 个初始化配置；完整 2,880 回合成绩待全量评测。
