# RoboCasa

任务、数据划分与固定来源见[规格](../../config/runtime-specs/robocasa/)。
原生评测使用 `robocasa-target50-pretrain.v3` 或 `robocasa-target50-target.v3`，
各 50 任务、每任务 50 次、默认 seed 7，通过 `/api/robocasa-serial-executions` 执行。
目录中缺少官方 horizon 映射的任务，其默认环境检查时长不能用于宣称官方评分复现。

## 评测语义

平台加载固定 OpenPI 完整原始模块，按冻结任务顺序调用 eval_env；
环境、reset、图像处理、动作块消费、终止、统计及录像由原生函数决定。
当前固定 eval_main 引用了 Args 未声明的 task_soup，因此没有直接照搬该总入口。

PandaOmron 使用三路 224×224 RGB、16 维状态、12 维动作；
预测块为 50 步，原生循环每次消费前 5 步。动作含末端、夹爪、底盘、躯干及模式。
反归一化动作按 float64 字节传输，不能先降为 float32，避免改变夹爪/模式阈值。
任务序列开始时设置原生随机流，策略 RNG 跨回合连续，不插入额外 reset 或播种。

每个 seed 对应完整选定任务序列。取消后新尝试从首任务开始，不重放已提交动作恢复旧游标。
公开权重为 pretrain multitask，target 结果属于迁移测试，不能标为 target 微调成绩。

## 数据

官方源回放和 MimicGen 分别登记。MimicGen 按任务核对场景资产、源池、对象语义与动作段；
不能仅凭任务名或共用文件给所有绑定授予资格。固定配置位于 `config/generation/`。
原始轨迹回放不生成新的独立源，扩增结果必须在目标场景重新成功并通过质量检查。
OpenCabinet/OpenFridge 的生成、运行绑定与来源检查集中在
`local_platform/generation/robocasa_mimicgen_open_multi_door/`。
重测输入通过 `scripts/setup/prepare_mimicgen_task_inputs.py` 按当前固定来源重建；
已经退役的本机 prepared/provenance 路径及其摘要不作为新的绑定输入。
43 项 MimicGen 在当前身份下需要逐项重验，见[合成验收](../guides/native-synthesis-validation.md)。
