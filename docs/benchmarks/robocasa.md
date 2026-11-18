# RoboCasa

任务、数据划分与固定来源见[规格](../../config/runtime-specs/robocasa/)。
默认协议 `robocasa-pretrain-default.v4` 使用 pretrain 的 2,500 个厨房场景及对应物体范围。
通过 `/api/robocasa-serial-executions` 提交 50 个有序任务，每任务 50 回合。
atomic_seen、composite_seen、composite_unseen 分别有 18、16、16 个任务。
每任务成功率为成功数除以 50，各组报告组内任务平均值，总体成功率为成功数除以 2,500。
完整默认调用结束后发布总体和分组成绩。

## 评测语义

平台加载固定 OpenPI 完整原始模块，按冻结任务顺序调用 eval_env；
环境、reset、图像处理、动作块消费、终止、统计及录像由原生函数决定。
固定版本的 eval_main 引用了 Args 未声明的 task_soup，平台从 eval_env 进入原生任务循环。

PandaOmron 以 20 Hz 使用三路原生 256×256 RGB、16 维状态和 12 维动作。π0.5 将 RGB 缩放至 224×224，
预测块为 50 步，原生循环每次消费前 5 步。动作含末端、夹爪、底盘、躯干及模式。
反归一化动作按 float64 字节传输，不能先降为 float32，避免改变夹爪/模式阈值。

默认 NumPy seed 7 在整次调用开始时初始化一次，每个任务环境以 seed 7 初始化，回合依次 reset。
构造期 reset 后的下一次 reset 对应回合 0，保留原生 10 个零动作周期。任务沿用 450–4,350 步的原生上限，首次 `info.success` 即结束。
π0.5 在调用开始时以 RNG 0 初始化。独立模型、划分或 seed 的调用可并行，单次调用内的任务与回合串行。
取消后新尝试从首任务开始，不重放已提交动作恢复旧游标。

## 限量实跑验收

2026-11-18 使用公开 π0.5 pretrain 模型，按完整默认方案创建 1 条 2,500 回合的执行序列。
首项 `CloseBlenderLid` 的第 8、16、23 回合原生判定成功，三段成功录像均通过完整解码。
第 3 次成功后取消，共完成 23 回合，其中 20 回合失败。执行记录 `rcs-611a1446766a454ea22f56e910aef950`
已取消，队列和活动租约均为 0，模型和执行租约均已确认回收。完整默认成绩待全量运行。

## 数据

官方源回放和 MimicGen 分别登记。MimicGen 按任务核对场景资产、源池、对象语义与动作段；
不能仅凭任务名或共用文件给所有绑定授予资格。固定配置位于 `config/generation/`。
原始轨迹回放不生成新的独立源，扩增结果必须在目标场景重新成功并通过质量检查。
OpenCabinet/OpenFridge 的生成、运行绑定与来源检查集中在
`local_platform/generation/robocasa_mimicgen_open_multi_door/`。
重测输入通过 `scripts/setup/prepare_mimicgen_task_inputs.py` 按当前固定来源重建；
已经退役的本机 prepared/provenance 路径及其摘要不作为新的绑定输入。
43 项 MimicGen 在当前身份下需要逐项重验，见[合成验收](../guides/native-synthesis-validation.md)。
