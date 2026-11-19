# RoboCasa 剩余 42 项完整公开源验收

覆盖 42 个公开 pretrain/human 包、4,501 条演示。按发布索引递增重建 HDF5，用各任务固定的官方接口完成 4,501 条标注、共 798,345 个源控制步。官方解析后保留 4,402 条，排除 99 条，其中 71 条缺少终止信号变化，28 条不满足子任务边界偏移的严格先后条件。原始 HDF5 的 demo 名顺序和 `mask/100_demos` 仍未确认。

平台任务录制器取得 42 个成功回合。独立官方生成的逐帧零容差核对通过 37/42，官方 LeRobot 导出及读回通过 31/42，两项同时通过 29/42。只在在线核对环节未通过 2 项，只在导出读回环节未通过 8 项，两项均未通过 3 项。SlideDishwasherRack 的百条实跑单独记录。

## 逐任务结果

回合列给出成功种子和控制步数。排除原因括号内为源演示数；逐个被排除的 demo 键、终止信号或边界端点见 JSON。在线 RGB 差异按两台相机全部控制帧和终端帧中不相等的通道值计数。

| 配方 | 公开源数 | 有效源数 | 排除原因 | 成功种子 / 控制步 | 在线逐帧 | LeRobot 读回 | 验收或阻塞环节 |
|---|---:|---:|---|---|---|---|---|
| `AdjustToasterOvenTemperature` | 107 | 107 | 无 | 1930590470 / 149 | 通过 | 读完，3,499,697 个 RGB 通道值不同 | LeRobot 视频读回（腕） |
| `AdjustWaterTemperature` | 106 | 106 | 无 | 2808384333 / 138 | 通过 | 通过 | 通过 |
| `CloseBlenderLid` | 106 | 106 | 无 | 2808384333 / 295 | 通过 | 读完，22,297,739 个 RGB 通道值不同 | LeRobot 视频读回（腕） |
| `CloseCabinet` | 105 | 104 | 第 3 段不满足边界偏移的严格先后条件（1） | 2201912860 / 177 | 通过 | 通过 | 通过 |
| `CloseDishwasher` | 111 | 111 | 无 | 3844042475 / 170 | 通过 | 通过 | 通过 |
| `CloseDrawer` | 110 | 110 | 无 | 2808384333 / 150 | 通过 | 通过 | 通过 |
| `CloseElectricKettleLid` | 102 | 91 | 第 1 段 stage_contact_lid 无变化（11） | 3844042475 / 81 | 通过 | 通过 | 通过 |
| `CloseFridge` | 106 | 87 | 第 3 段不满足边界偏移的严格先后条件（19） | 1647960705 / 114 | 通过 | 读完，396 个 RGB 通道值不同 | LeRobot 视频读回（腕） |
| `CloseFridgeDrawer` | 111 | 106 | 第 2 段不满足边界偏移的严格先后条件（5） | 2808384333 / 139 | 通过 | 读完，3,805,295 个 RGB 通道值不同 | LeRobot 视频读回（右） |
| `CloseMicrowave` | 105 | 105 | 无 | 2803297958 / 216 | 通过 | 通过 | 通过 |
| `CloseOven` | 107 | 107 | 无 | 1392417538 / 215 | 通过 | 通过 | 通过 |
| `CloseStandMixerHead` | 110 | 110 | 无 | 2808384333 / 98 | 通过 | 读完，101,662 个 RGB 通道值不同 | LeRobot 视频读回（左） |
| `CloseToasterOvenDoor` | 110 | 110 | 无 | 960195042 / 139 | 通过 | 通过 | 通过 |
| `CoffeeServeMug` | 108 | 108 | 无 | 1930590470 / 202 | 通过 | 通过 | 通过 |
| `CoffeeSetupMug` | 105 | 105 | 无 | 4044540089 / 291 | 通过 | 通过 | 通过 |
| `OpenBlenderLid` | 106 | 106 | 无 | 2803297958 / 183 | 通过 | 读完，10,504 个 RGB 通道值不同 | LeRobot 视频读回（腕） |
| `OpenCabinet` | 107 | 107 | 无 | 3348616080 / 501 | 27 个通道值不同 | 读完，20,217,002 个 RGB 通道值不同 | 在线 RGB、LeRobot 视频读回（右、腕） |
| `OpenDishwasher` | 111 | 110 | 第 1 段 stage_contact_handle 无变化（1） | 2803297958 / 154 | 通过 | 通过 | 通过 |
| `OpenDrawer` | 102 | 102 | 无 | 2803297958 / 197 | 通过 | 通过 | 通过 |
| `OpenElectricKettleLid` | 110 | 106 | 第 1 段 stage_contact_button 无变化（4） | 3844042475 / 102 | 通过 | 通过 | 通过 |
| `OpenFridge` | 105 | 75 | 第 1 段 stage_contact_handle_1 无变化（19）；第 3 段 stage_contact_handle_2 无变化（11） | 960195042 / 444 | 通过 | 通过 | 通过 |
| `OpenFridgeDrawer` | 107 | 106 | 第 2 段不满足边界偏移的严格先后条件（1） | 2546213748 / 164 | 116 个通道值不同 | 读完，10,633,130 个 RGB 通道值不同 | 在线 RGB、LeRobot 视频读回（右、腕） |
| `OpenMicrowave` | 105 | 104 | 第 1 段 stage_contact_handle 无变化（1） | 3844042475 / 370 | 通过 | 读完，10,570,504 个 RGB 通道值不同 | LeRobot 视频读回（右） |
| `OpenOven` | 108 | 108 | 无 | 1930590470 / 178 | 通过 | 通过 | 通过 |
| `OpenStandMixerHead` | 109 | 109 | 无 | 3844042475 / 118 | 通过 | 通过 | 通过 |
| `OpenToasterOvenDoor` | 105 | 81 | 第 1 段 stage_contact_handle 无变化（24） | 1125846100 / 162 | 通过 | 通过 | 通过 |
| `PickPlaceCounterToSink` | 108 | 108 | 无 | 1930590470 / 239 | 通过 | 通过 | 通过 |
| `PreheatOven` | 107 | 107 | 无 | 2803297958 / 260 | 通过 | 读完，4,221,992 个 RGB 通道值不同 | LeRobot 视频读回（腕） |
| `SlideOvenRack` | 113 | 112 | 第 2 段不满足边界偏移的严格先后条件（1） | 1930590470 / 282 | 通过 | 通过 | 通过 |
| `SlideToasterOvenRack` | 105 | 105 | 无 | 2808384333 / 123 | 1 个通道值不同 | 通过 | 在线 RGB |
| `StartCoffeeMachine` | 108 | 108 | 无 | 1930590470 / 114 | 通过 | 通过 | 通过 |
| `TurnOffMicrowave` | 108 | 108 | 无 | 2803297958 / 134 | 通过 | 通过 | 通过 |
| `TurnOffSinkFaucet` | 106 | 106 | 无 | 1930590470 / 118 | 通过 | 通过 | 通过 |
| `TurnOffStove` | 109 | 109 | 无 | 3844042475 / 366 | 通过 | 通过 | 通过 |
| `TurnOnBlender` | 107 | 107 | 无 | 2803297958 / 107 | 57 个通道值不同 | 读完，9,785,303 个 RGB 通道值不同 | 在线 RGB、LeRobot 视频读回（腕） |
| `TurnOnElectricKettle` | 108 | 108 | 无 | 1930590470 / 105 | 通过 | 通过 | 通过 |
| `TurnOnMicrowave` | 107 | 107 | 无 | 3844042475 / 129 | 通过 | 通过 | 通过 |
| `TurnOnSinkFaucet` | 107 | 107 | 无 | 483343572 / 270 | 通过 | 通过 | 通过 |
| `TurnOnStove` | 104 | 104 | 无 | 3844042475 / 154 | 通过 | 通过 | 通过 |
| `TurnOnToaster` | 108 | 107 | 第 2 段不满足边界偏移的严格先后条件（1） | 1930590470 / 94 | 通过 | 通过 | 通过 |
| `TurnOnToasterOven` | 103 | 103 | 无 | 1930590470 / 288 | 9 个通道值不同 | 通过 | 在线 RGB |
| `TurnSinkSpout` | 109 | 109 | 无 | 3844042475 / 130 | 通过 | 通过 | 通过 |

## 核查口径

每项单独验证公开归档摘要，按 `episode_index` 将全部轨迹映射到本次重建的 `demo_0…N-1`。逐条核对 float64 动作经官方正向排列后与 Parquet 原字节一致，保留 MuJoCo 状态、场景 XML 和回合元数据。独立按标注信号和模板偏移检查官方解析器的有效键、段边界及排除原因。动态任务的缺席阶段保留官方哨兵值。

本轮使用隔离完整源池与平台录制器，常规登记入口仍绑定前十条。平台侧和独立官方进程使用同一 prepared HDF5、同一有效源顺序与成功种子。逐一检查生成入口和 reset 后的 Python、NumPy、环境 RNG 快照，初始状态、XML 和回合元数据；对照动作、状态、源标签、datagen_info、奖励、成功、终止、时刻及所有观测。左、腕两路在线 128×128 RGB 连同终端帧按字节比较。42 项均由独立进程按成功种子重置到相同初态和 RNG 状态。动作、状态、源标签、时间、奖励、成功、终止和非图像观测全部逐帧一致。场景 XML 按结构和属性核对，OBJ 网格显式或默认的相同 MIME 类型按语义核对。

对平台及官方回合分别调用 RoboCasa 固定版 LeRobot 转换器，按 v2.1、20 Hz 检查全部帧的动作、状态、语言及任务标注、奖励、done、索引与时刻。完成两侧全帧读回及独立解码的任务共 42 项、8,060 个训练帧。每侧从腕、左、右相机共读回 24,180 张 256×256 图像。两侧各自的 extras 状态、模型 XML 和回合元数据均已读回，并用 PyAV 独立顺序解码整段视频。11 项的差异定位在解码视频，Parquet 与非图像读回字段在全部 42 项中一致。

逐任务 JSON 中记录了在线差异的首帧、坐标及通道值，也记录了导出读回差异的首个位置和涉及帧数。导出按官方流程从 HDF5 状态重新渲染并编码；在线相机与导出相机的分辨率不同，验收分别在各自的同规格平台／官方输出间进行。

[固定版公开演示](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic) · [官方源标注入口](https://github.com/robocasa-benchmark/mimicgen/blob/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/scripts/prepare_src_dataset.py) · [官方 LeRobot 转换器](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/scripts/dataset_scripts/convert_hdf5_lerobot.py)

[机器可读逐任务明细](validation-robocasa-public-pools-20261119.json) · [SlideDishwasherRack 单项百条验收](validation-robocasa-dishwasher-rack-public100-20261119.md) · [43 项原始掩码核查](validation-robocasa-source-mask-20261119.md)
