# RoboCasa MimicGen 人工源掩码核查

43 个已登记配方均核对到对应的 RoboCasa365 pretrain/human 发布包。逐项核实了平台前 10 条的轨迹身份。对于原始 HDF5，43 项都缺少原 demo 名和实际写入的 `mask/100_demos` 数组。可确认前 10 条等于官方有序前缀的任务为 0，可确认具体前缀不同的任务为 0，待确认 43 项。本轮按官方选集复跑 0 项。

**数量差异已确认。** 43 个模板均配置 `filter_key="100_demos"`，`start` 和 `n` 沿用默认空值。生成器解码 HDF5 掩码中的所有键，按 `demo_` 后的整数排序，再应用起点和条数限制。官方模板预期使用整个百条源池，平台上轮实际送入解析的是发布索引 0–9 的十条；解析成功数另计。是否属于百条、是否是排序后的前十、是否使用了完整源池是三个独立判断。[官方选源实现](https://github.com/robocasa-benchmark/mimicgen/blob/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/utils/file_utils.py#L40-L75) · [多进程生成入口](https://github.com/robocasa-benchmark/mimicgen/blob/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/scripts/generate_dataset_multicore.py#L126-L132) · [官方默认条数](https://github.com/robocasa-benchmark/mimicgen/blob/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/configs/config.py#L95-L102)

**证据范围。** 按固定注册表的任务、划分和发布日期读取 43 个 Box 归档，再查 NVIDIA 固定版本的 43 个发布目录。目录里逐项只有 `lerobot/` 和 `lerobot.tar`。Box 归档末尾多一个 README；按 NVIDIA 登记的归档长度还原 tar 结束填充后，43 项字节流均匹配对应 LFS SHA-256。检查了全部 4,601 条 episode 的发布索引、元数据、Parquet 字段和状态容器，以及其所属归档的文件清单。另从归档实际读回平台逐任务选用的前 10 条轨迹，比较原生顺序动作、MuJoCo 状态、XML 和回合元数据；430 条均与上轮重建 HDF5 对应。[官方发布目录](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic) · [固定注册表](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/dataset_registry.py)

官方转换器遍历 `data.keys()`，用枚举位置写入 LeRobot 的 `episode_index`。保存到 extras 的是状态、模型 XML 和回合元数据；公开索引给出回合号、指令和长度。所有发布包的 `splits.train` 覆盖全包。本地重建文件中的 `demo_0…demo_9` 是平台命名。GR00T 的 LeRobot 训练加载器还提供按种子打乱发布索引的同名子集功能；该路径无法给出原 HDF5 的掩码数组。[官方转换遍历](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/scripts/dataset_scripts/convert_hdf5_lerobot.py#L234-L250) · [extras 写入](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/lerobot_utils.py#L199-L251) · [LeRobot 训练子集](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/groot_utils/groot_dataset.py#L101-L136)

**本地及模板线索。** 在工作区运行数据、源与资产、缓存、已挂载数据盘及 Downloads 的候选文件中，成功读取 382 个 HDF5 文件头，均未找到该掩码；另外两个不可读文件属于 GPU 资源池测试录像。32 个固定模板写有 2024 年 v0.1 数据路径，11 个指向 2025-07-01 的 pilot 路径。本轮的目标是表中 2025 年 8–9 月的发布源。官方教程通过 `--source` 指定输入文件，模板路径本身无法把早期文件与目标发布源对应起来。[官方生成教程](https://robocasa.ai/docs/build/html/use_cases/mimicgen.html) · [维护者确认的 MimicGen 仓库](https://github.com/robocasa/robocasa/issues/196)

## 逐任务证据

各行的发布版本链接指向该任务固定目录。每项都缺同一发布版的两份内容：① 原 `data` 下的 demo 名及与发布 episode 的身份对应；② `mask/100_demos` 按文件顺序保存的原值。任一项的原 HDF5 若同时带有这两者及轨迹数据，即可通过已核验的动作、状态指纹建立对应。JSON 保留各任务的 Box 和 NVIDIA 摘要、模板具体路径、平台前十指纹及各项待确认字段。

| 配方 | pretrain/human 发布版本 | 发布回合数 | 模板中的 HDF5 来源 | 原始 demo 名 / 掩码有序成员 | 平台前十与官方前十 |
|---|---|---:|---|---|---|
| `AdjustToasterOvenTemperature` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/AdjustToasterOvenTemperature/20250820) | 107 | 2024 v0.1 | 缺①② | 待确认 |
| `AdjustWaterTemperature` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/AdjustWaterTemperature/20250820) | 106 | 2024 v0.1 | 缺①② | 待确认 |
| `CloseBlenderLid` | [20250822](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseBlenderLid/20250822) | 106 | 2024 v0.1 | 缺①② | 待确认 |
| `CloseCabinet` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseCabinet/20250819) | 105 | 2024 v0.1 | 缺①② | 待确认 |
| `CloseDishwasher` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseDishwasher/20250820) | 111 | 2025-07-01 pilot | 缺①② | 待确认 |
| `CloseDrawer` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseDrawer/20250819) | 110 | 2024 v0.1 | 缺①② | 待确认 |
| `CloseElectricKettleLid` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseElectricKettleLid/20250820) | 102 | 2025-07-01 pilot | 缺①② | 待确认 |
| `CloseFridge` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseFridge/20250819) | 106 | 2024 v0.1 | 缺①② | 待确认 |
| `CloseFridgeDrawer` | [20250821](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseFridgeDrawer/20250821) | 111 | 2024 v0.1 | 缺①② | 待确认 |
| `CloseMicrowave` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseMicrowave/20250819) | 105 | 2025-07-01 pilot | 缺①② | 待确认 |
| `CloseOven` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseOven/20250820) | 107 | 2025-07-01 pilot | 缺①② | 待确认 |
| `CloseStandMixerHead` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseStandMixerHead/20250820) | 110 | 2024 v0.1 | 缺①② | 待确认 |
| `CloseToasterOvenDoor` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CloseToasterOvenDoor/20250820) | 110 | 2025-07-01 pilot | 缺①② | 待确认 |
| `CoffeeServeMug` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CoffeeServeMug/20250819) | 108 | 2024 v0.1 | 缺①② | 待确认 |
| `CoffeeSetupMug` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/CoffeeSetupMug/20250819) | 105 | 2024 v0.1 | 缺①② | 待确认 |
| `OpenBlenderLid` | [20250822](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenBlenderLid/20250822) | 106 | 2024 v0.1 | 缺①② | 待确认 |
| `OpenCabinet` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenCabinet/20250819) | 107 | 2024 v0.1 | 缺①② | 待确认 |
| `OpenDishwasher` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenDishwasher/20250820) | 111 | 2025-07-01 pilot | 缺①② | 待确认 |
| `OpenDrawer` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenDrawer/20250819) | 102 | 2024 v0.1 | 缺①② | 待确认 |
| `OpenElectricKettleLid` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenElectricKettleLid/20250820) | 110 | 2025-07-01 pilot | 缺①② | 待确认 |
| `OpenFridge` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenFridge/20250819) | 105 | 2024 v0.1 | 缺①② | 待确认 |
| `OpenFridgeDrawer` | [20250821](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenFridgeDrawer/20250821) | 107 | 2024 v0.1 | 缺①② | 待确认 |
| `OpenMicrowave` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenMicrowave/20250819) | 105 | 2025-07-01 pilot | 缺①② | 待确认 |
| `OpenOven` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenOven/20250820) | 108 | 2025-07-01 pilot | 缺①② | 待确认 |
| `OpenStandMixerHead` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenStandMixerHead/20250820) | 109 | 2024 v0.1 | 缺①② | 待确认 |
| `OpenToasterOvenDoor` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/OpenToasterOvenDoor/20250820) | 105 | 2025-07-01 pilot | 缺①② | 待确认 |
| `PickPlaceCounterToSink` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/PickPlaceCounterToSink/20250819) | 108 | 2024 v0.1 | 缺①② | 待确认 |
| `PreheatOven` | [20250903](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/PreheatOven/20250903) | 107 | 2024 v0.1 | 缺①② | 待确认 |
| `SlideDishwasherRack` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/SlideDishwasherRack/20250820) | 100 | 2024 v0.1 | 缺①② | 待确认 |
| `SlideOvenRack` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/SlideOvenRack/20250820) | 113 | 2024 v0.1 | 缺①② | 待确认 |
| `SlideToasterOvenRack` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/SlideToasterOvenRack/20250820) | 105 | 2024 v0.1 | 缺①② | 待确认 |
| `StartCoffeeMachine` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/StartCoffeeMachine/20250819) | 108 | 2024 v0.1 | 缺①② | 待确认 |
| `TurnOffMicrowave` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnOffMicrowave/20250819) | 108 | 2024 v0.1 | 缺①② | 待确认 |
| `TurnOffSinkFaucet` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnOffSinkFaucet/20250819) | 106 | 2024 v0.1 | 缺①② | 待确认 |
| `TurnOffStove` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnOffStove/20250819) | 109 | 2024 v0.1 | 缺①② | 待确认 |
| `TurnOnBlender` | [20250822](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnOnBlender/20250822) | 107 | 2024 v0.1 | 缺①② | 待确认 |
| `TurnOnElectricKettle` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnOnElectricKettle/20250820) | 108 | 2025-07-01 pilot | 缺①② | 待确认 |
| `TurnOnMicrowave` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnOnMicrowave/20250819) | 107 | 2024 v0.1 | 缺①② | 待确认 |
| `TurnOnSinkFaucet` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnOnSinkFaucet/20250819) | 107 | 2024 v0.1 | 缺①② | 待确认 |
| `TurnOnStove` | [20250819](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnOnStove/20250819) | 104 | 2024 v0.1 | 缺①② | 待确认 |
| `TurnOnToaster` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnOnToaster/20250820) | 108 | 2024 v0.1 | 缺①② | 待确认 |
| `TurnOnToasterOven` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnOnToasterOven/20250820) | 103 | 2024 v0.1 | 缺①② | 待确认 |
| `TurnSinkSpout` | [20250820](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-Manipulation-Kitchen-Demos/tree/522e4ffa3bb9d9729f79b241c65fc9e589f2659c/pretrain/atomic/TurnSinkSpout/20250820) | 109 | 2024 v0.1 | 缺①② | 待确认 |

**SlideDishwasherRack** 的发布包恰有 100 条。若原掩码确有 100 个不同的有效成员，且转换一对一覆盖原文件，它的成员集合就覆盖整包。仍缺原键名及其顺序，无法确定发布索引 0–9 是否为 MimicGen 排序后的前十。其余 42 项发布包各有 102–113 条，连具体哪几条被排除也无法从包内确定。

后续对 SlideDishwasherRack 按发布索引 0–99 单独实跑了完整公开包。100 条均已重建和标注，官方解析器保留 97 条；该实验沿用原始 demo 顺序未确认的结论。[百条公开源实跑记录](validation-robocasa-dishwasher-rack-public100-20261119.md)

剩余 42 项也已按发布顺序完成全包实跑。4,501 条演示全部重建和标注，官方解析器保留 4,402 条。原 HDF5 的 demo 顺序与百条掩码仍待确认。[42 项逐任务源池及回合验收](validation-robocasa-public-pools-20261119.md)

恢复核查所需的最小材料是各任务同版原 HDF5，或发布方出具的等价清单，包含版本标识、有序掩码原值、demo 名及其对应的发布 episode 索引或动作／状态摘要。拿到后可分别核对成员资格、原存储顺序和生成器数字排序，用完整官方选集重新做子任务标注、源选择和成功回合对照。

[43 项机器可读明细](validation-robocasa-source-mask-20261119.json) · [此前基于发布前十的逐任务生成验收](validation-robocasa-mimicgen-recipes-20261119.md)
