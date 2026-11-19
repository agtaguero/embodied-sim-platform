# SlideDishwasherRack 全部 100 条公开演示验收

使用 `pretrain/atomic/SlideDishwasherRack/20250820` 的完整公开包。按发布的 `episode_index` 0–99 映射为本次 HDF5 的 `demo_0` 至 `demo_99`。**原始 HDF5 的 demo 顺序和原始 `mask/100_demos` 均未确认。** 本轮使用独立的百条源池，走平台任务录制器与数组构建逻辑；已登记配方的常规入口仍绑定前十条。

| 环节 | 实跑结果 |
|---|---|
| 重建输入 | 100 条、19,052 控制步。逐条保留场景 XML 和回合元数据，核对状态数组，并以官方动作正向排列验证 float64 字节。前十条与上次重建输入逐值一致。本轮核验 3,505 项任务资产。 |
| 子任务标注 | 官方 `MG_SlideDishwasherRack` 按保存状态标注 100 条。第一段以 `stage_contact_rack` 为终止信号，随机边界偏移为 10–20 步，第二段到末帧。原生解析器保留 97 条、排除 3 条；逐演示边界和排除原因见 JSON。 |
| 成功回合 | 平台录制尝试 2 个种子，取得成功种子 `3844042475`，共 200 个控制步。两段实际源键依次为 `demo_81`、`demo_89`。首次原生成功在第 191 个控制步（从 1 计）。 |
| 独立官方生成 | 新进程使用相同百条输入、有效源顺序、分段区间和随机种子。在生成入口和 reset 后分别核对 Python、NumPy 和环境 RNG 快照，并核对场景 XML、回合元数据及初态。逐帧检查动作、MuJoCo 状态、时间、原生成功、done、奖励、非图像观测及生成 HDF5 的源标签和 datagen_info。 |
| 在线 RGB | 左相机和腕相机各 200 个控制帧及 1 个终端帧，全程逐通道零容差。左相机 0 个不同通道值，腕相机 0 个。 |
| 官方 LeRobot 导出及读回 | 平台回合和官方回合分别从各自 HDF5 调用固定版官方转换器。两路均为 v2.1、20 Hz，用 LeRobot 0.3.3 逐帧读回。比较 200 行 Parquet 的 12 维动作、16 维状态、任务及语言标注、奖励、done、时间和帧索引，以及三路 256×256 RGB。每路导出各有 600 张解码图像，另用 PyAV 全视频顺序解码并比较像素摘要。两侧 extras 的状态、XML 和回合元数据都已分别读回。 |

本回合指令为“Fully slide the top dishwasher rack out.”。在线逐帧核对结果为 **通过**，官方格式导出读回为 **通过**。这里的验收范围是指定的公开百条源池和一个成功回合。

官方解析器排除了 `demo_34`、`demo_66` 和 `demo_75`。第一次接触对应的第一段结束位置分别为 146、172、132（半开区间的右端点），回合长度分别为 159、187、144。各条的第一段结束位置加 20 都超过回合长度，无法满足第二段至少保留一个控制步的条件。三个回合的原始数据和标注都保留在 HDF5 中。

对照上轮前十条源池，种子 `3844042475` 的初始 MuJoCo 状态摘要相同。前十条下选到 `demo_9` 和 `demo_0`，175 步后失败；本轮选到 `demo_81` 和 `demo_89`，200 步后成功。另一个种子 `2803297958` 在前十条下成功，在百条池中失败。这两个候选说明扩展源池改变了本次实际选源与回合结果，成功率仍需更多回合估计。

[逐演示映射、子任务边界及回合证据](validation-robocasa-dishwasher-rack-public100-20261119.json) · [43 项原始掩码核查](validation-robocasa-source-mask-20261119.md) · [固定版本公开演示](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/SlideDishwasherRack/20250820) · [官方生成模板](https://github.com/robocasa-benchmark/mimicgen/blob/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/exps/templates/robocasa/single_stage/kitchen_drawer/SlideDishwasherRack.json)
