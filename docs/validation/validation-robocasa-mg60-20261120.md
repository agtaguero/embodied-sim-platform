# RoboCasa MG60 数据生成验收

60 个已发布 MimicGen 原子任务分别从工作台生成一个原生成功回合。平台 LeRobot v3 导出使用 0.4.4 版写入与读回，共 12,408 个控制步，逐回合检查 T 步动作与 T+1 帧原生观测。新增的 17 个 PickPlace 任务还以成功回合保存的真实动作、状态、模型 XML 和场景元数据运行 RoboCasa 官方 v2.1 转换器，并读回腕、左、右三路 256×256 视频，全程 20 Hz。

60 个公开源包共有 6,432 条人工演示，其中新增的 17 包有 1,831 条。工作台每项按发布顺序选前 10 条，600 条中有 591 条通过官方解析，新增任务的 170 条均有效。原始 HDF5 的 demo 名、顺序和 `100_demos` 掩码仍未确认。独立渲染的像素差异可接受。逐任务原生成功与训练读回作为本次数据生成验收条件。候选数统计当前执行身份下的全部工作台尝试。少数任务另用同一官方生成器关闭相机查找种子，只有工作台重新录制并读回成功回合才登记，预筛尝试数单列于 JSON。抽屉取出另检查官方所选源与目标物体类别相同的种子，未进入轨迹生成的类别不匹配计数单列。

| 任务 | 配方 | 包内源数 | 有效 / 选用 | 候选 | 成功种子 | 控制步 | 工作台读回 | 本轮官方 v2.1 读回 |
|---|---|---:|---:|---:|---:|---:|---|---|
| AdjustToasterOvenTemperature | 原有 | 107 | 10 / 10 | 5 | 1125846100 | 197 | 通过 | 见前轮验收 |
| AdjustWaterTemperature | 原有 | 106 | 10 / 10 | 3 | 2808384333 | 181 | 通过 | 见前轮验收 |
| CloseBlenderLid | 原有 | 106 | 10 / 10 | 70 | 3372037154 | 438 | 通过 | 见前轮验收 |
| CloseCabinet | 原有 | 105 | 10 / 10 | 1 | 282129719 | 167 | 通过 | 见前轮验收 |
| CloseDishwasher | 原有 | 111 | 10 / 10 | 3 | 2808384333 | 154 | 通过 | 见前轮验收 |
| CloseDrawer | 原有 | 110 | 10 / 10 | 3 | 2808384333 | 122 | 通过 | 见前轮验收 |
| CloseElectricKettleLid | 原有 | 102 | 8 / 10 | 1 | 3844042475 | 65 | 通过 | 见前轮验收 |
| CloseFridge | 原有 | 106 | 8 / 10 | 1 | 1647960705 | 159 | 通过 | 见前轮验收 |
| CloseFridgeDrawer | 原有 | 111 | 9 / 10 | 3 | 2808384333 | 127 | 通过 | 见前轮验收 |
| CloseMicrowave | 原有 | 105 | 10 / 10 | 2 | 1930590470 | 203 | 通过 | 见前轮验收 |
| CloseOven | 原有 | 107 | 10 / 10 | 8 | 3201421887 | 199 | 通过 | 见前轮验收 |
| CloseStandMixerHead | 原有 | 110 | 10 / 10 | 1 | 3844042475 | 97 | 通过 | 见前轮验收 |
| CloseToasterOvenDoor | 原有 | 110 | 10 / 10 | 6 | 960195042 | 228 | 通过 | 见前轮验收 |
| CoffeeServeMug | 原有 | 108 | 10 / 10 | 2 | 1930590470 | 152 | 通过 | 见前轮验收 |
| CoffeeSetupMug | 原有 | 105 | 10 / 10 | 3 | 2808384333 | 224 | 通过 | 见前轮验收 |
| OpenBlenderLid | 原有 | 106 | 10 / 10 | 1 | 3844042475 | 186 | 通过 | 见前轮验收 |
| OpenCabinet | 原有 | 107 | 10 / 10 | 1 | 2376545934 | 403 | 通过 | 见前轮验收 |
| OpenDishwasher | 原有 | 111 | 10 / 10 | 1 | 4260567583 | 134 | 通过 | 见前轮验收 |
| OpenDrawer | 原有 | 102 | 10 / 10 | 1 | 3844042475 | 201 | 通过 | 见前轮验收 |
| OpenElectricKettleLid | 原有 | 110 | 9 / 10 | 1 | 3844042475 | 137 | 通过 | 见前轮验收 |
| OpenFridge | 原有 | 105 | 9 / 10 | 3 | 2808384333 | 436 | 通过 | 见前轮验收 |
| OpenFridgeDrawer | 原有 | 107 | 10 / 10 | 1 | 1783274004 | 193 | 通过 | 见前轮验收 |
| OpenMicrowave | 原有 | 105 | 10 / 10 | 6 | 960195042 | 275 | 通过 | 见前轮验收 |
| OpenOven | 原有 | 108 | 10 / 10 | 2 | 1930590470 | 149 | 通过 | 见前轮验收 |
| OpenStandMixerHead | 原有 | 109 | 10 / 10 | 1 | 1647960705 | 138 | 通过 | 见前轮验收 |
| OpenToasterOvenDoor | 原有 | 105 | 8 / 10 | 11 | 364532752 | 176 | 通过 | 见前轮验收 |
| PickPlaceCabinetToCounter | 新增 | 106 | 10 / 10 | 2 | 1930590470 | 181 | 通过 | 通过 |
| PickPlaceCounterToBlender | 新增 | 106 | 10 / 10 | 3 | 2808384333 | 274 | 通过 | 通过 |
| PickPlaceCounterToCabinet | 新增 | 108 | 10 / 10 | 6 | 960195042 | 313 | 通过 | 通过 |
| PickPlaceCounterToDrawer | 新增 | 107 | 10 / 10 | 1 | 3844042475 | 234 | 通过 | 通过 |
| PickPlaceCounterToMicrowave | 新增 | 110 | 10 / 10 | 61 | 2572460454 | 363 | 通过 | 通过 |
| PickPlaceCounterToOven | 新增 | 111 | 10 / 10 | 1 | 3844042475 | 281 | 通过 | 通过 |
| PickPlaceCounterToSink | 原有 | 108 | 10 / 10 | 2 | 1930590470 | 229 | 通过 | 见前轮验收 |
| PickPlaceCounterToStandMixer | 新增 | 107 | 10 / 10 | 1 | 3844042475 | 195 | 通过 | 通过 |
| PickPlaceCounterToStove | 新增 | 108 | 10 / 10 | 17 | 2340223087 | 247 | 通过 | 通过 |
| PickPlaceCounterToToasterOven | 新增 | 108 | 10 / 10 | 7 | 191476174 | 228 | 通过 | 通过 |
| PickPlaceDrawerToCounter | 新增 | 103 | 10 / 10 | 61 | 694703351 | 292 | 通过 | 通过 |
| PickPlaceFridgeDrawerToShelf | 新增 | 106 | 10 / 10 | 1 | 3844042475 | 270 | 通过 | 通过 |
| PickPlaceFridgeShelfToDrawer | 新增 | 111 | 10 / 10 | 3 | 2808384333 | 290 | 通过 | 通过 |
| PickPlaceMicrowaveToCounter | 新增 | 112 | 10 / 10 | 9 | 1730100794 | 478 | 通过 | 通过 |
| PickPlaceSinkToCounter | 新增 | 108 | 10 / 10 | 15 | 1261598725 | 223 | 通过 | 通过 |
| PickPlaceStoveToCounter | 新增 | 109 | 10 / 10 | 1 | 3844042475 | 182 | 通过 | 通过 |
| PickPlaceToasterOvenToCounter | 新增 | 106 | 10 / 10 | 1 | 3844042475 | 171 | 通过 | 通过 |
| PickPlaceToasterToCounter | 新增 | 105 | 10 / 10 | 61 | 4053209123 | 298 | 通过 | 通过 |
| PreheatOven | 原有 | 107 | 10 / 10 | 1 | 3201393088 | 187 | 通过 | 见前轮验收 |
| SlideDishwasherRack | 原有 | 100 | 10 / 10 | 4 | 2803297958 | 173 | 通过 | 见前轮验收 |
| SlideOvenRack | 原有 | 113 | 10 / 10 | 1 | 3844042475 | 181 | 通过 | 见前轮验收 |
| SlideToasterOvenRack | 原有 | 105 | 10 / 10 | 1 | 2858920231 | 127 | 通过 | 见前轮验收 |
| StartCoffeeMachine | 原有 | 108 | 10 / 10 | 3 | 2808384333 | 117 | 通过 | 见前轮验收 |
| TurnOffMicrowave | 原有 | 108 | 10 / 10 | 2 | 1930590470 | 159 | 通过 | 见前轮验收 |
| TurnOffSinkFaucet | 原有 | 106 | 10 / 10 | 2 | 1930590470 | 153 | 通过 | 见前轮验收 |
| TurnOffStove | 原有 | 109 | 10 / 10 | 4 | 2803297958 | 251 | 通过 | 见前轮验收 |
| TurnOnBlender | 原有 | 107 | 10 / 10 | 4 | 2803297958 | 126 | 通过 | 见前轮验收 |
| TurnOnElectricKettle | 原有 | 108 | 10 / 10 | 1 | 3844042475 | 120 | 通过 | 见前轮验收 |
| TurnOnMicrowave | 原有 | 107 | 10 / 10 | 1 | 3844042475 | 109 | 通过 | 见前轮验收 |
| TurnOnSinkFaucet | 原有 | 107 | 10 / 10 | 1 | 2858920231 | 183 | 通过 | 见前轮验收 |
| TurnOnStove | 原有 | 104 | 10 / 10 | 1 | 3844042475 | 253 | 通过 | 见前轮验收 |
| TurnOnToaster | 原有 | 108 | 10 / 10 | 1 | 3844042475 | 138 | 通过 | 见前轮验收 |
| TurnOnToasterOven | 原有 | 103 | 10 / 10 | 2 | 1930590470 | 121 | 通过 | 见前轮验收 |
| TurnSinkSpout | 原有 | 109 | 10 / 10 | 1 | 3844042475 | 120 | 通过 | 见前轮验收 |

[逐任务数据与导出摘要](validation-robocasa-mg60-20261120.json) · [原有 43 项验收](validation-robocasa-mimicgen-recipes-20261119.md) · [42 项完整公开源核查](validation-robocasa-public-pools-20261119.md) · [滑动洗碗机架完整公开源核查](validation-robocasa-dishwasher-rack-public100-20261119.md) · [官方数据注册表](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/dataset_registry.py)
