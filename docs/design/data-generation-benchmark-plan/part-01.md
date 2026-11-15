# data-generation-benchmark-plan · 阶段记录 1

[返回章节索引](../data-generation-benchmark-plan.md)

## 2026-10-29 最新用户政策修订

当前 G2.6 及以后各 benchmark 的正式目标仍为每项10条，候选、时间、磁盘与步数
预算不变；不转入旧的追加200候选提案。至少1条真实成功完成全部适用验收后，允许
独立执行身份前端准入；0条阻止准入。数量不足使用 `generation-positive-success.v1`
的 `accepted_partial` 准入记录，显示实际／目标数量与真实停止原因，原正式失败、
`partial` 作业、`PARTIAL` 数据状态保持；不能把部分准入写成正式目标达成。
本段替代本文及旧计划中“至少10条才准入”的门槛，其余官方与完整性边界不变。
已冻结计划只追加政策修订记录，不更改原目标10、预算或执行事实。详见
[当前验收政策](../../guides/data-generation-acceptance-policy.md)。

G2.6 的 OpenDishwasher 为200候选／6成功／原目标10，已补齐独立离线全数据审计；
CloseDishwasher 为35候选／10成功，已复用完整正式验收并核验保留文件摘要。
原报告不改写；准入、部署、页面复核和清理已完成，阶段按新政策收尾。
G2.7至G2.18已完成批次见下方队列；G2.18 OpenCabinet 2/10、OpenFridge 6/10 均已按部分成功规则准入，部署、页面与清理复核完成。 G2.22已完成。G2.23已收口本冻结版43项明确支持范围，22项官方依据待明确的任务保留边界；G3.0已完成RoboTwin证据与政策衔接审核；G3.1已激活，复用10个小批数据。

## 2026-10-30 阶段推进优先级修订

用户要求持续运行goal、尽快收尾RoboTwin并进入下一阶段。RoboTwin以
`CLOSED_WITH_DEFERRED`交接：固定100组合中98项准入、2项延期停用，408条准入成功
和2条暂缓成功证据保留。此状态只表示本轮阶段工作收尾，不表示100/100通过。
两项修复转入[明确的延期清单](../../validation/validation-robotwin-g3-stage-handoff.json)，
无已确认可直接采用的官方修复时，不再以重复诊断或推测性环境改版阻塞ManiSkill。
这条最新用户优先级覆盖下方历史记录中的“暂缓项解决前不得进入ManiSkill”；
历史失败、冻结计划和准入条件不改写。原G3.18提出的官方依赖基线比较作为延期修复选项保留。

## 官方支持边界

1. 接入必须有固定官方版本的明确依据：官方文档、生成脚本/注册表、任务配置或
   官方模型发布说明。记录仓库、commit/tag、任务、机器人、控制模式、生成方法及
   官方支持的运行后端。环境可运行、有奖励函数或有示范，均不能推断自动生成可用。
2. 本阶段只做必要的平台调用、调度、记录、格式转换和接口兼容适配。保持官方
   专家/策略、控制语义、随机化范围和成功判据；不自行创造专家、扩大扰动、迁移
   到未经官方明确支持的机器人/任务/引擎。发现上游缺陷先定位和记录，不悄悄替换算法。
3. 官方未明确支持的组合不接入；官方明确支持但本机失败的组合记录“待修复/依赖
   阻塞”。两者分开，未运行或未通过不得开放。当前及后续每项目标10条；至少1条真实成功完成
   全部适用验收后可准入，不足10条必须显示实际/目标和原因，0条不准入。数量不替代官方成功定义，已有更多成功数据全部保留。
   重放、专家生成、策略生成和示范合成分开计数。
4. LIBERO来源扩验、Simpler自研、通用扩增、跨引擎移植、新外设、多GPU/多节点
   本阶段暂缓。已有实现、用户数据和必要证据保持，不能借机删除或撤销现有能力。
5. 官方已有示范可作官方合成器输入；优先复用本机有效数据。已安装wheel未携带
   某脚本不等于官方不支持，须回到固定官方源码核对。

## Goal 队列

下表是本项目可接续的阶段账本。`.n` 表示实施前固定任务清单和预算的独立批次；
父阶段的全部受支持项尚未通过时，不把一次小批完成称为整个benchmark完成。

| ID | 状态 | 目标与完成标准 | 后续 |
|---|---|---|---|
| G0 | DONE | 解释/修复页面合后测试超时；通过适用复核后部署；测量完整后台扫描期间HTTP与页面行为，确认缓存和用户数据保持；清理无用测试产物、完成工作树归档 | G1 |
| G1 | DONE | RoboCasa官方MimicGen首项接入：固定fork及依赖，核对官方源格式；按官方模板准备源、生成、提取图像、平台发布。首项候选PickPlaceCounterToSink，20条新场景成功轨迹及导出/读取验收 | G2.0 |
| G2.0 | DONE | RoboCasa官方模板支持矩阵：沿用G1固定官方版本，逐项核对模板、接口、任务名、机器人、后端、源数据和兼容缺口；冻结首批共享实现及预算。不凭名称猜映射，不启动无源或无明确官方依据的组合 | G2.1 |
| G2.1 | DONE | OpenDrawer/CloseDrawer官方MimicGen共享接入；使用冻结前10源，各20成功，按每项200候选/2400秒/4GiB累计上限验收；保留G1有效身份与证据 | G2.2 |
| G2.2 | DONE | CloseFridgeDrawer/OpenFridgeDrawer/SlideDishwasherRack官方MimicGen接入；固定官方归档及前10源选择，各20成功，主线/页面/清理收尾完成 | G2.3 |
| G2.3 | DONE | SlideOvenRack/SlideToasterOvenRack官方MimicGen接入；保留逐阶段选源/跨阶段同源的官方差别，各20成功及主线/页面/清理收尾 | G2.4 |
| G2.4 | DONE | OpenOven/CloseOven官方MimicGen接入；各20条官方any-step成功，分别报告终态20/18；主线、部署、页面及清理完成 | G2.5 |
| G2.5 | DONE | 按至少10条政策完成Open20/Close11全部实际成功数据验收及主线、页面、清理；原20目标记录保持，追加候选未使用 | G2.6 |
| G2.6 | DONE | OpenDishwasher 6/10部分准入、CloseDishwasher 10/10达标；审计、回归、主线、部署、页面和清理完成，原失败/PARTIAL保持 | G2.7 |
| G2.7 | DONE | OpenMicrowave/CloseMicrowave各10/10，验收、主线部署、页面及清理完成 | G2.8 |
| G2.8 | DONE | OpenStandMixerHead/CloseStandMixerHead各10/10，完整收尾完成 | G2.9 |
| G2.9 | DONE | OpenElectricKettleLid/CloseElectricKettleLid各10/10，完整收尾及共享资产扫描修复完成 | G2.10 |
| G2.10 | DONE | TurnOnElectricKettle 10/10，完整收尾完成 | G2.11 |
| G2.11 | DONE | TurnOnSinkFaucet/TurnOffSinkFaucet各10/10，完整收尾完成 | G2.12 |
| G2.12 | DONE | TurnOnMicrowave/TurnOffMicrowave各10/10，完整收尾完成 | G2.13 |
| G2.13 | DONE | TurnOnStove/TurnOffStove各10/10，完整收尾完成 | G2.14 |
| G2.14 | DONE | OpenBlenderLid 10/10、CloseBlenderLid 1/10部分准入；主线、页面和清理完成 | G2.15 |
| G2.15 | DONE | TurnOnBlender 10/10，完整验收、主线、部署、页面和清理完成 | G2.16 |
| G2.16 | DONE | CoffeeServeMug/CoffeeSetupMug/StartCoffeeMachine均10/10；主线、部署、页面和清理完成 | G2.17 |
| G2.17 | DONE | CloseCabinet 5/10部分准入、CloseFridge 10/10；正式审计、主线、部署、页面与清理完成 | G2.18 |
| G2.18 | DONE | OpenCabinet 2/10、OpenFridge 6/10 部分准入；3639后端/92前端及构建通过，主线、部署、页面与清理完成 | G2.19 |
| G2.19 | DONE | PreheatOven 10/10（passed）；部署、页面、清理及既有分支收口已核实 | G2.20 |
| G2.20 | DONE | AdjustWaterTemperature 10/10（passed）；TurnSinkSpout 10/10（passed）；部署、页面、清理及既有分支收口已核实 | G2.21 |
| G2.21 | DONE | TurnOnToaster 10/10（passed）；部署、页面、清理及既有分支收口已核实 | G2.22 |
| G2.22 | DONE | AdjustToasterOvenTemperature 10/10（passed）；TurnOnToasterOven 10/10（passed）；部署、页面、清理及既有分支收口已核实 | 下一独立审核批次 |
| G2.23 | DONE | 65项静态核对完成：43项已准入，17项映射待证、5项入口未明确；已合入并清理完成分支 | G3.0 |
| G2.n | PROVEN_SCOPE_COVERED | 固定版本42同名+1教程映射共43项均准入；22项缺少明确官方依据，保留重开条件；不宣称所有RoboCasa环境完成 | G3.0；官方新证据出现时另开RoboCasa批次 |
| G3.0 | DONE | 100组合库存及官方/数据契约已核对，410条保留；4部分均有历史读回，真实缺口分类；无原生/数组读取/gate修改 | G3.1离线10组合 |
| G3.1 | DONE | stack_blocks_two、beat_block_hammer、blocks_ranking_rgb、blocks_ranking_size、click_alarmclock各clean/randomized；20条现有数据独立离线准入，原生预算0 | G3.2 |
| G3.n | CLOSED_WITH_DEFERRED | 固定100组合已对账；98项准入、2项延期停用，408条准入成功；失败及重开条件保留，不宣称全部通过 | G4，按2026-10-30用户优先级交接 |
| G3.19 | CLOSED_WITH_DEFERRED | 复用有效证据完成RoboTwin阶段交接；两项未解决故障保持停用，不追加重复候选 | G4 |
| G4 | DONE | ManiSkill完整核对：选定并冻结官方版本，交叉核对任务卡、注册项、机器人变体、规划/策略/重放入口、官方权重和数据，形成有来源的支持矩阵与本地缺口 | G5.n |
| G5.n | CLOSED_WITH_DEFERRED | ManiSkill官方规划生成按任务—机器人—控制组合接入；复用已验证Panda/SO100，补全明确支持的遗漏入口，包括待验收xArm6组合 | G6.n |
| G6.n | IN_PROGRESS | ManiSkill官方策略生成和官方示范处理：有官方权重先复用；只有明确训练配方的单列有预算复现批次；示范重放独立统计。冻结支持清单全部接通、验证与平台发布后收尾 | 本期官方接入总结 |

状态含 QUEUED、IN_PROGRESS、VERIFIED、DONE、NEEDS_ATTENTION、CLOSED_WITH_DEFERRED；只有完成本阶段
适用验收、本地提交、主线集成、合后复核和清理后才可标DONE。某批次执行结束但
含失败项只表示执行结束，不表示该批次全部验收成功；失败项保留待办，不自动换简单任务凑数。

工具层一次只激活一个goal。2026-10-28首次创建G0时被未完成旧goal占用阻止；
随后用户删除旧goal，已确认槽位为空并正式创建G0。旧目标未被伪标complete。
后续按本账本顺序，在当前goal实际完成后创建下一goal，不并行激活全部阶段。

## 各基准依据与实现顺序

### RoboCasa

官方[MimicGen教程](https://robocasa.ai/docs/build/html/use_cases/mimicgen.html)给出
`robocasa-benchmark/mimicgen` fork及`ARISE-Initiative/robomimic`的`robocasa`分支，
流程为源HDF5 → 子任务元数据 → `generate_dataset_multicore.py` → 图像提取。
本机固定RoboCasa源码`2ce1aecdd76e29b52d32fdb160436c5a3e230b07`带相同教程；
既有12/365是官方源重放验收。G1至G2.5合计已验收12项MimicGen组合，不能将二者相加为合成覆盖率；
其余任务与依赖支持情况按G2冻结矩阵逐项核对。

教程的64/65原子任务与官方数据集的60项合成数据口径不同，均不能外推365任务。
G1先核实固定fork中的实际模板、源数据/控制器与环境兼容性，采用官方示例及其
明确支持的配置；不自创厨房变化或新的子任务分段。G2按实际支持矩阵排批。
不兼容时列出具体差异、官方依据和修复成本，不自动改为自研合成器。

### RoboTwin

官方[自动采集说明](https://robotwin-platform.github.io/doc/usage/collect-data.html)
明确任务脚本与规划器的生成流程及clean/randomized配置。当前固定源码为
`ea8b21121ebb3cd201ff5b3fe361944ac94eda3f`，后续文档/格式变化不能直接套用。
已有50任务×2配置小批扫描95通过、5未达标，正式12/100。G3每批建议10个组合，
资源实测允许时再扩大；不为每两项重新制作一套监督与审计脚本。任务及配置范围
以官方冻结版本为准，不能把机器人可替换推断为所有机器人均能完成全部任务。

### ManiSkill

G4固定官方v3.0.1，338个本地Python源码逐一匹配该tag的官方Git blob。
完整包有79条环境注册声明、78个不同ID；默认导入74个，平台评测目录筛选为53个。
额外声明包括模板与性能测试，不能直接算成合成任务；机器人变体也不能从环境可运行推断生成支持。

[完整支持矩阵](../../validation/maniskill-official-generation-support.json)分别列出：
官方运动规划17个任务—机器人组合（Panda12、SO1001、xArm6 4）；官方RL训练15任务/30控制组合；
固定官方HF版本发布11任务/26份PPO权重；16个官方示范任务目录。
以上是有官方依据的入口与待验收范围，不是全部已经准入。平台已有13个规划gate记录，
其中12个为历史2条小批、SO100为20条；复用已有证据，按现行10条比较目标补齐真实缺项。

下一步按[实施批次](../../validation/maniskill-official-generation-batches.json)优先补4个xArm6官方求解器，
再核对既有Panda/SO100证据和接入已发布PPO策略；无权重的训练配方单列预算，不自动训练。
重放与新生成独立计数。ManiSkill2软体、外部IsaacLab测试和已有本地自研扩增/跨引擎能力
均不计入本轮ManiSkill3官方生成范围；已有产品能力保留。

## 降低重复工作与额度消耗

- 每个goal先冻结交付物、任务列表、代码/依赖身份、候选/时间/容量预算；复用现有
  campaign、worker、数据导出和精确清理工具，不再按批次重造通用设施。
- 相同已验证代码、环境、源数据和协议的有效证据复用；变化只重验受影响项。
  功能开发运行相关测试，跨模块/主线集成按仓库规则完整回归；通过后没有新变更、
  失败或未解决疑点不重复全回归。纯文档不跑仿真或构建。合后代码树相同只做适用冒烟。
- 原生验收逐项记录真实成功及T/T+1、控制/观察、源家族/划分、导出读取等必要证据。
  固定官方成功条件，避免新增与交付无关的物理/几何研究。审核脚本和证据可复用，
  不以重复人工重算代替标准工具。旧失败保持，不覆盖或事后改写。
- 当前及后续成功数量按统一政策至少10条；已取得更多时保留全部实际结果。
  数量调整不重置候选/时间/磁盘预算，未激活计划在激活前显式对齐新政策。
- CPU开发与只读检查可并行；同一GPU资源按现有锁串行。批处理由有界脚本监督，
  模型处理实现和新失败，避免频繁轮询及长日志重复进入上下文。
- 研究连续两轮没有新证据进展时，记录未解决问题及路线选择；不重复相同尝试，
  不为满足统计而放宽条件。实际阻塞需明确报告，不将未完成阶段标DONE。
- 每轮验证后先保存精简结果/清单，再清理无用途临时数据；保留官方源、安装包、
  可复用下载缓存、有效正式数据和必要复现。所有清理按project-layout.md执行。
