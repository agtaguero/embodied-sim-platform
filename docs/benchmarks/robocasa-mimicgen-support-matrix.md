# RoboCasa 官方 MimicGen 支持矩阵与 G2 批次

2026-10-28，G2.0 静态审核。沿用 G1 四仓版本和有效数据；本阶段未执行新仿真或完整回归。
机器清单含逐模板配置、接口、子任务、源码行号/摘要和首批逐示范身份：
[G2.0 审核记录](../validation/validation-robocasa-mimicgen-g2-scope.json)。进度以
[阶段账本](../design/data-generation-benchmark-plan.md)为准。

当前遵守[统一验收政策](../guides/data-generation-acceptance-policy.md)：新正式批次目标为每项10条；
有界执行结束后，至少1条真实成功且全部适用数据审计通过可部分准入，另记实际数量、
原目标与停止原因；0条仍不准入。身份、完整性、官方成功定义、划分、导出和训练
读回要求保持。历史 G2.0/G2.1 快照、旧正式目标及实际20条结果不追溯改写。

## 2026-10-30 当前收口结果（G2.23）

固定四仓版本下，65个当前原子任务已逐项归类：**43项已准入、17项映射待证、
5项任务专属入口未明确**。42项精确同名和1项官方教程明确映射，与已实现配方、
任务/provider绑定及准入集合完全一致，没有已证明绑定的漏接项。43个任务绑定
使用42个独立provider注册（OpenDrawer/CloseDrawer共用一个），不能混用这两个计数。

其中38项达到适用验收门槛并以 passed 准入，5项按部分成功规则准入。
CloseToasterOvenDoor 的11条按调整后的10条门槛通过，原20条目标未达的历史保持；
不能把当前 passed 状态解释为所有旧目标均已达成。当前5项部分准入如下：

| 任务 | 已审计成功 / 原目标 | 原停止原因 |
|---|---:|---|
| CloseBlenderLid | 1 / 10 | cumulative_wall_budget |
| CloseCabinet | 5 / 10 | cumulative_wall_budget |
| OpenCabinet | 2 / 10 | cumulative_wall_budget |
| OpenDishwasher | 6 / 10 | candidate_budget |
| OpenFridge | 6 / 10 | cumulative_wall_budget |

本次复用既有完整原生审计，只核对官方源码、当前provider摘要、报告SHA、元数据
验收字段，以及同一产品版本的已部署目录快照。HDF5仅查存在及大小，未重新读取或
审计数组，也未运行新候选、准备、下载、全回归或服务刷新。
逐任务记录与证据见[G2.23静态收口记录](../validation/validation-robocasa-mimicgen-g2-scope-closeout.json)。

17项名称映射待证任务仍具有官方MG数据发布路径，但不能据此推断旧PnP模板可用于
当前PickPlace任务；需要官方明确绑定当前任务、模板、配置和接口，再审核真实源数据。
另5项（NavigateKitchen、MakeIcedCoffee、CheesyBread、LowerHeat、PackDessert）需先找到
该冻结版本的任务专属生成入口及完整契约。这22项逐项保留未准入原因和重开条件，
属于官方依据尚未明确，不能称为“官方永久不支持”或自行创造接入。

因此，可收口的是**本冻结版本已有明确依据的43项范围**；不代表65项原子任务或全部
RoboCasa环境均已支持合成。后续按RoboTwin→ManiSkill推进，RoboTwin先审核既有证据
与当前政策，仍不对未明确的RoboCasa任务开放准入。下文65项表格及旧模板表保持G2.0
历史快照，当前状态以本节、逐任务收口记录和阶段账本为准。

## 固定依据与口径

| 官方仓库 | 固定 commit |
|---|---|
| robocasa | [2ce1aecdd76e](https://github.com/robocasa/robocasa/tree/2ce1aecdd76e29b52d32fdb160436c5a3e230b07) |
| robosuite | [5ce6643f3092](https://github.com/ARISE-Initiative/robosuite/tree/5ce6643f3092639d08f7b0f90ed1c6a84f50552c) |
| mimicgen | [b89c3b5e0292](https://github.com/robocasa-benchmark/mimicgen/tree/b89c3b5e02927ceb8599401cc01551a8da21fbf8) |
| robomimic | [271a76c2d55c](https://github.com/ARISE-Initiative/robomimic/tree/271a76c2d55c8b0f94d3d589f26fcae0d47f64a1) |

核对依据为固定版本的[任务与数据注册表](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/dataset_registry.py)、
[原子环境导入](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/__init__.py)、
[MimicGen 模板目录](https://github.com/robocasa-benchmark/mimicgen/tree/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/exps/templates/robocasa/single_stage)及配置/接口源码。

- 65 个当前原子任务、65 个唯一模板；42 项精确同名，1 项有教程明确映射，22 个旧模板名仍未绑定当前任务。
- 60 个原子任务有官方 MG 数据发布路径；这不自动证明当前模板可生成。另 5 项未找到任务专属入口，暂不接入。
- 64 个模板有对应配置注册名；63 个有同拼写接口。63 对静态子任务键匹配，不代表当前环境运行成功。
- 本机保留 12 项官方输入、1291 条示范。其中 G1 已验证 1 项，首批 2 项可复用输入，其余 9 项需先解决旧模板名称映射。
- 当前目录共 365 个原生任务；固定数据表登记 317 个任务（65 原子、252 复合），复合项没有 MG 发布路径。不能把环境数当合成支持数。

[官方教程](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/docs/use_cases/mimicgen.md#L23)的“64/65”描述与本版本的具体模板/发布路径口径不同。
本矩阵优先记录可追溯的具体入口与缺口，不将“未找到”写成“官方永久不支持”。

## 共同支持边界

模板本身未固定任务、机器人、夹爪或接口覆盖值；实际名称及控制来自源 `env_args`，
接口来自官方 prepare 参数或 `datagen_info`。不能仅凭模板名或通用 CLI 可传参推断机器人/多引擎支持。

首批限定 robosuite/MuJoCo、PandaOmron、HYBRID_MOBILE_BASE + 右臂 OSC_POSE（delta/base）。
12 项本机输入均逐项核对原始元数据；未下载项的机器人和控制仍未知。源采集版本
RoboCasa 0.5.1 / robosuite 1.5.2 / MuJoCo 3.3.1 与当前运行组合不同，须逐任务验证。

沿用 G1 的隔离兼容环境及当前官方 [env_utils](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/env_utils.py#L91) 的
`pretrain/-2/-2`。历史 `train` 默认、v0.1 路径与 `100_demos` mask 不能直接照搬；
使用实际官方 LeRobot 元数据转换并由官方 prepare 标注，不伪造 mask 或分段。依赖环境
未完全满足历史 NumPy/Torch pins；不宣称全上游依赖兼容。成功仍按官方 any-step OR，
最终状态成功另记；不修改专家、控制、随机化或成功条件。

## 当前 65 个原子任务

“缺本机源”仅指源未在本机保留，不代表官方缺少发布；“映射待证”禁止按前缀猜别名。
本表为 G2.0 时点快照，当时除 G1 外均未原生准入；后续进度以阶段账本为准。
每行环境类、注册位置、源路径和身份详见机器清单；
模板完整子任务配置另按唯一模板索引保存，避免重复统计。

| 当前任务 | 已证明模板 | 本机示范 | 状态 |
|---|---|---:|---|
| AdjustToasterOvenTemperature | AdjustToasterOvenTemperature | — | 同名依据齐，缺本机源 |
| AdjustWaterTemperature | AdjustWaterTemperature | — | 同名依据齐，缺本机源 |
| CloseBlenderLid | CloseBlenderLid | — | 同名依据齐，缺本机源 |
| CloseCabinet | CloseCabinet | — | 同名依据齐，缺本机源 |
| CloseDishwasher | CloseDishwasher | — | 同名依据齐，缺本机源 |
| CloseDrawer | CloseDrawer | 110 | 首批输入就绪，待原生 |
| CloseElectricKettleLid | CloseElectricKettleLid | — | 同名依据齐，缺本机源 |
| CloseFridge | CloseFridge | — | 同名依据齐，缺本机源 |
| CloseFridgeDrawer | CloseFridgeDrawer | — | 同名依据齐，缺本机源 |
| CloseMicrowave | CloseMicrowave | — | 同名依据齐，缺本机源 |
| CloseOven | CloseOven | — | 同名依据齐，缺本机源 |
| CloseStandMixerHead | CloseStandMixerHead | — | 同名依据齐，缺本机源 |
| CloseToasterOvenDoor | CloseToasterOvenDoor | — | 同名依据齐，缺本机源 |
| CoffeeServeMug | CoffeeServeMug | — | 同名依据齐，缺本机源 |
| CoffeeSetupMug | CoffeeSetupMug | — | 同名依据齐，缺本机源 |
| NavigateKitchen | — | — | 未找到任务专属生成入口 |
| OpenBlenderLid | OpenBlenderLid | — | 同名依据齐，缺本机源 |
| OpenCabinet | OpenCabinet | — | 同名依据齐，缺本机源 |
| OpenDishwasher | OpenDishwasher | — | 同名依据齐，缺本机源 |
| OpenDrawer | OpenDrawer | 102 | 首批输入就绪，待原生 |
| OpenElectricKettleLid | OpenElectricKettleLid | — | 同名依据齐，缺本机源 |
| OpenFridge | OpenFridge | — | 同名依据齐，缺本机源 |
| OpenFridgeDrawer | OpenFridgeDrawer | — | 同名依据齐，缺本机源 |
| OpenMicrowave | OpenMicrowave | — | 同名依据齐，缺本机源 |
| OpenOven | OpenOven | — | 同名依据齐，缺本机源 |
| OpenStandMixerHead | OpenStandMixerHead | — | 同名依据齐，缺本机源 |
| OpenToasterOvenDoor | OpenToasterOvenDoor | — | 同名依据齐，缺本机源 |
| PickPlaceCabinetToCounter | — | 106 | MG 已发布，模板映射待证 |
| PickPlaceCounterToBlender | — | — | MG 已发布，模板映射待证 |
| PickPlaceCounterToCabinet | — | 108 | MG 已发布，模板映射待证 |
| PickPlaceCounterToDrawer | — | 107 | MG 已发布，模板映射待证 |
| PickPlaceCounterToMicrowave | — | 110 | MG 已发布，模板映射待证 |
| PickPlaceCounterToOven | — | — | MG 已发布，模板映射待证 |
| PickPlaceCounterToSink | PnPCounterToSink | 108 | G1 已准入 |
| PickPlaceCounterToStandMixer | — | — | MG 已发布，模板映射待证 |
| PickPlaceCounterToStove | — | 108 | MG 已发布，模板映射待证 |
| PickPlaceCounterToToasterOven | — | — | MG 已发布，模板映射待证 |
| PickPlaceDrawerToCounter | — | 103 | MG 已发布，模板映射待证 |
| PickPlaceFridgeDrawerToShelf | — | — | MG 已发布，模板映射待证 |
| PickPlaceFridgeShelfToDrawer | — | — | MG 已发布，模板映射待证 |
| PickPlaceMicrowaveToCounter | — | 112 | MG 已发布，模板映射待证 |
| PickPlaceSinkToCounter | — | 108 | MG 已发布，模板映射待证 |
| PickPlaceStoveToCounter | — | 109 | MG 已发布，模板映射待证 |
| PickPlaceToasterOvenToCounter | — | — | MG 已发布，模板映射待证 |
| PickPlaceToasterToCounter | — | — | MG 已发布，模板映射待证 |
| PreheatOven | PreheatOven | — | 同名依据齐，缺本机源 |
| SlideDishwasherRack | SlideDishwasherRack | — | 同名依据齐，缺本机源 |
| SlideOvenRack | SlideOvenRack | — | 同名依据齐，缺本机源 |
| SlideToasterOvenRack | SlideToasterOvenRack | — | 同名依据齐，缺本机源 |
| StartCoffeeMachine | StartCoffeeMachine | — | 同名依据齐，缺本机源 |
| TurnOffMicrowave | TurnOffMicrowave | — | 同名依据齐，缺本机源 |
| TurnOffSinkFaucet | TurnOffSinkFaucet | — | 同名依据齐，缺本机源 |
| TurnOffStove | TurnOffStove | — | 同名依据齐，缺本机源 |
| TurnOnBlender | TurnOnBlender | — | 同名依据齐，缺本机源 |
| TurnOnElectricKettle | TurnOnElectricKettle | — | 同名依据齐，缺本机源 |
| TurnOnMicrowave | TurnOnMicrowave | — | 同名依据齐，缺本机源 |
| TurnOnSinkFaucet | TurnOnSinkFaucet | — | 同名依据齐，缺本机源 |
| TurnOnStove | TurnOnStove | — | 同名依据齐，缺本机源 |
| TurnOnToaster | TurnOnToaster | — | 同名依据齐，缺本机源 |
| TurnOnToasterOven | TurnOnToasterOven | — | 同名依据齐，缺本机源 |
| TurnSinkSpout | TurnSinkSpout | — | 同名依据齐，缺本机源 |
| MakeIcedCoffee | — | — | 未找到任务专属生成入口 |
| CheesyBread | — | — | 未找到任务专属生成入口 |
| LowerHeat | — | — | 未找到任务专属生成入口 |
| PackDessert | — | — | 未找到任务专属生成入口 |

## 未绑定的旧模板与兼容缺口

下列 22 项单列，不能加到当前 65 项形成覆盖率。官方页面视频文件名的 PickPlace→PnP
替换只服务视频链接，不能作为运行时别名证明；本机浅克隆也不足以断言完整重命名历史。

| 模板 | 同名配置 | 同名接口 |
|---|---|---|
| CloseDoubleDoor | KitchenCloseMultipleDoor_Config | 缺少同名接口 |
| CloseSingleDoor | KitchenCloseSingleDoor_Config | MG_CloseSingleDoor |
| OpenDoubleDoor | 缺少注册 | 缺少同名接口 |
| OpenSingleDoor | KitchenOpenSingleDoor_Config | MG_OpenSingleDoor |
| PnPCabinetToCounter | PnPCabinetToCounter_Config | MG_PnPCabinetToCounter |
| PnPCounterToBlender | PnPCounterToBlender_Config | MG_PnPCounterToBlender |
| PnPCounterToCabinet | PnPCounterToCabinet_Config | MG_PnPCounterToCabinet |
| PnPCounterToDrawer | PnPCounterToDrawer_Config | MG_PnPCounterToDrawer |
| PnPCounterToMicrowave | PnPCounterToMicrowave_Config | MG_PnPCounterToMicrowave |
| PnPCounterToOven | PnPCounterToOven_Config | MG_PnPCounterToOven |
| PnPCounterToStandMixer | PnPCounterToStandMixer_Config | MG_PnPCounterToStandMixer |
| PnPCounterToStove | PnPCounterToStove_Config | MG_PnPCounterToStove |
| PnPCounterToToasterOven | PnPCounterToToasterOven_Config | MG_PnPCounterToToasterOven |
| PnPDrawerToCounter | PnPDrawerToCounter_Config | MG_PnPDrawerToCounter |
| PnPFridgeDrawerToShelf | PnPFridgeDrawerToShelf_Config | MG_PnPFridgeDrawerToShelf |
| PnPFridgeShelfToDrawer | PnPFridgeShelfToDrawer_Config | MG_PnPFridgeShelfToDrawer |
| PnPMicrowaveToCounter | PnPMicrowaveToCounter_Config | MG_PnPMicrowaveToCounter |
| PnPOvenToCounter | PnPOvenToCounter_Config | MG_PnPOvenToCounter |
| PnPSinkToCounter | PnPSinkToCounter_Config | MG_PnPSinkToCounter |
| PnPStoveToCounter | PnPStoveToCounter_Config | MG_PnPStoveToCounter |
| PnPToasterOvenToCounter | PnPToasterOvenToCounter_Config | MG_PnPToasterOvenToCounter |
| PnPToasterToCounter | PnPToasterToCounter_Config | MG_PnPToasterToCounter |

当前 17 个 PickPlace 任务虽有 MG 发布，仍须取得明确任务—模板对应证据。不能把 22 个
旧模板与 17 个任务强行一一配对；旧 PnPOvenToCounter 没有同名当前 PickPlaceOvenToCounter。

`OpenDoubleDoor` 缺对应配置注册；两个 DoubleDoor 模板均缺同名接口，不能用 MultipleDoor
猜测替换。`MG_OpenMultipleDoor.skip_stage` 检查二元 tuple 长度，可能使单把手阶段跳过失效，
涉及 OpenCabinet/OpenFridge；这里只记录静态问题，不断言原生必败、不自行改上游算法。

## G2.1 冻结首批：OpenDrawer / CloseDrawer

本节保留 G2.1 原冻结标准和预算；其每项 20 条结果不追溯修改。当前 G2.5 及后续
采用上述至少 10 条新标准，官方源池、阶段参数和其他验收要求保持。

| 任务 | 官方源 ID | 保留示范 / 本批输入 | 输入控制步数 |
|---|---|---:|---:|
| OpenDrawer | `robocasa-open-drawer-pretrain-20250819-registry-v1` | 102 / 前 10 条 | 2005 |
| CloseDrawer | `robocasa-close-drawer-pretrain-20250819-registry-v1` | 110 / 前 10 条 | 1377 |

归档 SHA、索引 SHA、元数据 SHA、每条 episode SHA、实际模板 SHA 和配置阶段已冻结于
机器清单的 `first_batch`。两项用同名官方模板与 `MG_OpenDrawer` / `MG_CloseDrawer`，
至少 5 条官方标注有效输入以满足原模板 `nn_k=5`；不足时明确记录输入池修订，不能隐藏回退。
OpenDrawer 接触信号为 `stage_contact_handle`（偏移 5–10）；CloseDrawer 为
`stage_contact_drawer`（偏移 10–20）。其余官方阶段参数原样保留。

- 每项 prepare 上限 600 秒；原生预检至多 1 候选、300 秒、1 GiB。
- 每项正式目标 20 条新场景成功轨迹；累计最多 200 候选、2400 秒、4 GiB 输出，续跑计入同一预算。
- 两项串行，正式总上限 400 候选 / 4800 秒，目标 40 条；预检另计最多 2 候选。单候选平台上限 1000 步，不修改官方任务终止或成功条件。
- 开始前至少 32 GiB 空闲；监控 worker、publication、最终数据和导出总占用，低于 8 GiB 空闲则停止。正式保留上限 8 GiB，导出/中间副本需另外监控。
- 使用 TRAIN、seed 42、既定相机 `robot0_agentview_left` 与 `robot0_eye_in_hand`、128×128；这些是本批平台采集参数，不扩展官方任务能力。
- 保持 G1 固定 provider/输入身份与已验收数据。共享代码若不可避免改变 G1 准入身份，先明确受影响验证计划，不能沿用旧证据宣称新身份通过。
- 正式验收检查 T+1、源池及划分归属、不同于源的场景/初态、控制/RGB、官方成功、HDF5 与训练读取；20 条才开放。预算耗尽不足 20 条就保持未完成，不无限续跑。

运行前仍须实现受控多任务输入绑定、读取新源、官方 prepare 和独立执行身份；当前 G1 源转换器
与验证入口只接受首项，不能偷换其输入。复用既有 campaign、worker、导出及清理设施。
本规划不打开准入门、不构成原生验收；G2.1 开始后先完成上述前置实现与适用测试。

## 后续批次与停止条件

其余 40 个精确同名任务按官方模板族规划，每批最多 4 项；获取并核对源元数据后再冻结
具体机器人/控制/输入与预算。以下是排队清单，不表示原生运行前置条件已满足。
尚未激活的批次均须按统一政策冻结每项 10 条目标；已有超过 10 条的有效成功数据
全部保留，准入检查覆盖实际数量。数量门槛调整不增加任何时间或磁盘预算。

| 模板族 | 候选批次 |
|---|---|
| kitchen_blender | CloseBlenderLid, OpenBlenderLid, TurnOnBlender |
| kitchen_coffee | CoffeeServeMug, CoffeeSetupMug, StartCoffeeMachine |
| kitchen_doors | CloseCabinet, CloseDishwasher, CloseFridge, CloseMicrowave |
| kitchen_doors | CloseOven, CloseToasterOvenDoor, OpenCabinet, OpenDishwasher |
| kitchen_doors | OpenFridge, OpenMicrowave, OpenOven, OpenToasterOvenDoor |
| kitchen_drawer | CloseFridgeDrawer, OpenFridgeDrawer, SlideDishwasherRack |
| kitchen_electric_kettle | CloseElectricKettleLid, OpenElectricKettleLid, TurnOnElectricKettle |
| kitchen_microwave | TurnOffMicrowave, TurnOnMicrowave |
| kitchen_oven | PreheatOven, SlideOvenRack |
| kitchen_sink | AdjustWaterTemperature, TurnOffSinkFaucet, TurnOnSinkFaucet, TurnSinkSpout |
| kitchen_stand_mixer | CloseStandMixerHead, OpenStandMixerHead |
| kitchen_stove | TurnOffStove, TurnOnStove |
| kitchen_toaster | TurnOnToaster |
| kitchen_toaster_oven | AdjustToasterOvenTemperature, SlideToasterOvenRack, TurnOnToasterOven |

17 项名称映射待证任务独立保留为官方依据待办；5 项缺任务专属入口（NavigateKitchen、
MakeIcedCoffee、CheesyBread、LowerHeat、PackDessert）暂不接入。不要通过自造专家或
模板别名关闭缺口。RoboCasa 所有应交付项的结果与未解决问题必须明确结算，再进入 RoboTwin，
之后核对并接入 ManiSkill。

本阶段只保留后续需要的小型审计 JSON；无新仿真数组可清理。原始官方归档、安装缓存、
资产、G1 有效输入及 20 条 READY / HDF5 均保留。旧 G1 中间数组已按其验收记录清理，
仅剩元数据的历史不能声称仍可完整读回。


## G2.22 官方 toaster oven 控制支持边界

按 G2.0 原队列 `later_batches[13]` 的顺序接入 `AdjustToasterOvenTemperature`、
`TurnOnToasterOven`；中间的 `SlideToasterOvenRack` 已有独立接入，保持原绑定。
本节只说明官方契约；实际源、prepare、原生结果和准入状态见
[本批计划](../validation/robocasa-mimicgen-g2-toaster-oven-controls-plan.json)及
[本批进度](../validation/validation-robocasa-mimicgen-g2-toaster-oven-controls.json)，不由静态支持推定验收通过。

两项均有冻结版本中的同名模板、配置、接口、环境和 `20250820` human 数据发布路径。
配置继承 `ManipulateKnob_Config`：两阶段均引用 `knob`，首段结束信号为
`stage_contact_knob`，原偏移 `[10,20]`；末段原值 `None`，有效偏移 `[0,0]`。
保留 `select_src_per_subtask=false`、两阶段同一源示范、noise 0、插值 5 步及 NN 5。
历史模板的 2024 HDF5 路径、`100_demos` mask 和 3010 trials 只作官方证据，
不能覆盖实际 20250820 human 源身份或当前每任务预算。

| 任务 | 官方姿态 / 接触对象 | 官方成功条件 |
|---|---|---|
| AdjustToasterOvenTemperature | `knob_temp_main` geom / `knob_temp` body 下全部 geom | `initial_temp < 0.5` 时缓存温度相对初值增加至少 0.15；否则降低至少 0.15 |
| TurnOnToasterOven | `knob_time_main` geom / `knob_time` body 下全部 geom | 缓存 `time >= 0.1` |

保留原始 `initial_temp` 的存在性和值、原场景设置及归一化关节语义，不重分配温度方向。
定时器沿用官方 `update_state` 的循环顺序、`_last_time_update` 更新和 setter 前缓存值；
保留任务中 `get_state(self)` 的原调用及 rack/tray 回退，不修补上游行为或追加 updater、
setter、reset、forward、随机数调用。实际机器人、控制器、夹爪、fixture refs 和资源必须
由各自源归档与正式 prepare/reset 观测确认，不借用其他任务的值或扩大引擎支持。
