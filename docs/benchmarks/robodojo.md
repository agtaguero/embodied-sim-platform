# RoboDojo

[平台默认协议 v2](../../config/evaluation-protocols/robodojo-simulation42.v2.json) 每模型 6,300 回合。每个执行选择一个兼容检查点，三个布局和采样 seed 共用该组权重。当前适配器支持已登记的 ARX X5 双臂 π0.5 检查点。v1 的逐 seed 权重绑定保留在历史记录中。

默认计划含 54 个配置 × 3 个 seed，共 162 个独立调用。调度器按可用资源分派调用。每个调用使用一个仿真环境和一个策略进程，按原生布局顺序串行执行。完整结果按五维等权计算成功率和进度分，报告三个 seed 的均值和总体标准差。部分运行可查看已完成回合、布局和录像。任务、步数、初始化及终止规则见[默认协议汇总](default-evaluation-protocols.md#robodojo)。

原生入口与匹配策略运行时分别执行环境和推理；策略消费三路相机、14 维双臂状态及动作块。
安装只取得推理必需权重，不因资产下载完成就授予模型前向或原生任务资格。
固定资产模板派生的机器人配置必须与当前资产根一致，并进入预检身份。

环境在 envs/robodojo，策略在 envs/policy-robodojo-pi05，独立安装。
策略 transport 诊断工具为 `scripts/validation/validate_robodojo_policy_transport.py`。
历史同模型实例的直接/原生 WebSocket 对照通过，但跨进程数值差异未解决；
合成图像上的前向不能代替真实任务闭环，当前身份须重新验证。

当前没有登记原生合成 provider，后续按上游能力核实，不恢复旧的“永久暂缓”结论。
完整评测、数据和媒体读回按[重测安排](../status.md)执行，不因短调用成功宣称全量通过。

仿真训练发布包覆盖 34 个评测任务和 1 个辅助 DLC 任务，每个任务提供 100 个回合。固定版任务配置把这 35 个目录中的 20 个按 `datagen` 处理，15 个按 `teleop` 处理。论文说明前者由规划技能生成，后者通过 VR 示教采集。当前发布的仓库提供评测入口；评测的布局文件按配置、评测 seed 和任务编号选择。固定发布版本的原始训练目录包含 3,500 份 HDF5 和 10,500 份 MP4。发布文件清单中能定位的布局均在 Eval_Layout。原生动作回放还缺训练回合的物体和场景初态，或该回合与布局文件的可验证映射。辅助机器人在记忆任务中播放的提示轨迹也需要独立于执行任务的双臂动作核对。[原生发布说明](https://github.com/RoboDojo-Benchmark/RoboDojo/blob/f57e1633ffed59761bc8e568cfe7530c4b33381c/README.md) · [任务配置](https://github.com/RoboDojo-Benchmark/RoboDojo/blob/f57e1633ffed59761bc8e568cfe7530c4b33381c/task/RoboDojo/config/_task.yml) · [论文附录 D](https://arxiv.org/html/2607.04434v1#A4.SS1)

发布版 LeRobot v3 的 3,500 条回合索引逐一核过起止范围，合计 1,856,102 帧、25 Hz。论文报告 1,859,602 帧，两份资料相差 3,500 帧。每个任务抽查首份原始 HDF5，35 份的 29 个字段均相同，均带有 `fix_obs_shift_rgb=shift_drop_first_drop_last+rgb_jpeg` 属性。逐任务核对指令与回合长度时，15 个样本唯一匹配一条 LeRobot 索引，其余 20 个匹配多条；指令和长度不足以建立物理初态映射。全部 3,500 条相差一帧的原因仍缺逐回合转换记录。[固定的数据发布版本](https://huggingface.co/datasets/RoboDojo-Benchmark/RoboDojo/tree/1127bda94f172d757386945af3eb3a6754d1a4e6/data)

2026-11-18 停跑验收使用 π0.5 训练 seed 0 检查点。完整 162 个调用入队，开放一个 GPU 槽位。叠碗标准配置在评测 seed 0 依次完成布局 0–3，其中 0、2、3 成功，布局 1 的原生进度分为 15/100。第 3 次成功后整批取消，9 段成功录像均完整解码，队列、活动和等待租约均归零。完整 6,300 回合成绩待全量评测。
