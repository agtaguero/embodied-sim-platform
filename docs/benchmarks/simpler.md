# SimplerEnv

原生便捷别名、场景条目和脚本提取预设见[规格](../../config/runtime-specs/simpler/)。
预设固定机器人、相机、场景及初始化网格，短环境检查不代表完整矩阵。

当前模型评测为 Octo-small/base 的 WidowX 四任务，使用 `simpler-octo-bridge.v1`。
源版本、两个 checkpoint 和 tokenizer 由[Octo 规格](../../config/runtime-specs/policy-octo/)固定。
仿真在 envs/simpler，策略在 envs/policy-octo；不共享 site-packages。

原始 OctoInference 负责图像、历史帧、语言、reset 和动作后处理，原生 evaluator 负责控制周期与终止。
原生脚本的默认范围包含两权重、四任务、策略 RNG 0/2/4、每次 24 例；完整 576 例和自定义短测分开记录。
传输必须保留原始/处理后动作和 RNG 语义，不通过自动重试更换随机流。

历史检查发现跨进程严格数值差异，原生直接重复也有差异；同实例 RPC 对照通过不证明独立进程可复现。
当前需用新输入重验并定位，不能用接近上游参考分数来补足流程证据。
上游发布参考未提供与本机一致的全部输入身份，不能直接宣布官方成绩复现。

当前未登记三类原生合成方法；这是平台接入范围，不代表已证明上游没有这些能力。
统一状态见[工程状态](../status.md)。
