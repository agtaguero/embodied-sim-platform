# RoboDojo

资产、任务、布局、环境和匹配权重由[规格](../../config/runtime-specs/robodojo/)固定。
当前协议为 robodojo-simulation42.v1：42 个基础任务、54 个配置、seed 0/1/2，完整范围 6300 例。
各 seed 绑定相应的 ARX-X5 双臂 π0.5 checkpoint，不能交叉复用资格。

原生入口与匹配策略运行时分别执行环境和推理；策略消费三路相机、14 维双臂状态及动作块。
安装只取得推理必需权重，不因资产下载完成就授予模型前向或原生任务资格。
固定资产模板派生的机器人配置必须与当前资产根一致，并进入预检身份。

环境在 envs/robodojo，策略在 envs/policy-robodojo-pi05，独立安装。
策略 transport 诊断工具为 `scripts/validation/validate_robodojo_policy_transport.py`。
历史同模型实例的直接/原生 WebSocket 对照通过，但跨进程数值差异未解决；
合成图像上的前向不能代替真实任务闭环，当前身份须重新验证。

当前没有登记原生合成 provider，后续按上游能力核实，不恢复旧的“永久暂缓”结论。
完整评测、数据和媒体读回按[重测安排](../status.md)执行，不因短调用成功宣称全量通过。
