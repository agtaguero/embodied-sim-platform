# 官方数据生成接入计划与阶段 goal

2026-10-28（Asia/Shanghai）用户批准本计划。它替代此前全覆盖、自研扩增、多引擎、
外设及多节点并行推进的近期安排。历史成果和证据保留；历史文档中的更大范围不是
本阶段待办。当前只激活一个阶段，顺序为 **页面收尾 → RoboCasa → RoboTwin → ManiSkill**。

2026-10-29 用户将当前 G2.5 及后续每项生成验收的成功数量门槛改为至少 10 条，
其余官方定义和完整性验收保持，详见[数据生成验收政策](data-generation-acceptance-policy.md)。
历史 20 条结果按实际数量保留；下方历史记录不追溯改写。

## 2026-10-29 最新用户政策修订

当前 G2.6 及以后各 benchmark 的正式目标仍为每项10条，候选、时间、磁盘与步数
预算不变；不转入旧的追加200候选提案。至少1条真实成功完成全部适用验收后，允许
独立执行身份前端准入；0条阻止准入。数量不足使用 `generation-positive-success.v1`
的 `accepted_partial` 准入记录，显示实际／目标数量与真实停止原因，原正式失败、
`partial` 作业、`PARTIAL` 数据状态保持；不能把部分准入写成正式目标达成。
本段替代本文及旧计划中“至少10条才准入”的门槛，其余官方与完整性边界不变。
已冻结计划只追加政策修订记录，不更改原目标10、预算或执行事实。详见
[当前验收政策](data-generation-acceptance-policy.md)。

G2.6 的 OpenDishwasher 为200候选／6成功／原目标10，已补齐独立离线全数据审计；
CloseDishwasher 为35候选／10成功，已复用完整正式验收并核验保留文件摘要。
原报告不改写；准入、部署、页面复核和清理已完成，阶段按新政策收尾。
G2.7至G2.18已完成批次见下方队列；G2.18 OpenCabinet 2/10、OpenFridge 6/10 均已按部分成功规则准入，部署、页面与清理复核完成。 G2.22已完成。G2.23已收口本冻结版43项明确支持范围，22项官方依据待明确的任务保留边界；G3.0已完成RoboTwin证据与政策衔接审核；G3.1已激活，复用10个小批数据。

## 2026-10-30 阶段推进优先级修订

用户要求持续运行goal、尽快收尾RoboTwin并进入下一阶段。RoboTwin以
`CLOSED_WITH_DEFERRED`交接：固定100组合中98项准入、2项延期停用，408条准入成功
和2条暂缓成功证据保留。此状态只表示本轮阶段工作收尾，不表示100/100通过。
两项修复转入[明确的延期清单](validation/validation-robotwin-g3-stage-handoff.json)，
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

[完整支持矩阵](validation/maniskill-official-generation-support.json)分别列出：
官方运动规划17个任务—机器人组合（Panda12、SO1001、xArm6 4）；官方RL训练15任务/30控制组合；
固定官方HF版本发布11任务/26份PPO权重；16个官方示范任务目录。
以上是有官方依据的入口与待验收范围，不是全部已经准入。平台已有13个规划gate记录，
其中12个为历史2条小批、SO100为20条；复用已有证据，按现行10条比较目标补齐真实缺项。

下一步按[实施批次](validation/maniskill-official-generation-batches.json)优先补4个xArm6官方求解器，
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

## 每阶段完成记录

每次更新本节：实际范围/产物、官方依据、验证与限制、commit/main/部署状态、清理
与保留项、下一goal及阻塞。精简机器证据放docs/validation，本机大证据保留在忽略目录。

- 2026-10-28：用户批准新顺序和官方边界，开始G0。基点`c7efb23`干净；页面进程
  隔离修复`887f568`已有1705项完整回归和构建通过；追加主线检查180秒超时尚未解释。
  未部署新版、未启动RoboCasa/RoboTwin/ManiSkill批次。旧LIBERO及Simpler在途数据保留。
- 同日G0中间检查：69项相关检查在宿主环境通过；最小FastAPI TestClient在受限
  环境阻塞、在宿主通过，原超时不再作为产品代码失败。已部署`f081ecf`代码，
  8生成任务、8数据集、56运行和2训练记录保持，目录273项/129可用；但36次请求中
  仍有3次约6–7.5秒延迟，性能未验收。同步全目录接口仍在API进程内扫描，正在
  `codex/generation-strict-scan`隔离修复；缺少原请求起始时刻，不能把同期严格请求
  直接认定为三次延迟的唯一原因。原报告的`passed`仅覆盖功能与数据保持。
  已清理约84.88MiB无用临时测试普通文件，保留18份证据与fixture；此前页面进程
  修复及RoboTwin正式第六批工作树已归档、已合入本地分支已删除。G0继续执行，
  其余benchmark尚未启动。
- G0同步扫描追加修复已通过68项专项及1722项完整平台回归（2项warning、0skip）；
  保留完整同步响应，展示和同步各至多一个扫描子进程，未修改原生执行或准入身份。
  相关记录见[同步目录验证](validation/validation-generation-strict-scan-20261028.json)，
  尚待本次修复主线集成与真实并发加载验收，不提前标DONE。
- G0最终代码复核补齐返回阶段的close/invalidate竞态及2项回归；追加完整回归
  1724项通过，实际退出0、源文件摘要前后一致，独立复核通过。此次重跑由实际
  代码修复触发，旧1722项结果只保留为前一版本证据。下一步合入并测量线上并发。
- **G0 DONE（2026-10-28）**：修复`ec3fad2`已ff-only合入main并上线，最终1724项回归通过。
  一次严格目录检查与后台读取重叠期间42个响应全部低于1秒（中位34ms、最长94ms）；
  完整冷检查仍约126秒，后台进行，不将HTTP响应时间说成全部扫描或浏览器渲染时间。
  273项身份/可用性与原版一致，129可用，8作业/8数据集/56运行/2训练记录保持。
  浏览器加载、切换、最新配方与可用计划检查入口已核对；正常TTL更新继续使用有效快照。
  两次部署验证脚本中断及只读恢复验收均保留真实记录，详见验证报告。
  无用测试临时数据已清理，官方数据/资产/安装缓存保留；三个完成工作树及本地分支
  已归档/删除，未推送。下一阶段G1：RoboCasa官方MimicGen首项接入。
- **G1已启动（2026-10-28）**：G0完成记录`72d34e8`提交后，工具goal已依次完成G0并创建G1。
  当前开始官方fork/依赖兼容与本机原始HDF5源示范审计；尚未运行MimicGen或新增正式数据。
  后续仍按RoboCasa模板扩展、RoboTwin、ManiSkill顺序推进，不混入历史自研扩增目标。

- **G1原生验收完成，待主线收尾（2026-10-28）**：固定官方四仓版本，开放候选仅
  `PickPlaceCounterToSink / PandaOmron / HYBRID_MOBILE_BASE_OSC_POSE / MuJoCo`，
  使用官方`PnPCounterToSink.json`和`MG_PnPCounterToSink`，不新增任务别名或专家。
  官方已有LeRobot归档的前10条示范，经可逆动作顺序/状态格式转换进入官方prepare，
  10/10标注成功；这是平台适配的官方输入，不是原版发布HDF5，未重建100_demos掩码。
  官方fork的`train`参数在当前官方环境无效，依固定官方env_utils使用`pretrain`，
  layout/style仍为-2。官方NumPy/Torch等依赖pin冲突使用隔离兼容环境验收，
  不宣称完全满足上游全部依赖版本；官方代码、控制、随机化及成功OR语义未改动。
  首批80候选14成功，使用现有retry续跑索引80–131，仅新增52候选获6成功；累计
  132候选20成功、112正常任务失败、0执行错误。20条场景/初态唯一，均不同于10源，
  全部官方成功且最终成功。T+1、3878控制、7796 RGB观察及520数组HDF5字节读回通过。
  全回归1793通过/1可选fixture跳过，补齐fixture后该1项单独通过；前端构建通过。
  详见[G1验收](validation/validation-robocasa-mimicgen-g1.json)。下一步只做
  gate/main/部署冒烟与重复产物清理，不重复原生或全回归。

### G1部署与接续边界

运行绑定保存在`config/generation/robocasa-mimicgen.json`；四仓commit、输入/标注文件、
官方模板与环境兼容参数、全资产摘要均纳入执行身份。运行环境为
`.runtimes/generation-robocasa-mimicgen`，复用官方RoboCasa数值栈并隔离补充MimicGen/
robomimic依赖；版本和差异见G1验收报告。本机冻结清单与安装日志留在该报告的
`evidence_directory`，环境与安装缓存保留，制作镜像时不得只复制源码或省略依赖数据。

当前准入依赖`.local-data/validation/robocasa-mimicgen-g1-20261028`内`input/`、
`prepared.hdf5`及原始官方归档，并依赖
`.local-data/generation-inputs/robocasa-mimicgen/assets-manifest.json`和完整官方资产树。
这些是有效运行输入，不是可删除的临时测试数据。变动任一冻结身份须重新验证受影响项；
严格准入及worker启动读取当前资产，候选间复用一次验证结果。页面沿用G0后台缓存。

最终20条READY数据及native HDF5导出保留于隔离验收目录，用于后续读取/训练检查，
不自动导入常驻用户数据库。单任务准入不意味着所有RoboCasa模板、机器人或引擎支持；
G2先核对固定官方模板、任务名称映射和源可用性，冻结首批名单与预算再运行。

- **G1 DONE（2026-10-28）**：实现`1199614`、公开目录前端修复`aecf4ce`均已
  ff-only合入main并部署。公开目录不携带内部provider字段，页面改用已公开的精确
  recipe ID/method/source_kind识别该固定官方源池；新增与既有前端回归35项通过，
  最终构建通过。后端与provider/worker身份未变，复用本轮原生及完整平台回归，
  未因前端修复重复仿真或后端全回归。浏览器已确认10源提示、无须选择源dataset、
  冻结计划按钮可用；未创建额外用户作业。后台目录274项/130可用，原有配方身份
  与可用性不变；55次响应33–54ms，完整后台核对164秒，不等同浏览器渲染时间。
  8作业/8数据集/56运行/2训练记录保持。
  正式阶段删除82份中间数组（658,703,616内容字节）：48份文件字节相同，34份
  容器字节不同但全部数组key/dtype/shape/bytes及来源等价；保留20条READY及HDF5。
  旧worker/publication/PARTIAL仅剩元数据，不能再完整遍历或原样retry。另清理
  测试临时文件及工作树输出；官方输入、资产、运行环境、安装缓存和必要失败复现保留。
  G1本地分支已删除，未推送；应用禁止归档当前主checkout，因此保留干净目录供G2
  复用，已移除4个验证软链接，不删除其目标。验收和逐文件清单见G1报告。
  下一goal为**G2.0：官方模板支持矩阵与首批边界冻结**，随后G2.1按冻结清单执行，
  RoboTwin与ManiSkill仍按既定顺序排队。

- **G2.0已启动（2026-10-28）**：G1收尾记录`4209bae`已进入main，工具goal已完成
  G1并创建G2.0。独立分支`codex/robocasa-mimicgen-g2-scope`从该提交派生，
  复用路径名仍为`robocasa-mimicgen-g1/sim-platform`的主checkout；路径名不代表
  仍在执行G1。当前仅启动官方模板/任务/接口/源数据支持矩阵与预算冻结，未启动
  G2原生批次；不重复G1正式生成或完整回归。完成矩阵审核后进入G2.1。

- **G2.0 静态审核完成，待主线收尾（2026-10-28）**：固定四仓版本，核对65个当前原子
  任务与65个唯一模板：42项精确同名、1项教程明确映射、22个旧模板未绑定。60项
  有MG发布路径；其余5项未找到任务专属生成入口，暂不接入，不能称官方永久不支持。
  当前分类为G1已验收1项、首批输入就绪2项、同名但缺本机源40项、映射待证17项、
  入口未明确5项。首批冻结OpenDrawer/CloseDrawer，各复用官方前10条示范，保持
  PandaOmron/官方控制/robosuite-MuJoCo。每项正式20成功、累计200候选/2400秒/4GiB，
  预检与容量边界另列；不凭前缀猜别名，不改官方成功定义，不因本矩阵开放配方。
  详见[支持矩阵](robocasa-mimicgen-support-matrix.md)和
  [机器审核记录](validation/validation-robocasa-mimicgen-g2-scope.json)。
  本轮无新仿真、全回归、下载或大数组；G1有效输入/20条数据、官方归档/资产/缓存保持。
  下一步G2.1实现受控双任务共享入口，正式运行前完成输入准备和执行身份核对。

- **G2.0 DONE（2026-10-28）**：矩阵与冻结预算提交`58388fa`已ff-only合入main，
  独立只读审核无实质问题，147项源码摘要/矩阵/来源/预算/保留边界/链接检查及合后
  复核通过。没有新原生仿真、全回归或构建；静态审核不表示新增原生准入。
  G2.0分支已删除；主checkout依应用限制保留复用，无新增大数组，清理两份本轮
  临时脚本，保留后续需要的小型审计数据及校验器。G1正式数据/输入、官方资产、
  归档与安装缓存未改动。未推送。下一goal为G2.1：OpenDrawer/CloseDrawer受控
  双任务接入，按矩阵冻结源、身份及预算执行。

- **G2.1已启动（2026-10-28）**：G2.0工具goal已complete，接续goal已创建。
  分支`codex/robocasa-mimicgen-g2-drawers`从收尾提交`165c6c0`派生，复用干净主
  checkout。当前仅开始双任务实现，尚无新原生结果。优先新增独立drawer provider、
  runtime/source/lineage及绑定配置，保持G1 registration和其哈希闭包字节不变；
  复用现有官方recorder、配置/数组转换和generation loop，避免临时替换G1全局变量。
  catalog/service/页面扩展使用精确任务路由，每项独立20条准入；新增generation
  模块会改变worker身份，必须创建新计划，不能复用旧计划。G1能力身份保持须由
  合同测试确认，不能仅凭架构推断。后续40同名候选和17映射待证项仍排队。

- **G2.1实现及预检完成，正式验收待运行（2026-10-28）**：双任务独立provider/输入/
  runtime/lineage和目录、调度、页面入口已实现；G1代码摘要保持。各10条官方源的
  可逆转换及官方prepare均通过，OpenDrawer/CloseDrawer prepare分别约93/92秒。
  每项1候选预检均完整执行：OpenDrawer成功，CloseDrawer为正常任务失败，未发生
  执行错误；这不是20条正式准入。全平台1945通过/0跳过，前端37项及构建通过。
  原生正式预算由campaign累计计时，不能依赖普通retry重新给足时间。无用CPU测试
  文件已逐项记录清理；正式源、官方标注与安装缓存保留。详见
  [G2.1验收记录](validation/validation-robocasa-mimicgen-g2-drawers.json)。

- **G2.1正式验收完成，待主线收尾（2026-10-28）**：实现`0e3fb45`保持G1摘要。
  OpenDrawer累计82候选获20成功，约932秒；CloseDrawer累计46候选获20成功，约458秒。
  合计88个正常任务失败、0执行错误，均未触及200候选/2400秒上限。成功严格沿用
  官方any-step OR；两项各有1条最终状态未保持成功，终态各19/20，未将其改称全终态成功。
  每项20个场景/初态与源不同，7056控制、14192RGB观察、1040数组HDF5字节读回及
  训练读取通过；两项独立20条身份准入已写入gate，原有gate条目保持。
  删除83份原生中间数组（592544599内容字节），保留两套READY20/HDF5和全部官方
  输入；旧预检及worker/publication仅剩元数据，不再完整读回或原样续跑。
  下一批冻结CloseFridgeDrawer/OpenFridgeDrawer/SlideDishwasherRack的官方归档、
  前10条选择及累计预算，详见[G2.2冻结计划](validation/robocasa-mimicgen-g2-fridge-rack-plan.json)。
  原始归档已缓存，payload/索引/官方prepare仍须在下一goal验证；没有启动下一批仿真。

- **G2.1 DONE（2026-10-28）**：实现与准入提交`0e3fb45`、`89fd0ce`已ff-only合入
  main并部署。页面两项官方配方可用，固定10源提示和计划按钮已核对，未提交用户作业。
  目录276项/132可用，原有配方身份与可用性及8个生成/8个数据集/56个运行/2个训练
  记录保持；一次部署后台核验237.44秒，79次目录HTTP为34.31–80.53ms，这不是页面
  渲染耗时。正式成功保持官方any-step OR各20/20，终态各19/20。
  已清理4个临时链接与4份构建副本（449970内容字节），保留主线部署副本、环境、
  官方源/资产/归档/安装缓存和两套有效20条数据及HDF5；逐文件清单写入验收目录。
  G2.1分支已删除，主checkout受应用限制保留干净目录复用；未推送。收尾仅为无交叉
  小型文档更新，按共享目录文档例外在main按明确文件提交，不重复原生或全回归。
  下一goal G2.2的三个任务已冻结，payload/索引/默认夹爪解析/官方prepare仍待完成；
  RoboCasa整个阶段尚未交付，RoboTwin与ManiSkill继续按顺序排队。

- **G2.2已启动（2026-10-28）**：G2.1工具goal已complete（累计约71分钟），以收尾
  主线`76d5cf1`为基点创建`codex/robocasa-mimicgen-g2-fridge-rack`，下一goal已激活。
  三项官方归档和前10条选择已冻结；下一步验证payload、建立独立源索引、解析官方
  默认夹爪和prepare。保持G1/G2.1 provider/config/source索引哈希闭包，创建新的worker
  身份和计划，不能追加旧冻结registry导致既有证据失效。源准备和原生任务串行，
  按冻结累计预算执行；本次启动记录未运行下一批仿真，也不重复已通过的全回归。

- **G2.2输入与实现完成，正式验收待运行（2026-10-28）**：三个任务使用独立配置和
  registration，共用provider/runtime/source/lineage；旧G1/G2.1身份闭包逐字节保持。
  官方318条源的完整安装payload索引已核对，视频未安装且不声称可读；前10条各自
  完成可逆转换、官方prepare和原数组读回。源缺省夹爪保持省略，实际官方默认解析为
  PandaGripper。原生初始化发现robots会延迟到reset才创建，已将运行核对放到官方
  原有reset之后，不增加正式reset/step/RNG调用；第一项成功prepare未重复执行。
  源73项、provider等首轮112项、修复相关82项、服务31项通过（计数有重叠），前端
  40项和构建通过；完整回归运行中，尚未新增候选或准入。正式监督复用既有服务与
  审计，并增加中间/最终/导出目录的总容量检查；详见
  [G2.2验收记录](validation/validation-robocasa-mimicgen-g2-fridge-rack.json)。

- G2.2完整回归首次误在受限环境启动，重现G0已记录的首项FastAPI TestClient等待，
  未产生测试结果；已按PID身份终止并保留等待证据，改在宿主执行。后续包含TestClient
  的平台全回归直接在宿主运行，不再重复这一环境对照，也不为此修改产品行为。

- **G2.2实现/准备/预检通过（2026-10-28）**：宿主完整回归2150通过/0跳过/2warning，
  102.35秒；三项各1原生候选完整执行，均正常任务失败、0执行错误，尚非20条准入。
  CloseFridgeDrawer按官方分段排除demo_4（剩9有效源），另外两项10源全有效；未改
  源标签、阶段参数、方向筛选或成功定义。夹爪在官方原有reset后核对，实际路径通过。
  CPU测试产物已按清单清理，官方数据/资产/缓存保留。下一步三任务串行正式验收，
  每项20成功且不超过累计200候选/2400秒/4GiB；工作代码与输入身份保持冻结。

- **G2.2正式验收完成，待主线收尾（2026-10-28）**：三个任务分别93/181/102候选
  获得20条官方any-step成功，约759/1614/1029秒，全部在冻结累计预算内；终态成功
  分别19/20、20/20、20/20。合计316个正常任务失败、0执行错误，10213控制步、
  20546双相机RGB观察和1540个HDF5数组字节读回及训练读取通过。各20个新场景/
  初态与官方源不同；任务和完整源池家族划分通过。三项独立身份准入已写入gate，
  G1/G2.1条目及代码闭包保持，不重复旧原生或已通过的2150项完整回归。
  已按逐文件清单删除120份重复中间数组（666307442内容字节），保留正式60条、
  HDF5及官方输入/资产/归档/安装缓存；退役中间目录仅剩元数据，不能完整续读。
  下一批G2.3冻结SlideOvenRack、SlideToasterOvenRack同名官方模板及累计预算，
  源归档/payload/机器人控制/夹爪/资产仍待审计，未猜测支持范围或启动下一批仿真。
  详见[G2.2验收](validation/validation-robocasa-mimicgen-g2-fridge-rack.json)与
  [G2.3冻结计划](validation/robocasa-mimicgen-g2-next-rack-plan.json)。

- **G2.2 DONE（2026-10-28）**：实现`a826281`和准入`7297879`已ff-only合入main并
  部署。三项页面固定10源、无需额外源数据集、计划按钮可用均通过，未提交用户作业。
  目录279项/135可用，RoboCasa官方MimicGen累计6项；旧配方身份/可用性及8生成、
  8数据集、56运行、2训练记录保持。一次后台核验353.89秒，117次HTTP响应
  40.74–90.48ms；不代表页面渲染耗时。全部60条正式数据/原生HDF5、官方输入、
  资产与安装下载缓存保留；额外清理4个临时链接及4份构建副本449993内容字节。
  完成分支已删除，主checkout保留干净目录复用，未推送；收尾按main无交叉小型
  文档例外逐文件提交，不重复已通过的原生、全回归或前端构建。下一批G2.3为
  SlideOvenRack/SlideToasterOvenRack，先做官方输入和控制边界审计，再独立20条验收；
  整个RoboCasa阶段尚未完成，RoboTwin、ManiSkill仍按既定顺序排队。

- **G2.3已启动（2026-10-28）**：G2.2工具goal已complete，累计约109分钟。下一goal
  已创建，从收尾主线`78c0097`建立`codex/robocasa-mimicgen-g2-next-racks`，复用干净
  checkout。先审计SlideOvenRack/SlideToasterOvenRack官方归档和前10条payload、
  机器人/控制器/默认夹爪及资产，再补独立任务配置与registration；不重复旧原生。
  前者官方逐阶段选源、后者跨阶段使用同一源的差别必须保留。当前仅完成静态支持
  和预算冻结，尚无新原生结果；G1/G2.1/G2.2共6项MimicGen准入保持。

- **G2.3输入与实现完成（2026-10-28）**：SlideOvenRack/SlideToasterOvenRack官方
  归档共218条源、35454帧已完成retained payload/索引/资产闭包核验；各前10条转换
  与官方prepare通过，有效源均10/10，准备含诊断约85/73秒。PandaOmron控制与
  缺省夹爪来自真实源，PandaGripper来自原生单次reset、0控制步观察；不覆盖源字段。
  共用适配器无需修改，保留Oven逐阶段选源和Toaster跨阶段同源；新增独立配置与
  registration，旧六项准入的五provider闭包保持。宿主完整回归2254通过/0跳过，
  前端42项及构建通过；CPU测试临时文件72687956内容字节已清理。现进入两项
  各1候选预检，正式20条尚未运行；见[G2.3验收记录](validation/validation-robocasa-mimicgen-g2-next-racks.json)。

- **G2.3两项预检通过（2026-10-28）**：各1完整候选；Oven成功，Toaster为正常
  原生任务失败，0执行错误。Toaster实际两阶段源索引相同，保留官方False选源语义。
  两项均在300秒/1GiB内，尚未开放正式准入。接下来串行正式各20成功，保持累计
  200候选/2400秒/4GiB上限；当前worker/配置/输入身份冻结。

- **G2.3正式验收完成，待主线收尾（2026-10-28）**：Oven/Toaster分别88/84候选获得
  20条官方any-step成功，约1054/585秒；终态分别18/20、20/20，0执行错误，预算均未超。
  40个新场景/初态、7086控制步、14252双相机RGB观察、1000数组HDF5字节读回及
  训练读取通过；Toaster全部成功轨迹保留官方跨阶段同源。两项独立身份准入已写入gate，
  旧六项准入及provider闭包保持，不重复已通过的2254项回归、42项前端检查或旧原生。
  两任务退出后，按宿主可见域进程核对和逐文件清单删除83份中间数组（483613886内容
  字节）；保留正式40条、HDF5、官方源/资产/归档/安装缓存。历史中间目录仅剩元数据，
  不再声称可完整遍历。下一批G2.4仅冻结OpenOven/CloseOven官方边界，未执行新批仿真。

- **G2.3 DONE（2026-10-28）**：实现`f69f2e5`与准入`2a493b5`已ff-only合入main并部署。
  两项页面固定10源、无需额外源数据集、计划按钮可用均已核对，未提交用户作业。
  目录281项/137可用，RoboCasa官方MimicGen累计8项；旧配方身份/可用性与8生成、
  8数据集、56运行、2训练记录保持。一次部署后台核验430.66秒，142次HTTP响应
  44.58–92.67ms，不代表页面渲染耗时；页面正常后台刷新时继续使用本次有效快照。
  本轮合计删除556751874内容字节，包括CPU临时文件、83份中间数组、4份构建副本；
  4个临时链接已移除，目标环境/缓存未动。正式40条/HDF5、官方源/资产/安装归档保留。
  完成分支已删除，主checkout保留干净目录复用；未推送。收尾仅更新main无交叉文档，
  按明确路径提交，不重复完整回归或原生。下一批G2.4为OpenOven/CloseOven，仍须先
  核验源数据/机器人控制/默认夹爪和官方prepare；整个RoboCasa阶段尚未交付，后续
  RoboTwin、ManiSkill继续排队。详见[G2.3验收](validation/validation-robocasa-mimicgen-g2-next-racks.json)。

- **G2.4已启动（2026-10-28）**：G2.3工具goal已complete，累计约62分钟，完成审计
  与收尾主线`a87a3b8`一致；从该基点创建`codex/robocasa-mimicgen-g2-oven-doors`。
  仅激活OpenOven/CloseOven冻结范围，先审计官方源和实际机器人/控制器/缺省夹爪，
  再补独立配置及共享适配器调用；保持现有8项有效准入和身份。启动记录尚无新输入
  下载、prepare或原生候选，不重复上一goal完整回归。详见
  [G2.4计划](validation/robocasa-mimicgen-g2-oven-doors-plan.json)。

- **G2.4输入、实现和预检通过（2026-10-28）**：两项官方归档共215条源、33785帧，
  全retained payload/索引/资产及前10条转换读回通过；官方prepare均10/10有效，含
  零步诊断约95/111秒。实际源PandaOmron/HYBRID_MOBILE_BASE+OSC_POSE、缺省夹爪
  未改写，原生PandaGripper及CloseOven的Y_OFS=-0.25已核实；共享适配器原样复用。
  完整宿主回归2354通过，新增2例测试误把顶层字段从runtime读取而失败；仅修正测试
  路径后定向2例通过，最终2356个不同用例通过，不伪称初次完整回归全绿，也不重复
  无变化全套。前端44项/构建通过。两项各1候选预检完整执行、正常任务失败、0执行
  错误，worker和输入已冻结；尚无正式20条或新准入。CPU临时产物75430663内容字节
  已按清单清理；官方输入/资产/归档/安装缓存保留。下一步两项串行正式验收，仍按
  每项累计200候选/2400秒/4GiB，不改官方handle/door阶段及offset或any-step成功判据。
  详见[G2.4验收记录](validation/validation-robocasa-mimicgen-g2-oven-doors.json)。下一组
  [G2.5计划](validation/robocasa-mimicgen-g2-toaster-oven-doors-plan.json)仅冻结官方静态
  范围和预算，未下载源、运行仿真或激活goal。

- **G2.4正式验收完成，待主线收尾（2026-10-28）**：OpenOven/CloseOven分别40/198候选
  获得20条官方any-step成功，约444/2127秒；终态成功分别20/20、18/20，全部在冻结
  200候选/2400秒/4GiB上限内，无重试、0执行错误，未改官方成功判据。40个新场景/
  初态、6836控制步、13752双相机RGB观察、1040个HDF5数组字节读回及训练读取通过。
  每项完整源池及源家族保持TRAIN；两项独立准入已写入gate，旧8项准入和7个provider
  闭包不变。沿用已通过的2354+定向修正2项回归、44项前端检查与构建，不重复旧原生。
  原生退出后，按宿主进程核对及逐文件清单清理80份中间数组（446885326内容字节）；
  正式40条、HDF5、官方源/资产/归档/安装缓存保留。中间目录仅剩历史元数据，不能
  完整遍历或续跑。下一批G2.5仅冻结OpenToasterOvenDoor/CloseToasterOvenDoor官方
  范围；本批完成主线、部署、页面和清理复核前，不激活下一goal。

- **G2.4 DONE（2026-10-28）**：实现`a5c7cbd`与准入`aca3c54`已ff-only合入main并部署。
  两项页面固定10源、无需额外源数据集、计划按钮可用均通过，未提交用户作业。
  目录283项/139可用，RoboCasa官方MimicGen累计10项；旧配方身份/可用性及8生成、
  8数据集、56运行、2训练记录保持。一次后台核验504.71秒，166次HTTP响应
  49.49–103.95ms，不代表页面渲染耗时。CloseOven正式198候选接近200上限，
  官方any-step成功20/20与终态18/20分别保留，不推断其他任务成功率或放宽未来预算。
  本批合计清理522766044内容字节，包括CPU临时产物、80份中间数组、4份构建副本；
  4个临时链接已移除，正式40条/HDF5、官方源/资产/安装归档及缓存保留。
  完成分支已删除，主checkout保留干净目录复用，未推送；收尾仅更新main无交叉
  文档并按明确路径提交，不重复全回归和原生。下一goal G2.5为官方
  OpenToasterOvenDoor/CloseToasterOvenDoor，实际源机器人/控制/夹爪仍待核验；
  整个RoboCasa阶段尚未完成，RoboTwin与ManiSkill仍按既定顺序排队。

- **G2.5已启动（2026-10-28）**：G2.4工具goal已complete，累计4773秒（约80分钟），
  完成审计与收尾主线`7498b2d`一致；从该基点创建
  `codex/robocasa-mimicgen-g2-toaster-oven-doors`，复用干净checkout。
  仅激活OpenToasterOvenDoor/CloseToasterOvenDoor官方冻结范围，源机器人、控制器、
  缺省夹爪与归档摘要仍待实际输入核对；不复制下开式Oven放置偏移，不改官方任务名。
  当前只完成启动记录，尚无本批输入下载、prepare或新原生结果；前10项MimicGen
  准入保持，不重复G2.4原生及完整回归。见[G2.5计划](validation/robocasa-mimicgen-g2-toaster-oven-doors-plan.json)。

- **G2.5输入、实现和预检通过（2026-10-29）**：两项官方归档共215条源、35284帧，
  全retained payload/索引/资产及各前10条转换读回通过；实际PandaOmron控制与缺省
  gripper字段保持，原生默认PandaGripper、Kitchen/toaster_oven/handle geom/唯一门
  joint均已核实，不复制lowerdoor放置偏移。Open官方parser有效8/10，原样排除接触
  信号全0的demo_0、demo_7；Close10/10有效。完整10条源池均保留，过滤后索引映射
  回原demo键，未改标注或阶段。prepare含诊断约74/83秒，配置与共享适配器边界一致。
  宿主完整回归2458通过/0跳过，前端46项及构建通过；CPU临时19762条、78187940
  内容字节已按清单清理。两项各1候选预检完整执行、正常任务失败、0执行错误，
  均约48秒；正式20条尚未运行，未新增准入。旧10项gate及9个provider闭包保持。
  下一步按每项累计200候选/2400秒/4GiB串行正式验收，不重复全回归和旧原生。
  见[G2.5验收](validation/validation-robocasa-mimicgen-g2-toaster-oven-doors.json)。
  [G2.6洗碗机门计划](validation/robocasa-mimicgen-g2-dishwasher-doors-plan.json)仅冻结
  下一组官方同名范围和预算，源payload/机器人/控制/夹爪未知，未激活或运行。

- **G2.5正式批次接续点（2026-10-29）**：实现`0dd1fb9`已本地提交，仍未合入main。
  OpenToasterOvenDoor正式138候选取得20条官方any-step成功，终态19/20，约1124秒；
  20个新场景/初态、3459控制步、6958双相机RGB观察、500数组HDF5字节读回及训练
  读取通过，完整源池同TRAIN。CloseToasterOvenDoor正在同一串行协调器session15312
  运行，最近观察为15候选/3成功；不得因观察中断重启或重置预算。两项新准入尚未
  开放，正式数组保留到联合验收结束。接续时先核对该句柄或权威终态，完成Close后
  才做联合准入、清理、主线与页面收尾；不重复Open原生或已通过的回归。

- **G2.5正式预算耗尽接续点（2026-10-29，替代上方运行中快照）**：同一协调器
  session15312已退出；Open正式138候选/20成功，终态19，全部读回与训练检查通过。
  Close正式200候选/11成功，终态11，189次正常官方任务失败、0原生执行异常，
  约1800秒达到候选上限；协调器在20条断言处退出，Close正式20的导出/训练验收未执行。
  只读复核未发现明确实现缺陷，物理失败因果仍未确认；不擅自增加预算、更换源或降低门槛。
  原有10项准入未变，新2项未开放；整批未完成，main仍10b91d8，当前任务分支保留且不部署，
  G2.6仍仅静态冻结。已删除Open40个经核对的中间数组副本264407834字节；
  含之前CPU临时产物，本轮已清理342595774内容字节，非物理磁盘块回收量。
  Open正式20和HDF5、Close部分11及后续retry必需的worker副本、官方源/资产/缓存保留。
  普通retry沿用原冻结200候选上限，不能继续；若批准只为Close追加最多200候选/2400秒，
  须另行审查不可变的续跑计划、继承样本和累计预算，不重复Open、不改官方策略，仍以20条验收。
  该追加方案尚未批准或执行，详见[G2.5验收与接续决定](validation/validation-robocasa-mimicgen-g2-toaster-oven-doors.json)。

- **验收政策调整与 G2.5 接续授权（2026-10-29，更新上方预算决定）**：用户将当前
  G2.5 及后续所有 benchmark 生成验收的成功数量改为每项至少10条；官方成功定义、
  独立场景、T/T+1、身份、谱系、完整源池划分、HDF5全部数组和训练读回等要求保持。
  Open实际20成功/终态19全部保留；Close现有200候选/11成功需先完成离线完整性、
  导出及训练读取验收，不能仅凭数量开放准入。原20条目标下的失败报告保持不变。
  用户另授权Close最多追加200候选，累计上限400，新增预算尚未使用；仅增加候选数，
  原累计2400秒、4GiB及磁盘停止条件不变，不能采用旧提案中的额外2400秒。
  优先验收已有11条，达到新标准后无需继续生成；G2.5仍待准入/主线/页面/清理收尾，
  G2.6不提前激活，未来目标已改为每项10条。详见[统一验收政策](data-generation-acceptance-policy.md)。

- **G2.5 DONE（2026-10-29，按generation-formal-10.v1）**：原生生成版本`0dd1fb9`保留，
  当前政策代码`a3f1dcd61db53b2ee3081e44ea602a128e0b5ed5`经完整回归后，准入`9587cc9`已ff-only合入main并部署。
  Open保留20条官方any-step成功/终态19，
  Close保留11条成功/终态11，均通过离线完整性、HDF5与训练读回。
  Close原target20的partial/failed报告和PARTIAL manifest保持不变；新政策验收单独留证，
  未追加native候选，不宣称原20目标完成或当前worker重新生成过历史数据。
  两项页面固定10条原始源池、计划入口及无需额外源数据集均通过，未提交用户作业。
  Open有效8条/Close10条来源差别保留；全部源池同TRAIN。目录285项/141可用，
  RoboCasa官方MimicGen累计12项；旧配方身份/可用性及用户记录保持。
  一次后台核验582.09秒，191次HTTP响应
  53.78–106.32ms，不代表页面渲染耗时。当前政策完整回归
  2466项通过，未改前端复用46项及构建结果。
  合计清理570932656内容字节，全部31条有效数据/HDF5及官方源、资产、缓存保留。
  完成分支已删除，checkout保留干净复用，未推送；收尾仅按文件提交无交叉文档。
  下一goal G2.6为OpenDishwasher/CloseDishwasher，每项目标10条，尚未激活；
  整个RoboCasa阶段尚未完成，RoboTwin与ManiSkill按顺序排队。

### G2.6 激活（2026-10-29）

G2.5 完成记录已合入 `ef126c0`，旧 goal 已结束。按用户重启与顺序推进授权，
新 goal 为 OpenDishwasher/CloseDishwasher；正式成功门槛每项 10 条，
原有每项 200 候选、2400 秒、4 GiB 上限不变。G2.5 追加的 200 次候选未使用，
不自动转作本批额外预算。先核对真实官方源，再完成独立同名注册和必要验证；
来源、控制和成功语义严格采用冻结官方版本。

工作分支 `codex/robocasa-mimicgen-g2-dishwasher-doors` 基于 `ef126c0`；
本批记录目录 `.local-data/validation/robocasa-mimicgen-g2-dishwasher-doors-20261029`。

### G2.6 按新数量准入政策收尾（2026-10-29）

- OpenDishwasher：200候选、6/10成功，独立离线审计通过，`accepted_partial`；原失败报告及PARTIAL6不变。CloseDishwasher：35候选、10/10成功，完整正式审计通过。未转入追加200候选，也未增加仿真。
- 全部16条保留数据通过T/T+1、场景/初态、完整源池TRAIN、2500训练转换及416个HDF5数组检查；官方控制、成功判据及33个provider/3个capture执行身份未因政策改变。
- 产品提交`d62bed0`，准入提交`ea323d9`已线性合入main；最终2619项平台回归、51项前端检查及构建通过。线上页面明确展示6/10不足，两项可创建计划；隔离计划检查确认旧worker计划仍409拒绝，新计划使用当前worker，未提交线上作业。
- 唯一后台目录检查671.924秒，220次HTTP采样57.96–126.06毫秒，原用户记录不变；不将该次后台耗时误称为页面响应耗时或性能提升。
- 清理32个重复NPZ、两轮政策CPU临时目录及重复构建/临时链接；保留canonical16、2HDF5、官方源/资产/安装缓存。旧隔离job不再可retry/resume，保留报告明确其历史性质。
- 下一阶段为已冻结的G2.7微波炉开关门，继续目标10及独立部分准入规则。详见[G2.6完整记录](validation/validation-robocasa-mimicgen-g2-dishwasher-doors.json)。

### G2.7 激活（2026-10-29）

已从完成G2.6的main `7ad7b94` 创建 `codex/robocasa-mimicgen-g2-microwave-doors`。
先核对OpenMicrowave/CloseMicrowave真实官方payload，严格复用同名官方配置、接口和环境；
每项目标10、最多200候选/2400秒/4GiB，沿用最新正成功部分准入规则，不转入旧追加预算。
激活时尚未下载新数据或执行原生候选，详见[G2.7计划](validation/robocasa-mimicgen-g2-microwave-doors-plan.json)。

### G2.7 验收与部署完成（2026-10-29）

- OpenMicrowave：41候选、10/10条官方any-step成功，终态成功10条；CloseMicrowave：38候选、10/10条官方any-step成功，终态成功8条。两项原正式报告均passed，无额外重跑；独立v2准入记录复用正式逐数组检查。
- 合计20条有效轨迹、5052训练转换、520个HDF5数组，完整源池TRAIN和T/T+1契约通过；仍保留目标10、正成功可部分准入、0成功阻止准入的统一规则。
- 产品提交`47c212f`通过2734项平台回归、57项前端检查及构建；最初因准备配置尚未写入导致的测试失败日志保留，最终完整回归通过。旧144条准入记录和既有provider执行身份不变。
- 已清理40个中间NPZ和两轮CPU临时树，删除文件内容469200230字节；canonical20、2份HDF5、官方源/准备数据及安装缓存保留。另删除450938字节重复构建和4个临时链接；主线部署及页面复核均通过。
- 准入提交`98784b8`已ff-only合入main并部署；唯一目录检查768.404秒，251次HTTP采样63.60–138.22毫秒，用户记录不变。页面两项固定官方源10、冻结按钮可用，未提交线上计划或作业。
- G2.8预定OpenStandMixerHead/CloseStandMixerHead；G2.7已完成主线复核和本地分支删除，未推送；接下来激活该计划。详见[G2.7验收记录](validation/validation-robocasa-mimicgen-g2-microwave-doors.json)。

### G2.8 激活（2026-10-29）

G2.7已完成并记录在main `77db09d`，完成分支已删除。下一goal已创建，
从该基点建立`codex/robocasa-mimicgen-g2-stand-mixer-heads`，仅推进官方
OpenStandMixerHead/CloseStandMixerHead。先核对真实官方payload、完成prepare及实际默认gripper绑定，
然后冻结实现并做一次最终回归/前端构建，避免G2.7准备配置未齐时提前测试的重复开销。
每项目标10、最多200候选/2400秒/4GiB，沿用正成功部分准入规则，不转入旧追加预算；
激活时尚无新下载、prepare、原生候选或准入。详见[G2.8计划](validation/robocasa-mimicgen-g2-stand-mixer-heads-plan.json)。

G2.8真实数据审计发现：两项共219集官方`fixture_refs={}`、`object_cfgs=[]`，
对应官方环境直接`get_fixture`且不注册引用。旧离线输入转换器的非空引用限制不适用；
采用仅绑定这两项新provider的独立输入转换器，保留原始元数据，不补造fixture引用，
不修改官方算法/成功判据或旧任务执行闭包。完整官方归档已保留；独立转换器保真支持空元数据，实际官方prepare/reset已通过。

<!-- g28-final-progress:start -->
G2.8实现`bb9ed3f`验证记录保持不变；OpenStandMixerHead 10/10，99候选，794.842秒，v2=passed，原job=succeeded，stop=target_reached；CloseStandMixerHead 10/10，22候选，181.981秒，v2=passed，原job=succeeded，stop=target_reached。共核验500个HDF5数组、2302条训练转换；官方any-step成功20，final-state成功20。

已按实际清理报告删除43个中间数组文件，含CPU临时树共307327462字节文件内容；保留20条canonical轨迹和2份HDF5。部署`c84bd88`、页面与临时链接/重复构建清理已验证；最终文档已线性合入main，完成分支已安全删除。G2.9电水壶盖goal已在全部收尾后独立激活。详见[G2.8验收记录](validation/validation-robocasa-mimicgen-g2-stand-mixer-heads.json)。
<!-- g28-final-progress:end -->


G2.9从已完成主线`58a3d06`启动：仅接入官方`OpenElectricKettleLid`与`CloseElectricKettleLid`，先核对真实payload，再实现、验证与准入。真实官方输入、prepare和运行绑定已通过；每项目标10条，正成功部分准入及200候选/2400秒上限保持。详见[计划](validation/robocasa-mimicgen-g2-electric-kettle-lids-plan.json)与[进度](validation/validation-robocasa-mimicgen-g2-electric-kettle-lids.json)。

<!-- g29-final-progress:start -->
G2.9实现`cadc3cc`验证记录保持不变；OpenElectricKettleLid 10/10，15候选，138.874秒，v2=passed，原job=succeeded，stop=target_reached；CloseElectricKettleLid 10/10，24候选，171.986秒，v2=passed，原job=succeeded，stop=target_reached。共核验500个HDF5数组、2015条训练转换；官方any-step成功20，final-state成功18。

已按实际清理报告删除46个中间数组文件，含CPU临时树共280349560字节文件内容；保留20条canonical轨迹和2份HDF5。部署`0c586db`、页面与临时链接/重复构建清理已验证；最终文档已线性合入main，完成分支已安全删除。G2.10电水壶开关goal已在全部收尾后独立激活。详见[G2.9验收记录](validation/validation-robocasa-mimicgen-g2-electric-kettle-lids.json)。
<!-- g29-final-progress:end -->

G2.9另修复页面目录扫描对同一24.6GB共享资产的重复校验：advisory单次扫描由20次完整hash改为首尾各1次，严格目录/所选配方/原生执行路径保持。独立实现`475fa23`通过2996项完整回归；原生2979项与前端69项/构建证据保持。部署后台检查218.969秒、接口70.894–101.577毫秒（非页面绘制耗时）；上一批18项后台871.313秒，当前20项。所有清理阶段共删除373781305字节文件内容，保留正式数据、官方下载和安装缓存。

<!-- g210-final-progress:start -->
G2.10实现`26bdb10`验证记录保持不变；TurnOnElectricKettle 10/10，13候选，139.873秒，v2=passed，原job=succeeded，stop=target_reached。共核验250个HDF5数组、1238条训练转换；官方any-step成功10，final-state成功10。

已按实际清理报告删除23个中间数组文件，含CPU临时树共198749571字节文件内容；保留10条canonical轨迹和1份HDF5。部署`f864be1`、页面与临时链接/重复构建清理已验证；最终文档已线性合入main，完成分支已安全删除。本轮含重复构建共清理199200624字节文件内容。G2.11官方水龙头开关goal已在全部收尾后独立激活。详见[G2.10验收记录](validation/validation-robocasa-mimicgen-g2-electric-kettle-power.json)。
<!-- g210-final-progress:end -->

<!-- g211-final-progress:start -->
G2.11实现`cd50f64`验证记录保持不变；TurnOnSinkFaucet 10/10，51候选，675.424秒，v2=passed，原job=succeeded，stop=target_reached；TurnOffSinkFaucet 10/10，24候选，267.704秒，v2=passed，原job=succeeded，stop=target_reached。共核验520个HDF5数组、3888条训练转换；官方any-step成功20，final-state成功19。

已按实际清理报告删除40个中间数组文件，含CPU临时树共373999109字节文件内容；保留20条canonical轨迹和2份HDF5。部署`29c839c`、页面与临时链接/重复构建清理已验证；最终文档已线性合入main，完成分支已安全删除。本轮含重复构建共清理374450201字节文件内容。G2.12官方微波炉开关按钮goal已在全部收尾后独立激活。详见[G2.11验收记录](validation/validation-robocasa-mimicgen-g2-sink-faucets.json)。
<!-- g211-final-progress:end -->

<!-- g212-final-progress:start -->
G2.12实现`b9ca026`验证记录保持不变；TurnOnMicrowave 10/10，15候选，156.396秒，v2=passed，原job=succeeded，stop=target_reached；TurnOffMicrowave 10/10，20候选，211.530秒，v2=passed，原job=succeeded，stop=target_reached。共核验520个HDF5数组、2834条训练转换；官方any-step成功20，final-state成功20。

已按实际清理报告删除43个中间数组文件，含CPU临时树与重复构建共272655175字节文件内容；保留20条canonical轨迹、2份HDF5及官方输入和安装缓存。部署`a67c383`、API/页面、临时链接清理均通过，收尾文档已ff-only合入`a4fa2de`，完成分支已安全删除，未推送。G2.12已完成；G2.13官方TurnOnStove/TurnOffStove静态边界已独立审核并于收尾后单独激活，真实payload/prepare/native尚未执行。详见[G2.12验收记录](validation/validation-robocasa-mimicgen-g2-microwave-power.json)。
<!-- g212-final-progress:end -->

### G2.13 — 官方炉灶开关（完成）

仅推进官方同名 `TurnOnStove` / `TurnOffStove`，基点为 G2.12 收尾主线 `dd352c3`。详见[执行计划](validation/robocasa-mimicgen-g2-stove-power-plan.json)和[进度记录](validation/validation-robocasa-mimicgen-g2-stove-power.json)。

保留官方两阶段旋钮接触→终止、offset `[10,20]` / `[0,0]`、noise 0、NN5、interp5、`select_src_per_subtask=false` 和旋钮关节成功判据。两项全源实测 refs 为空、每集含完整 `task_refs.knob/cookware_burner` 和锅具资源；原始 `knob_id`/`gripper_types` 缺失均保留。官方prepare与各一次fresh reset通过，默认PandaGripper和随机旋钮路径已确认；非随机且缺少task_refs的官方分支未被本批触发，不据此宣称该路径已验证。

每项目标10条，完整审计后有成功但不足10条允许部分准入并记录实际/目标/原因；0条保持阻止。每项正式最多200候选/2400秒/4GiB，另有1候选诊断；不转入旧追加预算。先核验固定首10官方源及prepare/reset，绑定后统一验证，验收后清理、记录及线性合入。两项正式验收均达到10/10，独立v2准入、主线部署与页面复核均完成，详见本节末尾和JSON记录。

<!-- g213-final-progress:start -->
G2.13实现`238ee23`验证记录保持不变；TurnOnStove 10/10，32候选，347.943秒，v2=passed，原job=succeeded，stop=target_reached；TurnOffStove 10/10，73候选，1046.305秒，v2=passed，原job=succeeded，stop=target_reached。共核验520个HDF5数组、5314条训练转换；官方any-step成功20，final-state成功19。

已按实际清理报告删除43个中间数组文件，含CPU临时树共447355242字节文件内容；保留20条canonical轨迹和2份HDF5。部署`8ed6133`、API/页面及临时链接清理均通过；收尾文档已ff-only合入`f1cbed0`，完成分支已安全删除，未推送。本轮含重复构建共清理447806400字节文件内容。G2.14官方Blender开盖/关盖已独立审核，并在本goal全部收尾后单独激活。详见[G2.13验收记录](validation/validation-robocasa-mimicgen-g2-stove-power.json)。
<!-- g213-final-progress:end -->


### G2.14 — 官方 Blender 开盖/关盖（已完成）

从完成 G2.13 的 main `d016a35` 创建独立分支 `codex/robocasa-mimicgen-g2-blender-lids`。仅推进官方 `OpenBlenderLid` / `CloseBlenderLid`，已核对两者不同阶段、自由辅助盖体及官方缓存/接触/距离判据。两份20250822官方数据各106条，实际空refs/objects和缺失字段均保留；固定首10已通过官方准备和parser，实际默认PandaGripper已绑定。每项目标10、最多200候选/2400秒/4GiB，正成功部分准入规则保持。

<!-- g214-final-progress:start -->
G2.14实现`04e1b2a`验证记录保持不变；OpenBlenderLid 10/10，16候选，209.032秒，v2=passed，原job=succeeded，stop=target_reached；CloseBlenderLid 1/10，155候选，2401.417秒，v2=accepted_partial，原job=cancelled，stop=cumulative_wall_budget。共核验275个HDF5数组、2370条训练转换；官方any-step成功11，final-state成功9。

已按实际清理报告删除25个中间数组文件，含CPU临时树共312939674字节文件内容；保留11条canonical轨迹和2份HDF5。部署`1fc8fad`、页面与临时链接/重复构建清理已验证；收尾文档已ff-only合入`3a8e002`，完成分支已删除，未推送；含重复构建共清理313390867字节文件内容。G2.15 TurnOnBlender已独立审核，并在本goal全部收尾后单独激活。详见[G2.14验收记录](validation/validation-robocasa-mimicgen-g2-blender-lids.json)。
<!-- g214-final-progress:end -->


### G2.15 — 官方 TurnOnBlender（输入与准备通过）

从完成 G2.14 的 main `6592477` 创建 `codex/robocasa-mimicgen-g2-blender-power`。仅接入官方同名 TurnOnBlender，19份边界文件重新核对，实际捕获48个provider、3个capture、199个闭包文件及159项旧准入基线。20250822 human数据及真实机器人、夹爪、refs、对象与资产仍待审计，不复用开盖/关盖的空对象假设。单终结button阶段、盖到位后的接触释放沿与官方turned_on缓存判据保持；目标10、200候选/2400秒/4GiB、正成功部分准入规则保持。

<!-- g215-final-progress:start -->
G2.15 验收与既有分支收口已核实：TurnOnBlender 10/10, 40 candidates, v2=passed, original job=succeeded。测试、原生和部署证据保持原样，未增加候选或重跑。保留 10 条 canonical 和 1 份 HDF5；精确清理共 204302394 字节文件内容。已合入 main a7b55a4155f99bf1c406ea4b65d04ae72af8e874，原任务分支已安全删除，W 已 detached。完成记录已随后提交并 ff-only 合入 main `98ff28e`，G2.15 goal 已完成（约38分07秒）；后续 G2.16 已独立激活。详见 [G2.15 验收记录](validation/validation-robocasa-mimicgen-g2-blender-power.json)。
<!-- g215-final-progress:end -->


### G2.16 — 官方 CoffeeServeMug / CoffeeSetupMug / StartCoffeeMachine（准备完成）

从完成 G2.15 的 main `98ff28e` 创建 `codex/robocasa-mimicgen-g2-coffee`。按原队列顺序接入三项同名官方 coffee 任务；重新核对 21 份源码证据与 4 个官方仓库，现场捕获 49 个 provider、3 个 capture、203 个闭包文件和 160 条旧准入。真实 payload、机器人、夹爪、refs、对象与资产均待审计。Serve/Setup 保留 obj/contact 到 coffee_machine receptacle site 的两阶段，Start 保留官方随机 button pose 与缓存成功判据。每项目标 10、累计 200 候选 / 2400 秒 / 4 GiB，正成功部分准入；不转移旧任务剩余额度。

<!-- g216-final-progress:start -->
G2.16 验收与既有分支收口已核实：CoffeeServeMug 10/10, 27 candidates, v2=passed, original job=succeeded; CoffeeSetupMug 10/10, 25 candidates, v2=passed, original job=succeeded; StartCoffeeMachine 10/10, 63 candidates, v2=passed, original job=succeeded。测试、原生和部署证据保持原样，未增加候选或重跑。保留 30 条 canonical 和 3 份 HDF5；精确清理共 574968842 字节文件内容。已合入 main 23ffbd1ecb240be693a0a12413c288bf93d87422，原任务分支已安全删除，W 已 detached。最终完成文档已随后提交并ff-only合入main `e9d3bda`，G2.16 goal已完成（约56分37秒）；后续G2.17已独立激活。详见 [G2.16 验收记录](validation/validation-robocasa-mimicgen-g2-coffee.json)。
<!-- g216-final-progress:end -->


### G2.17 — 官方 CloseCabinet / CloseFridge（已完成）

激活时边界快照：从完成 G2.16 的 main `e9d3bda` 创建 `codex/robocasa-mimicgen-g2-cabinet-fridge-close`。按原队列顺序接入两项同名官方柜门/冰箱门关闭任务；重新核对 26 份源码证据与 4 个官方仓库，现场捕获 52 个 provider、3 个 capture、213 个闭包文件和 163 条旧准入。真实 payload、机器人、夹爪、refs、对象与资产均待审计。保留官方四阶段、单门动态 skip、null stage 与 door-order postprocess；隔离的新 provider/lineage/binding 设计已审定，实现与验证仍待完成，旧身份不得失效。每项目标 10、累计 200 候选 / 2400 秒 / 4 GiB，正成功部分准入；不转移旧任务剩余额度。

<!-- g217-final-progress:start -->
G2.17 验收与既有分支收口已核实：CloseCabinet 5/10, 166 candidates, v2=accepted_partial, original job=cancelled; CloseFridge 10/10, 131 candidates, v2=passed, original job=succeeded。测试、原生和部署证据保持原样，未增加候选或重跑。保留 15 条 canonical 和 2 份 HDF5；精确清理共 289224373 字节文件内容。已合入 main a90c6ce07b9129a121b7d0534bdca5b8af2e8421，原任务分支已安全删除，W 已 detached。该完成记录随后已提交并ff-only合入main `73b579e`，G2.17 goal工具已标记完成（约1小时51分钟）；G2.18已另行创建。详见 [G2.17 验收记录](validation/validation-robocasa-mimicgen-g2-cabinet-fridge-close.json)。
<!-- g217-final-progress:end -->


### G2.18 — 官方 OpenCabinet / OpenFridge（DONE，部分成功准入）

激活时记录（历史）：从完成 G2.17 的 main `73b579e` 创建 `codex/robocasa-mimicgen-g2-cabinet-fridge-open`。按原队列顺序接入两项同名官方柜门/冰箱门开启任务；重新核对 28 份源码证据与 4 个官方仓库，现场捕获 54 个 provider、3 个 capture、222 个闭包文件和 165 条旧准入。当时真实 payload、机器人、夹爪、refs、对象与资产待审计，实现与验证待完成；现已完成，结果见下。保留官方四阶段 handle、零 offset、stage3 pad_zero、tuple-length skip 原返回值及 door-order postprocess；采用 Open 专用隔离 provider/lineage/binding，旧身份保持有效。每项目标 10、累计 200 候选 / 2400 秒 / 4 GiB，正成功部分准入；不转移旧任务剩余额度。

<!-- g218-final-progress:start -->
G2.18 DONE。OpenCabinet 2/10，121候选，v2=accepted_partial，原formal=failed/job=cancelled/manifest=PARTIAL，stop=cumulative_wall_budget；OpenFridge 6/10，123候选，v2=accepted_partial，原formal=failed/job=cancelled/manifest=PARTIAL，stop=cumulative_wall_budget。官方any-step成功8，final-state成功8；208个HDF5数组、3695条训练转换已核验。目标10数量缺口保留，未增加候选或重跑。

保留8条canonical和2份HDF5；CPU/native清理369780143字节，加重复构建共370231463字节文件内容。部署/UI、临时链接清理及分支收口已核实；既有分支合入main `3fb6fb9`，W已detached、旧分支已删除。上述为收口工具生成时快照；最终文档已提交并ff-only合入main `332fac4`，G2.18 goal已真实完成（累计约2小时22分）。随后已单独创建G2.19。详见[G2.18验收记录](validation/validation-robocasa-mimicgen-g2-cabinet-fridge-open.json)。
<!-- g218-final-progress:end -->


### G2.19 — 官方 PreheatOven（验收及既有分支收口已核实）

从完成 G2.18 的 main `332fac4` 创建 `codex/robocasa-mimicgen-g2-oven-preheat`。按原队列接入单项 PreheatOven；重新核对 12 份官方小源码与 4 个冻结仓库，实际捕获 56 个 provider、3 个 capture、231 个闭包文件和 167 条旧准入。该激活时快照中的真实源、机器人/夹爪、refs/对象与资产当时待核；现已完成审计，见下方结果。保留 knob/contact 两阶段、跨阶段同源、官方缓存温度成功与完整旋钮接触集；旧身份不变。目标10、200候选/2400秒/4GiB/1000步，完全审计的正成功可部分准入，0阻止，不转旧额度。

<!-- g219-final-progress:start -->
G2.19 验收与既有分支收口已核实：PreheatOven 10/10, 44 candidates, v2=passed, original job=succeeded。测试、原生和部署证据保持原样，未增加候选或重跑。保留 10 条 canonical 和 1 份 HDF5；精确清理共 310205843 字节文件内容。已合入 main 4f6a7e20156f54b336bc24f00fad5430af490c56，原任务分支已安全删除，W 已 detached。上述为收口记录生成时快照；最终文档现已提交并ff-only合入main `ee3149c`，G2.19 goal已真实完成（goal累计执行约43分钟）。随后已单独创建G2.20。详见 [G2.19 验收记录](validation/validation-robocasa-mimicgen-g2-oven-preheat.json)。
<!-- g219-final-progress:end -->


### G2.20 — 官方 AdjustWaterTemperature / TurnSinkSpout（验收及既有分支收口已核实）

G2.20 启动时记录：从实际完成 G2.19 的 main `ee3149c` 创建 `codex/robocasa-mimicgen-g2-sink-temperature-spout`。按原队列依次接入 AdjustWaterTemperature、TurnSinkSpout；重新核对 16 份官方小源码与 4 个冻结仓库，实际捕获 57 个 provider、3 个 capture、234 个闭包文件和 168 条旧准入。真实源、机器人/夹爪、refs/对象与资产仍待核。保留两阶段、各stage独立选源，AdjustWaterTemperature原water_on与温度阈值、TurnSinkSpout原方向判据及完整spout-body接触集；旧身份不变。每任务目标10、200候选/2400秒/4GiB/1000步，完全审计的正成功可部分准入，0阻止，不转旧额度或跨任务额度。

<!-- g220-final-progress:start -->
G2.20 验收与既有分支收口已核实：AdjustWaterTemperature 10/10, 67 candidates, v2=passed, original job=succeeded; TurnSinkSpout 10/10, 60 candidates, v2=passed, original job=succeeded。测试、原生和部署证据保持原样，未增加候选或重跑。保留 20 条 canonical 和 2 份 HDF5；精确清理共 365742210 字节文件内容。已合入 main 716a55f98c589d339100e0b5569c5bd478104cbe，原任务分支已安全删除，W 已 detached。本记录生成时，其最终文档提交尚未创建，由 root 随后提交、ff-only 合入并更新 goal；后续目标未激活。详见 [G2.20 验收记录](validation/validation-robocasa-mimicgen-g2-sink-temperature-spout.json)。
<!-- g220-final-progress:end -->

G2.20输入审计历史快照（2026-10-30，后续状态见上方最终进展）：AdjustWaterTemperature 106条/20953帧，TurnSinkSpout 109条/11130帧，完整归档、源数组/XML/资产及首10无损读回通过。水温复用generic转换器；水嘴使用精确任务隔离转换器，保留官方空fixture_refs与task_refs。首次归档审计因根README额外文件停止，已复用原下载补审，没有重下载。该快照时两任务正式候选尚未开始，默认夹爪与parser有效源尚待本轮官方准备观察；安装下载缓存及全部有效输入保留。


### G2.21 — 官方 TurnOnToaster（验收及既有分支收口已核实）

从已完成 G2.20 的 main `8a3fdba` 启动；两阶段同源、首段 offset [0,5]、原 slot-floor 接触与 side lever 选择、缓存 turned_on 状态机均保持。实际108条输入与隔离converter已核验，prepared/default-gripper已实测绑定；原生生成与准入审计已通过，旧身份和预算不转移。

<!-- g221-final-progress:start -->
G2.21 验收与既有分支收口已核实：TurnOnToaster 10/10, 33 candidates, v2=passed, original job=succeeded。测试、原生和部署证据保持原样，未增加候选或重跑。保留 10 条 canonical 和 1 份 HDF5；精确清理共 213635039 字节文件内容。已合入 main 6200558fddb2f9fed190239c44bce2f379ee2a82，原任务分支已安全删除，W 已 detached。本记录生成时，其最终文档提交尚未创建，由 root 随后提交、ff-only 合入并更新 goal；后续目标未激活。详见 [G2.21 验收记录](validation/validation-robocasa-mimicgen-g2-toaster-power.json)。
<!-- g221-final-progress:end -->


### G2.22 — 官方 AdjustToasterOvenTemperature / TurnOnToasterOven（验收及既有分支收口已核实）

从已完成 G2.21 的 main `3af67d5` 启动；按原顺序接入 AdjustToasterOvenTemperature / TurnOnToasterOven；已注册 SlideToasterOvenRack 不重复接入。两阶段同源、首段 offset [10,20]、原 initial_temp 方向与温差阈值、缓存 time 及官方更新顺序均保持。实际 metadata、通用 converter、prepared/default-gripper 与原生准入均已审计通过，旧身份保持不变，未转移预算。

<!-- g222-final-progress:start -->
G2.22 验收与既有分支收口已核实：AdjustToasterOvenTemperature 10/10, 40 candidates, v2=passed, original job=succeeded; TurnOnToasterOven 10/10, 25 candidates, v2=passed, original job=succeeded。测试、原生和部署证据保持原样，未增加候选或重跑。保留 20 条 canonical 和 2 份 HDF5；精确清理共 401025741 字节文件内容。已合入 main b8b4b199229ae2932937a7dfd645c4a174c8bd48，原任务分支已安全删除，W 已 detached。本记录生成时，其最终文档提交尚未创建，由 root 随后提交、ff-only 合入并更新 goal；后续目标未激活。详见 [G2.22 验收记录](validation/validation-robocasa-mimicgen-g2-toaster-oven-controls.json)。
<!-- g222-final-progress:end -->


### G2.23 — 官方支持范围收口（完成）

固定四仓与当前产品未变，65项逐一归类：42个精确同名加1个官方教程映射均已准入，
38项 passed、5项 accepted_partial。43个任务绑定实际使用42个provider注册，
OpenDrawer/CloseDrawer共用一个。38项表示按适用门槛通过；CloseToasterOvenDoor的
11条满足调整后的10条门槛，原20条目标未达的历史仍保持。

17项PickPlace/PnP映射待证和5项任务专属入口未明确均保留具体原因与重开条件，
没有已证明支持而漏接的任务。本轮只核对静态身份与报告摘要：33个原始报告及198个
历史JSON引用一致；HDF5仅查存在/大小，没有重新读取数组或运行原生、下载、全回归。
未产生待清理测试产物；仅保留小型审计及接续记录。

下一goal为G3.0，先盘点RoboTwin100组合的证据与当前政策，不直接重跑95项。
历史层级仍为12正式20条、83小批2条、4部分各1条、1零成功；现有60条gate中59项
在已部署目录可用。stack_blocks_two.clean的旧1条gate身份过期，后续2条证据身份有效，
需独立准入审核。导出是否缺失及等价读回契约、四项执行错误的分类、旧2条诊断目标的
新政策适用均需明确。保留旧报告/目标，原生预算0；后续执行批次再冻结目标10与累计预算。

详见[G2.23逐项记录](validation/validation-robocasa-mimicgen-g2-scope-closeout.json)、
[支持矩阵](robocasa-mimicgen-support-matrix.md)、[G3.0冻结计划](validation/robotwin-g3-evidence-plan.json)。
本地集成和工具goal实际完成记录保存在本批次 `final-integration-record.json` 与
`goal-tool-completion.json`；原生历史报告不改写。


### G3.0 — RoboTwin证据与政策衔接（已启动）

G2.23工具goal已完成，主线基点`38e038c`，新分支`codex/robotwin-g3-evidence`。
按[冻结计划](validation/robotwin-g3-evidence-plan.json)核对100组合的实际证据与适用
导出/读回契约，先保存逐项复用、缺口和后续小批安排。原生候选、prepare/reset、
下载、全回归及大数组审计预算均为0；本次激活未改gate或运行新仿真。

### G3.0 — 证据审核结果与接续

100组合逐项库存已保存：12正式20条、83小批2条、4部分1条、1零成功；410条
canonical路径及大小吻合，本次没有读取或哈希数组。100份选定报告及24个正式
审计引用摘要相符，当前provider及最近部署快照身份匹配。4个partial均找到历史
读回，纠正计划初查的缺项判断；原报告和失败统计未改。适用等价格式为完整验证的
canonical NPZ+JSON，不因缺少native_hdf5字段重做导出。

独立offline_admission审核保持原2/20目标及状态，对旧诊断数据以10作现行比较目标，
不能称为历史正式10条运行。下一批G3.1精确10组合含stack_blocks_two.clean过期gate；
其后每批最多10个小批组合，另列正式证据复用、两项离线partial、真实异常及零成功
有界调查。详见[官方边界](robotwin-generation-support.md)、
[逐项库存](validation/validation-robotwin-g3-evidence.json)、
[接续预算及任务表](validation/robotwin-g3-followup-plan.json)。

本次另修正G2.23清单33个报告路径引用；全部43个已准入项逐条匹配gate路径/SHA，
原生结果、身份及数量结论未受影响。修正已随`82a80af`线性合入main，旧v2和完成
回执保留，v3及独立修正记录保存原因。G3.0仅新增精简元数据，410条数据仍是后续
依赖，未删除；官方数据、安装包、运行资产和缓存保留。

G3.0已在`96449b2`完成本地主线快进和合后静态复核，60个本地文档链接有效、
产品/gate不变；`codex/robotwin-g3-evidence`已删除。仅删除退出后的临时文档构造脚本，
清理账本保留其摘要；无原生测试数据需要删除。未推送、未创建PR。

G3.0工具goal已实际完成（约20分钟），G3.1工具goal已激活。新基点`187a08a`、
分支`codex/robotwin-g3-offline-batch1`；[G3.1冻结计划](validation/robotwin-g3-offline-batch1-plan.json)
记录精确10组合、20条现存数据、900秒离线处理及零原生预算。当前仅启动goal，尚未
读取数组、更新gate或宣称本批准入完成。

### G3.1 — 首批10组合离线准入（已完成）

复用stack_blocks_two、beat_block_hammer、blocks_ranking_rgb、blocks_ranking_size、
click_alarmclock各clean/randomized的20条轨迹，每项按2/10部分准入，保留原诊断2/2
及全部失败记录。20个文件各核验一次SHA；16条补齐dense补零及末帧终止检查，4条
stack轨迹复用已有完整审计。原生/准备/下载/HDF5导出均0。新增明确离线准入说明，
不把现行比较目标10称为历史正式运行。过期stack clean gate引用已替换为后续有效
2条证据，未改原始报告。

独立审查确认gate只改10项（更新9、新增1），其他164行保持；完整回归首次因工作树
缺少.venv入口有13项未通过，临时复用现有环境后两个受影响模块14项全通过；合并
去重结果4011通过、12跳过，未重复整个回归。详见
[G3.1记录](validation/validation-robotwin-g3-offline-batch1.json)。

G3.1实现`adf5ede`已快进main并部署，页面逐项选择10个组合均显示原诊断2/2、本次
2/10部分准入及未新增原生运行；316项目录中174项可用，RoboTwin官方原生脚本为
61组合。8个生成作业、8个数据集、56条运行记录重启前后完全一致，未提交新计划。
本次仅一次部署后台目录检查，没有重复刷新；产品不含前端源码变更。

两个可明确归属的测试目录及临时环境入口已逐文件清理：删除46020个文件、873个
软链接，文件内容84036923字节；这是文件内容计数，不冒充文件系统物理回收量。
20条有效canonical、官方源/资产和安装下载缓存保留。中断的另一轮测试未保存
独占basetemp、无匹配PID锁，不能准确归属，未按时间猜测删除。清理账本已保存。
主线合后复核通过，完成分支已实际删除；未推送、未创建PR。G3.2将在本goal工具
实际完成后激活，复用本轮工具和原20条证据，零原生预算，不重复本批验证。

### G3.2 — 第二批10组合离线准入（已启动）

G3.1工具goal已实际完成，用时约39分钟，主线收尾`af97037`，完成分支已删除。
G3.2工具goal已激活，分支`codex/robotwin-g3-offline-batch2`。精确范围为click_bell、
grab_roller、handover_block、handover_mic各clean/randomized，另含dump_bin_bigbin.clean
和hanging_mug.clean；20条现存轨迹、242431812字节，目标2保留、现行比较目标10。
[冻结计划](validation/robotwin-g3-offline-batch2-plan.json)绑定已审父计划和真实完成/启动回执。
继续零原生/prepare/下载/HDF5预算、900秒离线处理和512MiB新增输出上限；复用
已验证工具，只补实际缺项，不重读前批数组或在产品不变时重复全回归。当前只激活，
尚未开始本批payload核验或更新gate。

### G3.2 — 第二批10组合离线审核（已完成）

20条现存轨迹各完成一次当前SHA核验，仅补dense补零与末帧终止标志；全部通过。
复用匹配SHA的历史完整数组、原生时钟与训练reader证据，未新增原生、prepare、下载
或HDF5导出。32候选/20成功/12拒绝完整保留，其中8次UnStableError已按固定官方源码
定位为录制前初始化稳定性guard；失败候选与成功输出隔离，不改原execution_error标签。

10项原本均可用，本批更新为保留原诊断2/2、现行2/10部分准入说明，不计为新增10项。
产品代码不变，未重复全回归或前端构建；精确10项候选目录验证通过。
[本批记录](validation/validation-robotwin-g3-offline-batch2.json)保存独立报告、核验与失败依据。
仅新增必要小型证据文件，无新数组副本或待删除测试输出；canonical及安装缓存保留。

G3.2已以`88f9403`快进main；产品代码未变，服务无需重启，检测gate摘要变化后
重新加载。一次合后目录检查约231秒；部署前读取过期快照曾触发正常TTL刷新，此后
没有强制刷新或strict全目录探测。API与页面逐项核对10项2/10说明通过，既有8作业、
8数据集、56运行记录摘要不变；总可用174、RoboTwin原生脚本61保持。已删除完成分支，
未推送。只保留必要小型证据和20条canonical，无可删除的新测试副本；不重复全回归。

### G3.3 — 第三批10组合离线准入（已启动）

G3.2工具goal已实际完成，约14分23秒；主线收尾`9e7f76e`，完成分支删除。
G3.3工具goal已激活，分支`codex/robotwin-g3-offline-batch3`。范围为hanging_mug.randomized、
lift_pot/ move_can_pot/ move_pillbottle_pad/ open_laptop各clean/randomized、
move_stapler_pad.randomized，共20条、245365952字节。[冻结计划](validation/robotwin-g3-offline-batch3-plan.json)
保留原目标2、比较目标10和900秒/512MiB/零原生预算。只复用已验证工具并补真实缺项，
历史执行异常须保留原标签并核实来源和成功隔离，不能因有成功就直接放行。
复用上一批部署快照作基线，避免部署前读取过期目录触发额外全扫描；合后仍做实际
API/页面核验。当前仅激活，尚未核验本批数组或更新gate。

### G3.3 — 第三批10组合离线审核（已完成）

20条轨迹各核验一次当前SHA并补齐填充区零值及终止标志；前7项复用phase2，后3项
复用phase3及window3审计，不把历史读回称作本次新遍历。35候选/20成功/15拒绝均保留。
lift_pot.clean的AssertionError与官方Action空目标断言精确吻合，源码及manifest证明
失败候选未进入成功数据；动态grasp分支无完整栈，未声称新复现或修复上游。独立审核
确认此隔离证据满足普通recorder契约；原错误标签、seed、detail保持。

10项原本可用，本批仅更新为保留原2/2的现行2/10部分准入；产品不变，无新增原生、
prepare、下载、HDF5或数组副本，未重复全回归/构建。部署基线复用上批实际快照，
避免额外全目录刷新。详见[本批记录](validation/validation-robotwin-g3-offline-batch3.json)。

G3.3已以`10e8af3`快进main；产品不变，无需服务重启。仅一次合后后台目录加载，
约231秒，部署前未读取过期目录。API和页面逐项核对10项2/10说明通过；8作业、
8数据集、56运行记录摘要与前批一致；总可用174、RoboTwin原生脚本61保持。
20条保留数据的最终stat仍与一次字节核验时一致，没有重新读取数组。完成分支已删除，
未推送；只保留必要证据和canonical，未产生可删除的测试副本。验证页保留供下一批
合后复用，避免重复打开和预部署刷新。

### G3.4 — 第四批10组合离线准入（已启动）

G3.3工具goal已实际完成，约12分26秒，主线收尾`0db71f9`，完成分支已删除。
G3.4工具goal已激活，分支`codex/robotwin-g3-offline-batch4`。范围为open_microwave.clean、
pick_diverse_bottles/pick_dual_bottles/place_a2b_left/place_a2b_right各clean/randomized、
place_bread_basket.clean，共20条、231218372字节。[冻结计划](validation/robotwin-g3-offline-batch4-plan.json)
沿用原目标2/比较10、900秒/512MiB/零原生预算；保留全部原始失败、按任务复用
匹配历史审计。当前仅激活，未开始本批数组核验或gate更新。IAB验证页tab7保留，
下批只在合后复用刷新；部署前以已保存快照为基线，不触发额外全目录扫描。

### G3.4 — 第四批10组合离线审核（已完成）

20条轨迹各完成一次当前SHA核验，并补齐填充区零值和终止标志；全部通过。
10项均复用实际匹配的phase3审计和原生success证据，未重新运行原生或训练reader。
原28候选/20成功/8拒绝完整保留：2次空目标AssertionError、4次UnStableError、2次规划失败。
已核对官方源码guard和失败候选与成功输出的隔离；未声称复现未知失败分支或修复上游。
pick_dual_bottles旧角色映射研究仍保留条件限制，不声称独立完整谓词重建。

这10项原本可用，本批更新为保留原诊断2/2、现行2/10部分准入说明，新增可用0项。
产品不变，不重复全回归或构建；零原生、prepare、下载、HDF5和新数组副本。
只保留必要小型证据与canonical，无可删除的新测试数据；官方资产与安装缓存保留。
[本批记录](validation/validation-robotwin-g3-offline-batch4.json)绑定审计、原始失败和数量说明。
独立审核通过后已快进main，并完成实际目录与页面验证。

G3.4以`7e0550e`快进main，产品不变、服务未重启。一次合后后台目录加载约231秒，
部署前未读取过期目录；API与页面逐项核对10项2/10说明通过，已有8作业/8数据集/56运行
摘要不变，总可用174、RoboTwin原生脚本61保持。浏览器旧工具会话失效后重置并复用tab7，
未重新采集或核验数组。20条最终stat与单次SHA时一致。完成分支已删除，未推送；
无新测试副本可删除，必要证据、canonical、官方资产及安装缓存保留。

### G3.5 — 第五批10组合离线准入（已启动）

G3.4工具goal已实际完成，主线收尾`718b899`，完成分支删除。完整goal耗时15分25秒：
数据、独审、API/UI与最终stat均在900秒内完成，最终文档集成和完成回执多用25秒；
超时部分如实记录，没有继续原生或数据验证。下一批为部署和Git收尾预留更多时间。

G3.5已激活，分支`codex/robotwin-g3-offline-batch5`。精确范围为place_bread_basket.randomized、
place_bread_skillet/place_burger_fries/place_can_basket/place_cans_plasticbox各clean/randomized、
place_dual_shoes.clean，共20条、381867080字节。[冻结计划](validation/robotwin-g3-offline-batch5-plan.json)
保留原目标2/比较10及900秒/512MiB/零原生预算。继续复用匹配历史审计，只补真实缺项，
不重复前批数据或产品回归；当前仅激活，尚未核验本批数组或修改gate。合后复用IAB
tab7，部署前仍以保存快照为基线；工具会话失效时先重置并重绑原页，避免重复打开。

### G3.5 — 第五批10组合离线审核（已完成）

20条现存轨迹各完成一次当前SHA核验。前9项复用phase3，place_dual_shoes.clean复用
phase4 child-readback；后者明确验证旧padding，但未明确truncated全false，因此精确
补查18条padding和20条completion flags，全部通过，不重跑完整reader或原生。
原24候选/20成功/4拒绝完整保留；2次规划失败、1次初始化UnStableError、1次原生任务失败
均核对来源及成功输出隔离，未伪称具体失败几何原因或修复官方源码。

9项原可用，place_dual_shoes.clean此前缺少gate；候选门禁为9更新+1新增，其他165项不变。
10项均按现行2/10部分成功准入，保留原诊断2/2。产品不变、不重复全回归/构建；
零原生/prepare/下载/HDF5，无新增数组副本或待删测试数据，canonical与安装缓存保留。
[本批记录](validation/validation-robotwin-g3-offline-batch5.json)绑定证据，独立审核、合入及页面复核已通过。

G3.5以`cbb74a7`快进main；产品不变、服务未重启。一次合后后台目录加载约231秒，
实际API及页面逐项核对10项2/10说明通过，place_dual_shoes.clean新增可用。
总可用175、RoboTwin原生脚本组合62；已有8作业/8数据集/56运行摘要不变。
20条最终stat与一次SHA核验时一致，未重读数组。完成分支已删除，未推送；
只保留必要小型证据及canonical，无新增废弃测试数据，官方资产/安装缓存保留。

### G3.6 — 第六批10组合离线准入（已启动）

G3.5工具goal已实际完成，用时14分21秒，主线收尾`b810198`，完成分支已删除。
G3.6已激活于`codex/robotwin-g3-offline-batch6`。范围为place_dual_shoes.randomized、
place_empty_cup/place_fan/place_mouse_pad/place_object_basket各clean/randomized、
place_object_scale.clean，共20条、262816205字节。[冻结计划](validation/robotwin-g3-offline-batch6-plan.json)
绑定真实完成回执和部署快照，沿用原目标2/比较10及900秒/512MiB/零原生预算。
按实际历史覆盖补缺；不能把旧terminated说明当作truncated全false证明。继续复用
已验证工具，产品不变不重复全测，为目录加载和Git收尾留足时间。当前仅激活，
未开始本批数组核验或修改gate；验证页tab7保留，下一批仅合后刷新。

### G3.6 — 第六批10组合离线审核（已完成）

20条现存轨迹各完成一次当前SHA核验，仅补completion flags，全部通过；历史前6项
phase4、后4项phase5已明确逐条prefix/padding及clock检查，可复用，未重新遍历reader。
29候选/20成功/9拒绝完整保留：任务失败4、规划失败3、空目标AssertionError1、
初始化UnStableError1。核对官方guard、静态可达链及成功输出隔离；未声称唯一失败
分支、具体几何原因或修复上游源码。

10项此前均未准入，候选gate新增10项、其余175项不变；均保留原诊断2/2，现行按2/10
部分成功准入。产品不变、不重复全回归/构建，零原生/prepare/下载/HDF5；无新数组
副本或待删测试数据，canonical/官方资产/安装缓存保留。
[本批记录](validation/validation-robotwin-g3-offline-batch6.json)绑定证据，独立审核、合入及页面复核均通过。

G3.6以`bf967d8`快进main，产品不变、未重启服务。一次合后后台目录加载231秒，
实际API和页面逐项核对10项2/10说明及可选状态通过；总可用185、RoboTwin原生脚本72。
已有8作业/8数据集/56运行摘要不变，20条最终stat与一次SHA核验时一致，无重读。
完成分支已删除，未推送；本批无废弃数组或需删除的临时数据，只保留必要小型证据、
canonical、官方资产及安装缓存。最终完成回执在下一目标激活时绑定。

### G3.7 — 第七批10组合离线准入（已启动）

G3.6工具goal已实际完成，用时10分46秒，主线收尾`ee03035`，完成分支已删除。
G3.7已激活于`codex/robotwin-g3-offline-batch7`。精确范围为place_object_scale.randomized、
place_object_stand.randomized、place_phone_stand/place_shoe/press_stapler各clean/randomized、
put_bottles_dustbin.clean、put_object_cabinet.clean，共20条、283315137字节。
[冻结计划](validation/robotwin-g3-offline-batch7-plan.json)绑定真实前批完成回执和部署快照，
沿用原目标2/比较10及900秒/512MiB/零原生预算；只补真实历史缺项，不重复全测或原生。
当前仅激活，尚未核验本批数组或修改gate；tab7保留，只在合后API就绪时刷新。

### G3.7 — 第七批10组合离线审核（已收尾，1项待诊断）

20条现存轨迹各完成一次当前SHA及completion flags核验，全部通过；前3项复用phase5、
后7项复用phase6明确的prefix/padding/clock与reader证据，不重复原生、完整数组或导出。
原31候选/20成功/11拒绝原样保留：任务失败3、规划失败5、初始化UnStableError1、
空目标AssertionError1、IndexError1。固定官方SAPIEN/aloha-agilex/cuRobo身份匹配。

本批完整审查10项，其中9项已按2/10部分成功准入，保留原诊断2/2；
`put_bottles_dustbin.clean`按冻结停止规则暂缓。其历史IndexError无traceback，
实际失败行仍未知；旧成功数据隔离及逐帧任务check_success重算不能替代异常归因。
保留该项两条成功数据与全部原记录，另列独立有界traceback诊断待办；需先审定
诊断范围和预算，不追加G3.7原生、不转移或占用G3.12随机配置预算。

gate新增9项、其余185项不变，该暂缓项继续不可用。产品不变，不重复全测/构建。
无新增数组，已删除退出的一次性报告组装脚本，保留必要证据、canonical和安装缓存。
[本批记录](validation/validation-robotwin-g3-offline-batch7.json)绑定10项审核、9项准入与1项待诊断证据；
独立审核、主线集成及实际API/UI复核完成后收尾。

G3.7在900秒边界保存进度：`54b65e2`已快进main且合后元数据检查通过，
API观察脚本误用内部字段，改用公开validation_*字段时缓存已过期并自动刷新。
最新已见9项中的抽样2/10可用及bottles.clean不可用，但完整部署/UI与用户记录不变证明
尚未收尾，不能称goal完成。保留`codex/robotwin-g3-offline-batch7`，不进入G3.8，
不重复payload或原生；待明确追加有限收尾时间后复用在途目录结果完成剩余核验。

用户已批准追加最多360秒，仅完成G3.7收尾。续跑确认产品与gate未变，
20条最终stat一致，无payload重读；实际API/UI已核对9项2/10可选，bottles.clean
仍待就绪。总可用194、RoboTwin原生脚本81，已有8作业/8数据集/56运行摘要不变。
API使用公开validation_*字段并立即保存就绪快照，不重跑原生或完整回归。
清理一次性脚本6537字节，保留canonical、暂缓项诊断输入、官方资产和安装缓存。
此结果为10项审核、9项准入、1项依规则停止，未宣称bottles.clean异常已解决。

收尾记录`225f2af`已快进main并确认代码树一致，完成分支已删除，未推送。
新增时间窗口内未新增原生候选、未重读轨迹数组，所有待办与清理证据均已保存。

### G3.8 — 第八批10组合离线准入（已启动）

G3.7最终主线`339a920`，实际API/UI、现有记录、最终stat、分支删除均已完成。
工具goal计时17分49秒；用户追加收尾窗口360秒，最终集成记账/完成回执在362秒，
多出的2秒如实记录在最终集成回执，未继续数据验证。bottles.clean仍暂缓，保留原
两条轨迹，独立有界traceback诊断待审；不并入G3.8或G3.12预算。

已按原审定顺序激活G3.8，分支`codex/robotwin-g3-offline-batch8`：rotate_qrcode两配置、
scan_object.clean、stack_blocks_three/stack_bowls_three/stack_bowls_two各两配置、
stamp_seal.clean，共20条、414096646字节。
[冻结计划](validation/robotwin-g3-offline-batch8-plan.json)绑定前批真实完成/集成/API回执。
沿用独立900秒/512MiB/零原生预算，当前仅激活，尚未读取本批payload或修改gate。
本批提前留至少120秒Git收尾，实际API使用公开validation_*字段，就绪快照立即保存
并检查UI；工具步骤按退出码串行判断，任一核验失败不得直接标记goal完成。

### G3.8 — 第八批离线准入核验完成，待部署收尾

20条canonical各一次当前SHA通过；复用phase7×3、phase8×5、phase9×2的完整历史证据，
completion flags等无缺项，不重读数组。原29候选/20成功/9拒绝保留，无执行异常；
十组合按原2/2、现行2/10部分成功准入，gate新增10项、其余194项不变。
产品未改，不重复全回归/构建；原生/prepare/reset/下载/HDF5均0。保留官方资产、
安装缓存及必要证据，无一次性大型产物。bottles.clean继续暂缓，未挪用预算。
[本批记录](validation/validation-robotwin-g3-offline-batch8.json)记录实际范围，独审与部署收尾后才完成goal。

G3.8 已收尾：初次追加180秒后API/UI已通过，最终Git命令因超时保护未执行；
用户随后明确追加至完成，现仅复用原证据完成文档、Git与清理，未新增候选或重读轨迹。
实际目录316项、204项可用，RoboTwin原生脚本91项；十项页面均显示原2/2、当前2/10部分准入。
已有8作业/8数据集/56运行摘要不变，bottles.clean继续不可用。主线合后、最终stat与
独审均通过，完成分支已安全删除，未推送。下一批G3.9尚未执行，沿用已审核计划。

### G3.9 — 第九批3组合离线准入（已启动）

G3.8工具goal已实际完成，主线收尾`510845e`、已删除完成分支；十组合均按2/10部分准入，
bottles.clean继续暂缓。G3.9按既定计划激活：stamp_seal.randomized及turn_switch两配置，
共6条canonical、47955386字节，原目标2/现行比较10，900秒/512MiB/零原生候选。
[冻结计划](validation/robotwin-g3-offline-batch9-plan.json)绑定前批真实完成与部署证据。
当前仅激活，无本批payload读取或gate变更；复用工具时先去掉10项/20条硬编码，
尽早启动部署检查，提前备好文档Git收尾，就绪后立即检查UI，避免缓存过期重复扫描。

### G3.9 — 三组合证据核验完成，待部署收尾

6条canonical各一次当前SHA通过，复用phase9明确的flags/dense/padding/clock与reader证据，
无缺项补读。原9候选/6成功/3拒绝保持，规划失败2、任务失败1，无执行异常。
三组合均按原2/2、现行2/10部分准入，gate新增3项、其余204项不变，bottles.clean继续暂缓。
Stamp缺少目标/夹爪cache、switch缺少独立关节状态与限位，保留原生成功证据，
不把可观察运动写成完整predicate重算。产品与官方身份未改，无新原生、下载或导出。
[本批记录](validation/validation-robotwin-g3-offline-batch9.json)绑定实际范围，独审及部署完成后收尾。

G3.9 已收尾：独审、main合后、API/UI与最终stat通过。三个组合均显示原2/2、现行2/10，
总可用207项、RoboTwin原生脚本94项；已有8作业/8数据集/56运行摘要不变。
本轮只一次目录刷新，未新增原生或重复数组读回；删除退出的一次性观察脚本，
保留6条准入数据及官方资产/安装缓存。完成分支已删除、未推送，后续G3.10按已审计划推进。

### G3.10 — 既有正式20条批次留存核对（已启动）

G3.9已在900秒内完成，工具用时14分12秒，主线`1030c04`，完成分支已删除。
本轮目录原观察器300秒到期时原worker仍运行，后续同一扫描完成并立即通过API/UI；
实际部署启动晚于5分钟计划目标，时间偏差及进程证据已保留，未隐瞒为按时启动。
G3.10按已审核范围激活12组合、240条canonical、2664549752字节，保留原formal20。
[冻结计划](validation/robotwin-g3-formal20-retention-plan.json)绑定前批真实完成及部署证据。
当前仅激活，未读取本批payload；核对24项原审计适用性和当前字节，完整历史覆盖不重跑。
原gate有效则不重写；无相关变更不重复全目录扫描，900秒/512MiB新增输出/零原生预算。

### G3.10 — 正式20条留存核对完成，待集成收尾

12组合240条canonical当前SHA各核对一次，2664549752字节全部匹配；24份原审计适用，
flags/dense/padding/clock及reader无缺项，不重复数组解包。原20目标、三类worker和
adjust2/semantic-role2/generic8执行身份完整保留，原312候选/240成功/72拒绝不改写。
拒绝包含58初始化UnStableError、4明确None-target guard和10普通失败，来源与成功隔离
已审核，未宣称重新复现具体动态分支。无新生成、无gate变更、无原生/下载/导出。
复用已部署API对本批12项的可用性证据与当前身份核对；旧UI回执仅作未变控件回归，
不冒称本批12项逐项UI新测试。无临时大型数据可删，保留全部有效准入输入及安装缓存。
[本批记录](validation/validation-robotwin-g3-formal20-retention.json)保存精确范围和证据边界。

G3.10 已完成：独审、主线合后、旧部署证据适用性及240文件最终stat通过，
207项gate字节完全不变，正式20/20保留；未新增API全目录扫描或逐项UI测试。
本轮没有无用数组副本或原生输出，逐文件清单明确保留240条当前有效准入数据。
完成分支已删除，未推送；工具最终完成回执和main提交记录作为G3.11的前置证据。

### G3.11 — 两项历史部分成功证据核对（已启动）

G3.10已完成，用时11分28秒，主线收尾`6313674`，完成分支已删除。
G3.11按已审范围激活dump_bin_bigbin.randomized和scan_object.randomized，各1条旧成功，
共35822569字节，原目标2/原状态保留，现行比较10；900秒/512MiB新增输出/零原生候选。
[冻结计划](validation/robotwin-g3-partial-reconciliation-plan.json)绑定前批真实完成与当前部署证据。
先审官方契约、历史完整性、训练/所需导出及失败来源；scan缺少功能变换/夹爪cache
不得冒称完整predicate重算。原native成功与历史审计若满足契约才准入1/10；必需证据
仍缺则保持关闭并冻结有限后续，数量不足的新规则不豁免质量。当前仅激活，未读payload。

### G3.11 — 两项真实缺项补齐，待部署收尾

原16候选/2成功/14拒绝、failed/partial与1/2未达目标均保留。7初始化稳定性异常、
5任务失败、2规划失败已有来源与成功隔离证明。生产reader实际遍历dump270+scan166条，
每canonical仅一次SHA/read_episode；dump缺失的完整数组、RGB、dense/padding/clock/flags
从该次读取补齐，scan保留历史canonical审计，仅补实际reader。未新导出或原生运行。
官方契约决定：普通provider的原native成功与完整数据/reader证据足够；scan缺失功能变换
和夹爪cache不能独立重算，未使用actor运动替代，也未自创额外官方要求。独审通过，
两项按1/10部分准入，gate新增2项、其余207项不变，bottles.clean继续暂缓。
[本批记录](validation/validation-robotwin-g3-partial-reconciliation.json)保存契约、真实补检和原状态。
用户已明确仅本次现有API/UI、清理和Git收尾追加至完成，不再读取轨迹或新增候选。

G3.11 已完成：部署API及两项真实页面复核通过，总可用209项、RoboTwin原生脚本96项；
页面保留原1/2、failed与现行1/10部分准入说明，8作业/8数据集/56运行摘要不变。
本轮原900秒已超出，按用户“本次收尾追加至完成”完成API/UI、清理和Git，未追加候选或重读轨迹。
删除已退出的一次性部署观察脚本，保留直接作为证据的gap-checker及两条canonical；
官方资产、安装缓存和必要故障输入保留。完成分支已安全删除，未推送；下一目标G3.12
沿用已审两项randomized异常有限诊断，bottles.clean仍暂缓且不转入该预算。

### G3.12 — 两项 randomized 异常有限诊断（已激活，未执行）

G3.11已完成并合入main `c355868`，工具用时24分1秒（含用户授权收尾追加）；
两项1/10部分准入及部署API/UI通过，完成分支已清理。G3.12按已审计划激活
open_microwave.randomized、put_bottles_dustbin.randomized，
[冻结计划](validation/robotwin-g3-rejection-traceback-plan.json)绑定前批真实完成和部署证据。
当前仅核对原报告/manifest摘要及两条canonical文件大小，无payload读取或原生诊断。
下一步先核对任务source/runtime/config/asset身份和只读栈取证方式；每项准备≤30秒，
准备、至多2次seed执行及清理合计≤210秒，全部至多4诊断、新产物≤128MiB。
准备中的setup/reset也计候选，首seed3844042475，仅未复现或栈不完整时才1930590470；
取得完整可行动栈即停，诊断数据不准入。原因和成功数据影响闭合后才审旧成功1/10；
需源码/采集/协议修复则另立变更及重验范围。bottles.clean仍暂缓且不转入预算。

### G3.12 — 代表异常定位、旧成功补检完成，待部署收尾

原日志各有一次未终结progress，保守按历史可能7/5次，故各仅新增1次首seed诊断，
累计上界8/6不超原计划。两项分别44.09/42.59秒退出：微波炉fallback contact1空目标
触发官方Action断言；瓶子任务在plan_success=false、left_action空列表时于第116行越界。
完整栈与失败缓冲计数已保存，未修改官方源码、未发布诊断轨迹；不外推其他seed动态根因。
原成功各1条按4项/2项真实缺项补检，1263转换、125619668字节，每payload一次SHA/reader。
两项拟按原failed/partial1/2、当前1/10准入，209项不变；瓶子clean继续暂缓。
后端说明增加独立诊断计数，避免误称未新增原生运行，不将诊断计入成功数量。
完整回归4005通过/12跳过；缺工作树Python入口导致的6失败7错误，在临时复用现有环境后
补跑两个受影响模块14项全部通过，入口已移除；未重复其余测试。
[本批记录](validation/validation-robotwin-g3-rejection-traceback.json)保留首轮失败及补跑、独审证据。

G3.12 已完成：main合后、真实API/UI均通过；总可用211项、RoboTwin原生脚本98项。
两项页面保留原failed/1of2、现行1/10，明确另做1次原生诊断且诊断不计成功；
8作业/8数据集/56运行摘要不变。无额外原生候选或重复轨迹读回。
已清理本轮两处pytest临时目录约84MB和退出的部署观察脚本，移除临时环境链接；
保留两条准入canonical、精简诊断证据与逐文件清理清单、官方资产及安装缓存。
完成分支安全删除，未推送；G3.13按已审零成功cabinet范围继续，bottles.clean仍暂缓。

### G3.13 — cabinet randomized 零成功有限调查（已激活，未执行）

G3.12已完成，工具用时40分44秒，主线`b0ec2e5`；两项1/10准入后RoboTwin原生可用98项。
G3.13仅处理put_object_cabinet.randomized，
[冻结计划](validation/robotwin-g3-cabinet-investigation-plan.json)绑定前批实际完成、部署结果和原失败证据。
原账本及progress均0–7，无未终结progress，8次规划失败、0成功、manifest为REJECTED且无数组。
本轮先核对官方身份再在总240秒/8次内调查：准备≤30秒、诊断≤2次、正式≤6次、无额外warmup；
两次相同未解释阶段失败即停，需修改源码或协议则另立范围，零成功保持关闭。
正式seed已由原master42、indices8–13预先冻结，只有诊断闭合才可执行；当前原生/数据读取均0。
G3.12部署观察曾误读不公开字段，已用保存的ready公开API结果完成复核，未重扫；下一批沿用公开字段。

### G3.13 — 两次诊断完成，柜子随机配置继续暂缓

本轮原生准备一次2.448秒，两次固定seed均复现motion_plan_failed；含进程退出和清理
共65.130秒，低于240秒。原8次+新2次共10次已知候选，原准备次数/耗时仍未知；
正式候选0、成功0，未用6次不追加或转移，原REJECTED/target2不改。
两次首次失败均为右臂带约束的抓取接近：首seed在抓柜子，第2seed在抓物体。
cuRobo返回INVALID_PARTIAL_POSE_COST_METRIC、valid_query=false，尚未进入轨迹求解；
更早发生的batch形状异常被官方代码捕获，不能冒充最终首次plan_success=false的原因。
实际姿态误差及兼容修复尚未证明，不改官方脚本、采集或成功条件，不以换seed掩盖问题。
[本批证据](validation/validation-robotwin-g3-cabinet-investigation.json)及
[后续官方兼容性范围](validation/robotwin-g3-cabinet-official-compatibility-followup.json)已记录；
后续范围原生预算为0，先做G3.14精确100组合收尾，再冻结真正必要的独立修复/重验。
产品、gate及前端未变，因此不重复全量测试、build或API/UI；继续引用G3.12的98项RoboTwin
可用记录。bottles.clean仍独立暂缓，不能宣称RoboTwin全部交付或提前进入ManiSkill。

G3.13有限调查已收尾；独审、预算、失败定位及保留证据通过。零成功继续关闭，
本轮不宣称功能准入；主线合入、合后检查与分支删除结果见本批报告所指Git收尾记录。

### G3.14 — 官方100组合范围对账（历史激活记录）

G3.13已完成并合入main `f616a7b`，工具用时25分49秒；两次原生诊断共65.130秒，
柜子随机配置仍0成功关闭，完成分支已删除。G3.14按既定scope_closeout激活，
[冻结计划](validation/robotwin-g3-scope-closeout-plan.json)绑定实际完成、合入和保留证据。
本目标原生/准备/大数组读取/导出预算均0，只做一次100组合小元数据对账。预期98可用、
2暂缓及410原成功的归属必须逐项证实，不能把预期当结论；旧目标、状态和有效数据保留。
完成对账后优先冻结两项真正必要的独立补救范围，不宣称RoboTwin全部交付，不提前启动ManiSkill。
激活时尚未建立对账矩阵或执行新的验证；完成结果见下节。

### G3.14 — 官方100组合对账完成，仍有两项暂缓

已逐项核对50任务×clean/randomized共100组合，当前98项可用：12项保留20/20正式结果、
82项2/10部分准入、4项1/10部分准入。410条原成功中408条为准入证据，bottles.clean
另2条因拒绝异常来源未闭合而保留暂缓；cabinet.randomized为0成功。身份含96普通、
2adjust_bottle、2semantic_roles provider，均与固定官方源及既有部署记录一致。
100行[完整对账记录](validation/validation-robotwin-g3-scope-closeout.json)绑定原报告/worker、
当前gate、完整审计、训练reader、保留/清理与部署证据。5305391567字节为历史canonical
记录总量，本轮未读取、hash或stat数组；旧中间副本清理和四条partial raw副本均明确区分。
未新增原生/准备/导出，未改产品或gate，不重复pytest/build/API/UI；既有部署观察有明确时间，
不冒充新实时探测。精简证据均需保留，无多余测试产物可删除。
[两项后续范围](validation/robotwin-g3-remaining-remediation-plan.json)已冻结且当前原生预算为0：
先核对柜子的官方依赖/姿态约束兼容性，再独立处理bottles.clean原失败seed的异常来源。
对账完成不表示RoboTwin全部交付；不提前进入ManiSkill，不挪用剩余候选或其他benchmark预算。

G3.14范围对账已收尾，独审通过；主线合入、合后检查和完成分支删除见本批报告的Git收据。
随后进入G3.15官方兼容性核对，仍为零原生预算；两项暂缓状态不变。

### G3.15 — 柜子任务官方兼容性核对（历史激活记录）

G3.14已完成并合入main `768e1f7`，用时19分8秒，完成分支已删除。官方100组合已对账，
98可用/2暂缓、410原成功/408准入的计数均有证据；本轮没有新增原生或数组操作。
G3.15依[冻结计划](validation/robotwin-g3-cabinet-compatibility-plan.json)核对柜子随机配置的
官方依赖、cuRobo姿态约束及版本兼容路径，复用两次诊断，不把直接拒绝原因等同已证明的坐标系错误。
本目标原生、准备、数组操作、安装升级、源代码及准入修改均为0；有官方支持的修正才提出
可评审的实施与独立重验方案，无明确路径则保留准确阻塞，不自创专家或放宽约束。
激活时仅冻结范围，尚未开始兼容性检索；后续结果见下节。bottles.clean独立暂缓。

### G3.15 — 官方兼容性核对完成，柜子随机配置继续暂缓

[核对记录](validation/validation-robotwin-g3-cabinet-compatibility.json)确认：cuRobo v0.7.8
符合固定官方安装脚本；当前 Python3.11/PyTorch2.7.1 与官方 Python3.10/PyTorch2.4.1
基线不同，平台原有文档已注明差异，但不能据此认定失败由版本导致。18项固定源码比对通过，
ALOHA生成配置仅有官方路径替换；未发现本地改写目标或约束的证据。

两次既有右臂约束抓取均被姿态代价校验拒绝；实际FK、投影与误差数值仍未采样。
官方仓库的手机base4问题与其中一个资产相关，但PR542仍未合入，且不能解释另一次柜门抓取失败。
本次有界检索未找到可直接适用的官方修复，不把搜索未命中当作官方不支持。
[最小后续方案](validation/robotwin-g3-cabinet-next-evidence-plan.json)保留官方环境对齐和
一次固定seed、只观测既有计算值的诊断选项；均需独立冻结身份与预算，本轮没有执行。

本轮原生、准备、数组、安装、代码及准入变更均为0，未重复pytest/build/API/UI；
98/100组合准入、2项暂缓不变。独审、Git合入及清理以本批收据为准。
按既定顺序下一步处理G3.16 bottles.clean独立异常来源；不重跑已有成功，不提前启动ManiSkill。

### G3.16 — bottles.clean异常来源核对（历史激活记录）

G3.15已完成，主线为`ed52b5a`，用时20分13秒，完成分支已删除；柜子随机配置继续暂缓。
G3.16按[冻结计划](validation/robotwin-g3-bottles-clean-investigation-plan.json)独立核对
bottles.clean原始candidate0的IndexError；保留已有2条成功，不借用randomized原因。
先复用小型证据并审核诊断身份，审核前原生/准备/数组操作均为0。确实需要诊断时，
本目标独立上限为1次准备60秒、固定失败seed1次120秒、合计180秒；不重试、不转预算。
只有异常来源与两条成功的质量隔离闭合，才按2/10部分成功准入；否则保留精确阻塞。
激活时仅完成范围冻结，尚未实施诊断、准入或再次读取轨迹；以下为实际执行结果。

### G3.16 — 有界诊断完成，bottles.clean继续暂缓

[本轮记录](validation/validation-robotwin-g3-bottles-clean-investigation.json)保存了唯一一次固定失败seed诊断。
准备2.57秒，候选及退出48.37秒，总计50.94秒，进程组已退出；没有导出训练数据或重读既有轨迹。
官方抓取流程本次在`put_bottles_dustbin.py:115 → _base_task.py:1278 → action.py:76`
因空目标抛出`AssertionError`，未复现原始`IndexError`，不能据此宣称历史异常已归因或修复。
现场`left_action`是上一轮残留值；原始断言运行模式未记录，两者均不作为根因推断。

独审确认原有2条成功数据质量及隔离证据充分，不需要补读数组；但本目标冻结的失败归因条件尚未闭合，
因此继续暂缓准入并保留这2条数据。100个组合仍为98项准入、2项暂缓，408条准入成功数不变。
本轮一次准备/一次候选额度已消耗，不再重试或补数量。若以后取得明确的原始异常/启动证据，
仅核对该证据；后续原生调查必须另有能解决具体缺项的冻结方案，不能把新异常冒充历史复现。

源码、运行依赖、provider/capture/protocol和准入表均未改变，故未重复pytest/build/API/UI。
仅保留精简诊断及审查证据，没有新增可丢弃轨迹；官方资产、安装缓存与两条成功数据保留。
后续柜子实际姿态误差采样按既有独立方案处理，不转移本轮额度；ManiSkill仍未开始。
本节表示有界调查完成，不表示该recipe已交付或RoboTwin全部完成。

### G3.17 — 用户指定的两项各一次重跑完成，均未通过

用户明确要求“两项各重跑一次，没问题就准入”，据此采用[本次范围](validation/robotwin-g3-two-held-reruns-plan.json)，
替代此前“必须先还原历史异常才能评估新成功”的前提。使用现有正常官方生成路径，各1个候选，
请求seed42、candidate0实际seed3844042475；成功后本可按1/10独立审核准入。

[实测结果](validation/validation-robotwin-g3-two-held-reruns.json)：bottles.clean在50.66秒内以
`IndexError: list index out of range`失败；cabinet.randomized在27.43秒内以`motion_plan_failed`失败。
两项均1次准备、1个候选、0条成功，无追加重试；外层与原生进程组均已退出。
98/100组合准入、408条已准入成功数不变，两项继续暂缓；原有bottles.clean的2条成功数据保留。
本次没有成功输出或数组读取，未改官方任务/依赖/provider/capture/准入表，未重复pytest/build/API/UI。
保留约几十KB的必要运行记录及脚本，无新增废弃轨迹；不把同类错误信息当作精确根因证明。
后续修复需基于官方支持边界；本次各一次的授权已执行完，不自动追加候选或启动ManiSkill。

### G3.18 — 柜子约束拒绝的实际数值已取得，修复尚未完成

依[本轮冻结范围](validation/robotwin-g3-cabinet-pose-evidence-plan.json)，仅对固定seed3844042475
做1次准备、1个观察候选；准备2.54秒，候选及退出25.97秒，总计28.52秒。
[实测记录](validation/validation-robotwin-g3-cabinet-pose-evidence.json)捕获官方
`update_pose_cost_metric:2235`首次返回False：右臂抓柜门时的四元数距离为0.26225367，
超过0.05阈值。该指标是单位四元数的`sin(θ/2)`，对应姿态差约30.41°，阈值约5.73°。
原始start/goal/projected姿态、当前关节位置、解析后的投影开关和111000约束均已保存。

相邻预抓取与抓取动作的目标姿态相同，规划器按当前关节状态算出的起始姿态却未对齐。
这确定了本次拒绝的数值原因；没有记录预抓取规划终点关节状态和实际跟踪过程，
因此仍不能认定是跟踪、坐标/模型还是版本导致，也不能据此改动官方约束。
原callback与内存采集保留，仅复制已有小张量，无额外FK、旧轨迹读取或训练导出。
进程组已退出、44项小文件身份未变；准入仍98/100，两项继续暂缓。
本轮未改产品或准入表，故不重复pytest/build/API/UI；必要小型证据保留，没有废弃轨迹。

下一目标G3.19以官方依赖基线为依据，先复用缓存并核对独立环境的精确安装规格；
基线就绪后才按新的冻结身份和预算做同seed对照，保留现有运行时。版本对齐目前只是
待验证的比较方案，不是已证明的修复。本轮不追加候选、不转移旧预算、不启动ManiSkill。

### G3.19 — RoboTwin阶段交接，98项准入、2项延期停用

按用户最新持续推进要求，[阶段收尾记录](validation/validation-robotwin-g3-stage-handoff.json)
复用既有100组合对账及最新两次重跑/姿态取证。当前准入表中12项保留20条正式结果、
82项各2条部分成功、4项各1条部分成功，共98项/408条；剩余bottles.clean与
cabinet.randomized以精确故障、保留证据和重开条件延期，不新增准入或伪称修复。
本轮未执行原生候选、旧数组操作或安装，未重复无变更的测试/API/UI；有效数据和缓存保留。
主线收尾后自动进入G4官方ManiSkill支持核对，53项评测过滤结果不作为官方任务上限。

### G4 — ManiSkill官方范围核对完成，进入实施

RoboTwin已按用户优先级带两项延期故障交接。G4固定v3.0.1并纠正53项上限误解：
默认注册74项，完整源码79声明/78ID；官方规划17组合、已发布策略26权重/11任务，
另有15任务/30控制的训练配方与16示范任务目录。全部逐项来源与限制见支持矩阵。
338/338本地Python文件匹配官方tag，官方data_generation目录6/6文件均已核对；
learning_from_demos.sh只有占位注释，没有额外合成器。权重本体未下载/加载，
未新增原生候选或旧轨迹读取，也未开放任何未验收组合。
历史13个官方规划准入记录与新待接入4个xArm6组合分开。G5.1先补xArm6共享入口并有界验证；
G5.2复用现有Panda/SO100数据，G6接官方策略和示范处理。仅在真实验收通过后更新准入表。

### G5.1 — xArm6官方接入完成首轮验证，三项准入、一项暂缓

[冻结计划](validation/maniskill-g51-xarm6-plan.json)只接固定v3.0.1官方四个xArm6规划入口，
独立provider记录七维原始关节角，保留十二维机器人状态；既有Panda/SO100身份不变。
[验收记录](validation/validation-maniskill-g51-xarm6.json)：PickCube 10/10候选成功，
PushCube 10/14成功，PlugCharger 1/20成功并按1/10部分准入；三项合计21条可用。
StackCube 2/20成功、18次数值异常，当前CLI质量规则拒绝准入，保留两条canonical数据。
官方dense奖励中的Panda公式对xArm6存在零分母风险，但缺失败栈，未将其伪称确定根因，
未修改官方任务/solver或自动追加候选。四项共64次候选、23条原生成功，无安装或下载。
18项focused通过；全回归4034通过、12跳过、2失败，修正旧测试机器人选择并把非Git
测试移到仓库外后，相关45项全通过；不冒称重复跑过全回归。重复worker副本按摘要核对
后删除，保留canonical成功、故障元数据与安装缓存。API/UI及Git收尾另留精简本地记录。
下一goal G5.2仅复用13项既有证据补齐当前准入说明，不为数量重新生成。

### G5.2 — 既有Panda/SO100证据已完成当前规则衔接

[元数据审计](validation/validation-maniskill-g52-evidence.json)复用13项身份一致的旧报告与完整canonical数据。
12个Panda组合保留原2/2诊断通过事实，明确按当前2/10部分准入；SO100原20/20通过记录不变。
原生成功、RGB变化、T+1/T及训练读取证据完整，本轮0原生候选、0轨迹数组读取、0新数据。
准入数量与可用性不变，仅补充准确说明；不将旧2条重命名为新10条正式验收。
ManiSkill官方规划现为17组合中16项准入、65条成功证据；xArm6 StackCube保留2条成功但
因其余候选的数值异常暂缓，未自动追加。下一阶段G6.1接入首个明确绑定的官方PPO权重。

### G6.1 — 首个官方PPO生成组合已通过10条验收

依[冻结计划](validation/maniskill-g61-ppo-plan.json)接入PickCube/Panda/pd_joint_delta_pos：
使用固定官方权重及未改动的官方Agent定义，原生state42输入、8维归一化动作、单环境GPU、
50步时限，独立记录RGB与T+1状态。权重/元数据/源码/资产和PhysX库均绑定摘要。
[本轮验收](validation/validation-maniskill-g61-ppo.json)11候选/10成功，165步与训练读取一致，
仅1次原生时限失败，无执行错误；没有训练或隐藏原生预热。此前16项规划准入不变。
全回归4054通过、12跳过；最后补充metadata身份后20项定向测试通过，前端构建通过。
明确披露官方发布commit与当前3.0.1差异，以及平台首次成功终止与官方50步评估不同；
本轮只声明当前固定运行时兼容成功。正式模型、官方源码缓存与canonical轨迹保留，
退出的测试及worker/publication副本按清单清理，API/UI和Git收尾另存精简本地记录。
实际API复核发现策略覆盖计数被展示白名单丢弃，已补齐；目录/缓存定向31项、最终完整回归4056项通过（12跳过）。该展示修复不改变运行身份，未追加原生候选。
下一批G6.1.1接入同任务另外两个官方已发布控制模式，复用公共组件并保持既有准入身份。

### G6.1.1 — PickCube两组官方末端PPO各通过10条验收

新增官方`pd_ee_delta_pos`、`pd_ee_delta_pose`两项，均为固定3.0.1/Panda/state/GPU单环境，分别11次候选得到10条成功；225与131步完整T+1/RGB/训练读取通过。
原始actor动作直接交给官方控制器，保留其旋转范数投影和GPU IK语义；没有平台二次投影、额外预热或训练。原有17项官方规划/PPO证据不变。
元数据来自固定HF revision并通过Gitblob核对，权重严格加载官方原网络；历史1024环境与本次单环境、首个成功即终止的差异均已记录。
针对性17项、完整回归4073项通过（12跳过）；临时测试目录及80个重复中间文件已清理，完整正式20条和官方缓存保留。
详见[冻结计划](validation/maniskill-g611-ppo-plan.json)及[验收记录](validation/validation-maniskill-g611-ppo.json)。下一批G6.1.2接入PushCube的三个官方已发布控制组合。

### G6.1.2 — PushCube三种官方PPO均达到10条目标

独立接入官方`pd_ee_delta_pos`、`pd_ee_delta_pose`、`pd_joint_delta_pos`，固定3.0.1/Panda/state35/GPU单环境，分别13、11、10次候选得到各10条成功；共312步完整轨迹及训练读取通过。4次拒绝均为官方50步时限，零执行错误，无额外预热、训练或追加候选。
三份权重和元数据均按固定HF revision核对，原始actor动作直接交给官方控制器；历史1024环境与当前单环境首次成功终止的差异已明确记录，原有19项官方准入身份不变。
针对性25项、完整回归4098项通过（12跳过），实际API/UI复核通过。正式30条和官方模型/安装缓存保留，120个重复中间文件约21.5MB及测试临时目录已清理。完整回归、API/UI和Git状态见[本轮验收](validation/validation-maniskill-g612-ppo.json)；参数见[冻结计划](validation/maniskill-g612-ppo-plan.json)。下一批G6.1.3接入PullCube三种官方已发布PPO控制组合，先核固定元数据与模型再冻结原生预算。

### G6.1.3 — PullCube三种官方PPO已通过准入检查

固定3.0.1/Panda/state35/GPU单环境，官方`pd_ee_delta_pos`在20次候选内得到8条完整成功，按8/10部分准入并记录缺口；`pd_ee_delta_pose`和`pd_joint_delta_pos`均10候选/10成功。共40候选、28成功、233步与训练读取一致，12次拒绝均为50步时限，无执行错误，也未为补数量追加。
独立绑定三份固定官方模型/元数据及PullCube源码，按其原生xy距离成功条件记录，保留原始actor动作与控制器语义；此前22项身份和证据不变。针对性17项、完整回归4115项通过（12跳过），实际API/UI确认8/10部分准入说明及其余两项可用。完整正式28条及官方缓存保留，112个重复中间文件约16.6MB和测试临时目录已清理。
测试、API/UI和Git结果见[本轮验收](validation/validation-maniskill-g613-ppo.json)，预算见[冻结计划](validation/maniskill-g613-ppo-plan.json)。下一批G6.1.4为PokeCube三种官方已发布PPO，需独立核对54维状态及官方`goal_pos`字段实际语义。

### G6.1.4 — PokeCube两种官方PPO准入，位置控制暂缓

固定3.0.1/Panda/state54/GPU单环境，`pd_ee_delta_pos` 20次候选/0条成功；`pd_ee_delta_pose` 16次候选/10条成功；`pd_joint_delta_pos` 10次候选/10条成功。共46候选、20条完整成功、401步及训练读取通过；拒绝均为官方50步时限，无执行错误、额外预热或追加候选。
保留官方`goal_pos=peg.pose.p`、peg head直接位置偏移及xy距离<0.05且机器人静止的原生成功条件；原始actor动作直接交给官方控制器。三组模型、metadata、源码和资产按固定版本核对，旧25项身份与证据未变。
针对性68项、完整回归4183项通过（12跳过）。完整正式20条与官方缓存保留，80个重复中间文件约26.7MB及测试临时目录已清理。实际API/UI确认末端姿态与关节控制各10/10可用，位置控制0/20停用；旧25项准入身份未变。功能已线性合入main，Git最终状态见验收记录所链本地收尾报告。
详见[冻结计划](validation/maniskill-g614-ppo-plan.json)与[本轮验收](validation/validation-maniskill-g614-ppo.json)。下一批G6.1.5为RollBall三种官方PPO，需要独立核对44维输入、80步官方时限和机器人根位姿。

### G6.1.5 — RollBall三种官方PPO准入，位置控制记录数量缺口

固定3.0.1/Panda/state44/GPU单环境，`pd_ee_delta_pos` 20次候选/1条成功；`pd_ee_delta_pose` 10次候选/10条成功；`pd_joint_delta_pos` 10次候选/10条成功。共40候选、21条完整成功、810步及训练读取通过；拒绝均为官方80步时限，无执行错误、额外预热或追加候选。
保留官方机器人根位姿初始化及reached_status奖励行为，成功仅按球与目标xy距离<0.1判定；原始actor动作直接交给官方控制器。三组模型、metadata、源码和资产按固定版本核对，旧27项身份与证据未变，Poke位置/RoboTwin两项/xArmStackCube不重跑。
针对性13项、完整回归4196项通过（12跳过）。完整正式21条与官方缓存保留，84个重复中间文件约39.5MB及测试临时目录已清理。实际API/UI确认位置控制1/10部分准入并标注缺口，末端姿态与关节控制各10/10可用；旧27项准入身份未变。功能已线性合入main，Git最终状态见验收记录所链本地收尾报告。
详见[冻结计划](validation/maniskill-g615-ppo-plan.json)与[本轮验收](validation/validation-maniskill-g615-ppo.json)。

### G6.1.6 — StackCube三种官方PPO准入，位置控制记录数量缺口

固定3.0.1/PandaWristCam/state48/GPU单环境，`pd_ee_delta_pos` 20次候选/4条成功；`pd_ee_delta_pose` 10次候选/10条成功；`pd_joint_delta_pos` 11次候选/10条成功。共41候选、24条完整成功、372步及训练读取通过；拒绝均为官方50步时限，无执行错误、额外预热或追加候选。
保留官方PandaWristCam/v3URDF、初始化与采样；成功由原生堆叠位置、静止和松手条件判定。原始actor动作直接交给官方控制器，两路RGB逐帧完整并分别核对质量。固定模型、metadata、源码与资产校验通过，历史默认机器人也已核实；旧30项身份与证据未变，延期项不重跑。
针对性17项、完整回归4213项通过（12跳过）。完整正式24条与官方缓存保留，96个重复中间文件约52.7MB及测试临时目录已清理。实际API/UI确认位置控制4/10部分准入并标注缺口，末端姿态与关节控制各10/10可用；旧30项准入身份未变。功能已线性合入main，Git最终状态见验收记录所链本地收尾报告。
详见[冻结计划](validation/maniskill-g616-ppo-plan.json)与[本轮验收](validation/validation-maniskill-g616-ppo.json)。

### G6.1.7 — LiftPegUpright官方PPO接入验收收尾完成

固定3.0.1/Panda/state32/GPU单环境，`pd_ee_delta_pose` 11次候选/10条成功；`pd_joint_delta_pos` 12次候选/10条成功。共23候选、20条完整成功、252步及训练读取通过；拒绝均为官方50步时限，无执行错误、额外预热或追加候选。
只接官方已发布的末端位姿、关节增量模型；保留Panda/v2URDF、原生二色peg与初始化，成功严格采用源码Euler XYZ索引2和高度条件，不按过时注释修改。原始actor动作直接交给官方控制器。固定模型、metadata、源码、资产与初始化依赖校验通过；旧33项身份与证据未变，延期项不重跑。当前单环境首次成功终止仅证明固定版本兼容，不代表历史1024环境指标。
针对性14项、完整回归4227项通过（12跳过）。完整正式20条与官方缓存保留，80个重复中间文件约17.4MB及测试临时目录已清理。实际API/UI已按本轮成功数量核对两组准入状态，旧33项准入身份未变。功能已线性合入main，Git最终状态见验收记录所链本地收尾报告。
详见[冻结计划](validation/maniskill-g617-ppo-plan.json)与[本轮验收](validation/validation-maniskill-g617-ppo.json)。下一项为PushT，独立核对PandaStick机器人及其控制/状态边界后冻结验收。

### G6.1.8 — PushT官方PPO接入验收收尾完成

固定3.0.1/PandaStick/state31/GPU单环境，`pd_ee_delta_pos` 20次候选/0条成功；`pd_ee_delta_pose` 15次候选/10条成功；`pd_joint_delta_pos` 10次候选/10条成功。共45候选、20条完整成功、663步及训练读取通过；拒绝均为官方100步时限，无执行错误、额外预热或追加候选。
只接官方已发布的三组模型；独立校验PandaStick七关节且无夹爪，保留原生白桌、T形几何与初始化；成功严格采用源码像素交集/目标面积≥0.90，不增加过时注释中的末端回位条件。原始actor动作直接交给官方控制器。固定模型、metadata、源码、资产与初始化依赖校验通过；旧35项身份与证据未变，延期项不重跑。当前单环境首次成功终止仅证明固定版本兼容，不代表历史1024环境指标。
针对性19项、完整回归4246项通过（12跳过）。完整正式20条与官方缓存保留，80个重复中间文件约4.9MB及测试临时目录已清理。实际API/UI已按本轮成功数量核对三组准入状态，旧35项准入身份未变。功能已线性合入main，Git最终状态见验收记录所链本地收尾报告。
详见[冻结计划](validation/maniskill-g618-ppo-plan.json)与[本轮验收](validation/validation-maniskill-g618-ppo.json)。下一项为TwoRobotPickCube，独立核对双PandaWristCam、官方动作展开和三相机边界后冻结验收。

### G6.1.9 — TwoRobotPickCube官方PPO接入验收收尾完成

固定3.0.1、双PandaWristCam、state66/action16/GPU单环境。官方唯一已发布的`pd_joint_delta_pos`完成10次候选、10条完整成功、358步及训练读取；无额外预热或追加候选。
真实双机器人列表贯穿配方与页面；动作交给未修改的官方FlattenActionSpaceWrapper，依原Dict顺序进入两组8维控制器。保留原初始化、双臂状态和三路128×128原生相机T+1；成功仍为物体距目标≤0.025且右臂静止，不增加左臂静止或抓取条件。历史版本与当前相机等差异见来源审查，只声明固定3.0.1兼容。旧37项准入身份和证据未变。
针对性47项、完整回归4291项通过（14跳过），前端构建通过。其中新增两项在完整回归中因既有LIBERO测试未恢复环境变量而跳过；同版本针对性测试已覆盖并通过，详见验收记录。保留10条正式轨迹和官方缓存，清理40个重复中间文件及测试临时目录。实际API发现展示schema拒绝双机器人列表，已补齐有界列表校验；补充相关测试125项、完整回归4310项通过。原生身份未变，保留本轮10条证据。实际API/UI已核对本轮准入数量、双机器人显示及按钮状态，旧37项准入身份未变。功能已线性合入main，Git最终状态见验收记录所链本地收尾报告。
详见[冻结计划](validation/maniskill-g619-ppo-plan.json)与[本轮验收](validation/validation-maniskill-g619-ppo.json)。下一项为TwoRobotStackCube，需独立核对其官方支持与任务语义。

### G6.1.10 — TwoRobotStackCube官方PPO接入验收收尾完成

固定3.0.1、双PandaWristCam、state76/action16/GPU单环境。官方唯一已发布的`pd_joint_delta_pos`完成10次候选、10条完整成功、164步及训练读取；无额外预热或追加候选。
真实双机器人列表贯穿配方与页面；动作交给未修改的官方FlattenActionSpaceWrapper，依原Dict顺序进入两组8维控制器。保留原初始化、双臂状态和三路128×128原生相机T+1；成功严格沿用A在B上（XY≤norm(halfXY)+.005，Z差.04±.005）、B距目标XY<.06、左不抓A且右不抓B；不增加静止条件。保留目标y=-.1与包括未使用抽样在内的全部官方随机调用。历史版本与当前相机等差异见来源审查，只声明固定3.0.1兼容。旧38项准入身份和证据未变。
针对性34项、完整回归4344项通过（14跳过），前端源码与服务端构建摘要未变，复用已验证构建。保留10条正式轨迹和官方缓存，清理40个重复中间文件及测试临时目录。实际API/UI已核对本轮准入数量、双机器人显示及按钮状态，旧38项准入身份未变。功能已线性合入main，Git最终状态见验收记录所链本地收尾报告。
详见[冻结计划](validation/maniskill-g6110-ppo-plan.json)与[本轮验收](validation/validation-maniskill-g6110-ppo.json)。下一项核对G4剩余官方发布组（候选AnymalC-Reach），先确认官方支持与原生接口，再冻结验证。

### G6.1.11 — AnymalC-Reach官方PPO接入验收收尾完成

固定ManiSkill3.0.1、anymal_c、state35/action12/GPU单环境与原生200步。唯一发布的`pd_joint_delta_pos`修复后完成10次候选、10条完整成功、606步及训练读取。首批20次均在提交动作前发生包装器属性访问错误；修复为读取unwrapped原始动作空间，保留原包装器step/reset。用户明确追加最多20次／300秒，本批仅使用10次，累计30次；未预热、未额外补跑、未新增下载。原始actor直接进入官方12关节控制器，保留浮动基座、非根link禁重力、站姿初始化、两次目标随机抽样和root挂载128×128原生相机T+1。成功严格使用距离<.35且未倒地（base接触力范数>1判倒地），不增减阈值或静止条件。
历史baab60e源码依赖固定为SAPIEN3.0.0.b1，当前安装版本为3.0.3；相关articulation-link线／角速度GPU切片源码不同，历史训练时的实际包状态未直接观测；当前官方35维state原样传入，不自行调换或声称历史数值、视觉和1024环境指标等价。原39项准入身份与证据未变。针对性42项、完整回归4386项通过（14跳过）；前端复用相同源码与构建。保留10条正式轨迹，已清理结束的测试fixture和40个重复中间文件。实际API/UI已核对本轮准入数量、原生AnymalC机器人显示及按钮状态，旧39项准入身份未变。功能已线性合入main，Git最终状态见验收记录所链本地收尾报告。
固定发布树26个PPO任务／控制组合均已实现并完成各自有界验证：24项准入、2项零成功暂缓；暂缓项未重跑，不把训练配方计作已发布专家。详见[冻结计划](validation/maniskill-g6111-ppo-fix-plan.json)和[本轮验收及总账](validation/validation-maniskill-g6111-ppo.json)。下一阶段G6.2为官方示范重放／转换，单列统计，先复用已有官方数据及16任务目录证据；不算作新增数据合成。


### G6.2.1：PokeCube 官方 joint-delta 示范重放（2026-10-31）

新增精确绑定 `PokeCube-v1 / panda / pd_joint_delta_pos / SOURCE_REPLAY`，独立源注册及 provider 保留原 238 项 gate、75 个 provider 身份、6 项 ManiSkill 重放及 40 项官方规划/PPO 身份。官方固定修订源的原始动作进入原生控制器，仅恢复一次完整初态；不转换控制器，不计为新合成。

单批预算 20 候选／300 秒，实际 10 次候选得到 10 条成功、173 个控制步，完整训练读回通过，未追加候选。来源分组沿用 archive/task/episode，具体模式 H5 另行固定。保真依据为冻结实现、行为测试及来源/轨迹元数据一致性；未额外逐字节比对源与输出动作。

初次完整回归发现旧目录 freshness 测试漏 mock 新 provider，修复仅涉及该测试；生产实现及原生身份未变。最终回归结果和精简证据见 [G6.2.1 验收](validation/validation-maniskill-g621-replay.json)。已清理 40 个中间副本，保留 10 条正式轨迹、官方输入与安装/下载缓存。最终完整回归 4407 passed／14 skipped；实际 API/UI 已通过，新模式在页面可选，重放覆盖仍为 6/6 任务、增至 7 个绑定。已线性合入 main；完成文档提交后清理本地功能分支，不推送。G6.2 总阶段继续进行，下一项 G6.2.2 先核对 PokeCube 官方 EEpose 精确源。


### G6.2.2：PokeCube 官方 EEpose 示范重放（2026-10-31）

新增精确绑定 `PokeCube-v1 / panda / pd_ee_delta_pose / SOURCE_REPLAY`。独立 provider 保留原 239 项 gate、76 个 provider 身份、7 项 ManiSkill 重放和 40 项官方规划/PPO。原始 7 维命令直送官方控制器，保留旋转单位球投影、负缩放及 GPU 增量 IK；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 10 次候选、10/10 条成功、203 个控制步；完整训练读回通过。针对性测试 35 通过，完整回归 4439 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.2 验收](validation/validation-maniskill-g622-replay.json)。实际 API/UI 已通过，新模式可选，重放共 8 个准入绑定、仍覆盖 6/6 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.3 RollBall 官方 EEpose 重放，须单独核对完整状态、机器人根位置和 80 步时域；G6.2 总阶段继续进行。


### G6.2.3：RollBall 官方 EEpose 示范重放（2026-10-31）

新增精确绑定 `RollBall-v1 / panda / pd_ee_delta_pose / SOURCE_REPLAY`。独立 provider 保留原 240 项 gate、77 个 provider 身份、8 项 ManiSkill 重放和 40 项官方规划/PPO。原始 7 维命令直送官方控制器，保留旋转单位球投影、负缩放及 GPU 增量 IK；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 13 次候选、10/10 条成功、338 个控制步；完整训练读回通过。针对性测试 41 通过，完整回归 4477 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.3 验收](validation/validation-maniskill-g623-replay.json)。实际 API/UI 已通过，新模式可选，重放共 9 个准入绑定、仍覆盖 6/6 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.4 PushT 官方 PandaStick EEpose 重放，须单独核对无夹爪 6 维动作、完整状态、目标变换与 100 步时域；G6.2 总阶段继续进行。


### G6.2.4：PushT 官方 EEpose 示范重放（2026-10-31）

新增精确绑定 `PushT-v1 / panda_stick / pd_ee_delta_pose / SOURCE_REPLAY`。独立 provider 保留原 241 项 gate、78 个 provider 身份、9 项 ManiSkill 重放和 40 项官方规划/PPO。原始 6 维命令直送官方控制器，保留旋转单位球投影、负缩放及 GPU 增量 IK；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 20 次候选、8/10 条成功、231 个控制步；完整训练读回通过。按用户部分成功准入规则，记录缺少 2 条，不追加候选。针对性测试 45 通过，完整回归 4519 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.4 验收](validation/validation-maniskill-g624-replay.json)。实际 API/UI 已通过，新模式可选，重放共 10 个准入绑定、仍覆盖 6/6 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.5 PushT 官方 PandaStick EE-position 重放，先核对预期 3 维源动作与该官方控制器；G6.2 总阶段继续进行。


### G6.2.5：PushT 官方 EE-position 示范重放（2026-10-31）

新增精确绑定 `PushT-v1 / panda_stick / pd_ee_delta_pos / SOURCE_REPLAY`。独立 provider 保留原 242 项 gate、79 个 provider 身份、10 项 ManiSkill 重放和 40 项官方规划/PPO。原始 3 维平移命令直送官方控制器，由原生代码限幅、缩放并在 GPU IK 内补零角增量；无旋转动作或固定物理朝向承诺；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 20 次候选、1/10 条成功、27 个控制步；完整训练读回通过。按用户部分成功准入规则，记录缺少 9 条，不追加候选。针对性测试 49 通过，完整回归 4565 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.5 验收](validation/validation-maniskill-g625-replay.json)。实际 API/UI 已通过，新模式可选，重放共 11 个准入绑定、仍覆盖 6/6 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.6 PullCube 官方 Panda EE-pose 重放，先核对精确源文件、完整状态和官方控制器；G6.2 总阶段继续进行。


### G6.2.6：PullCube 官方 EE-pose 示范重放（2026-10-31）

新增精确绑定 `PullCube-v1 / panda / pd_ee_delta_pose / SOURCE_REPLAY`。独立 provider 保留原 243 项 gate、80 个 provider 身份、11 项 ManiSkill 重放和 40 项官方规划/PPO。原始 7 维命令（六维机械臂加夹爪）直送官方控制器，保留原生旋转投影、负缩放、GPU 增量 IK 及夹爪映射；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 10 次候选、10/10 条成功、56 个控制步；完整训练读回通过。已达到 10 条目标，不追加候选。针对性测试 50 通过，完整回归 4612 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.6 验收](validation/validation-maniskill-g626-replay.json)。实际 API/UI 已通过，新模式可选，重放共 12 个准入绑定、覆盖 7/7 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.7 PullCube 官方 Panda EE-position 重放，先核对精确源文件、完整状态和官方控制器；G6.2 总阶段继续进行。


### G6.2.7：PullCube 官方 EE-position 示范重放（2026-10-31）

新增精确绑定 `PullCube-v1 / panda / pd_ee_delta_pos / SOURCE_REPLAY`。独立 provider 保留原 244 项 gate、81 个 provider 身份、12 项 ManiSkill 重放和 40 项官方规划/PPO。原始 4 维命令（三维平移加夹爪）直送官方控制器，保留原生平移限幅/缩放、内部零角增量 GPU IK 及绝对夹爪映射；不承诺实际姿态固定；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 10 次候选、10/10 条成功、60 个控制步；完整训练读回通过。已达到 10 条目标，不追加候选。针对性测试 59 通过，完整回归 4668 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.7 验收](validation/validation-maniskill-g627-replay.json)。实际 API/UI 已通过，新模式可选，重放共 13 个准入绑定、覆盖 7/7 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.8: exact official PullCube-v1/panda/pd_joint_delta_pos SOURCE_REPLAY source preflight; held scopes stay excluded; G6.2 remains IN_PROGRESS. 先核对精确源文件、完整状态和官方控制器。


### G6.2.8：PullCube 官方关节增量示范重放（2026-10-31）

新增精确绑定 `PullCube-v1 / panda / pd_joint_delta_pos / SOURCE_REPLAY`。独立 provider 保留原 245 项 gate、82 个 provider 身份、13 项 ManiSkill 重放和 40 项官方规划/PPO。原始 8 维命令（七个关节增量加绝对夹爪）直送官方控制器，保留原生关节增量和夹爪映射，不转换为末端动作或使用 IK；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 10 次候选、10/10 条成功、111 个控制步；完整训练读回通过。已达到 10 条目标，不追加候选。针对性测试 64 通过，完整回归 4729 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.8 验收](validation/validation-maniskill-g628-replay.json)。实际 API/UI 已通过，新模式可选，重放共 14 个准入绑定、覆盖 7/7 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.9: exact official PushCube-v1/panda/pd_ee_delta_pos SOURCE_REPLAY source preflight; held scopes stay excluded; G6.2 remains IN_PROGRESS. 先核对精确源文件、完整状态和官方控制器。


### G6.2.9：PushCube 官方末端位置示范重放（2026-10-31）

新增精确绑定 `PushCube-v1 / panda / pd_ee_delta_pos / SOURCE_REPLAY`。独立 provider 保留原 246 项 gate、83 个 provider 身份、14 项 ManiSkill 重放和 40 项官方规划/PPO。原始 4 维命令（三维平移加绝对夹爪）直送官方控制器，保留原生平移限幅/缩放、内部零角增量 GPU IK 及绝对夹爪映射，不承诺实际姿态固定；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 10 次候选、10/10 条成功、57 个控制步；完整训练读回通过。已达到 10 条目标，不追加候选。针对性测试 73 通过，完整回归 4799 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.9 验收](validation/validation-maniskill-g629-replay.json)。实际 API/UI 已通过，新模式可选，重放共 15 个准入绑定、覆盖 8/8 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.10: exact official PushCube-v1/panda/pd_joint_delta_pos SOURCE_REPLAY source preflight; held scopes stay excluded; G6.2 remains IN_PROGRESS. 先核对精确源文件、完整状态和官方控制器。


### G6.2.10：PushCube 官方关节增量示范重放（2026-10-31）

新增精确绑定 `PushCube-v1 / panda / pd_joint_delta_pos / SOURCE_REPLAY`。独立 provider 保留原 247 项 gate、84 个 provider 身份、15 项 ManiSkill 重放和 40 项官方规划/PPO。原始 8 维命令（七个关节增量加绝对夹爪）直送官方控制器，保留原生关节增量和夹爪映射，不转换为末端动作或使用 IK；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 10 次候选、10/10 条成功、124 个控制步；完整训练读回通过。已达到 10 条目标，不追加候选。针对性测试 82 通过，完整回归 4878 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.10 验收](validation/validation-maniskill-g6210-replay.json)。实际 API/UI 已通过，新模式可选，重放共 16 个准入绑定、覆盖 8/8 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.11: exact official PushCube-v1/panda/pd_ee_delta_pose SOURCE_REPLAY source preflight; held scopes stay excluded; G6.2 remains IN_PROGRESS. 先核对精确源文件、完整状态和官方控制器。


### G6.2.11：PushCube 官方末端位姿示范重放（2026-10-31）

新增精确绑定 `PushCube-v1 / panda / pd_ee_delta_pose / SOURCE_REPLAY`。独立 provider 保留原 248 项 gate、85 个 provider 身份、16 项 ManiSkill 重放和 40 项官方规划/PPO。原始 7 维命令（三维平移、三维旋转及绝对夹爪）直送官方控制器，保留原生旋转范数投影及符号、GPU 单步增量 IK 和夹爪映射，不替换官方控制器；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 10 次候选、10/10 条成功、56 个控制步；完整训练读回通过。已达到 10 条目标，不追加候选。针对性测试 89 通过，完整回归 4964 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.11 验收](validation/validation-maniskill-g6211-replay.json)。实际 API/UI 已通过，新模式可选，重放共 17 个准入绑定、覆盖 8/8 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.12: exact official LiftPegUpright-v1/panda/pd_joint_delta_pos SOURCE_REPLAY source preflight; held scopes stay excluded; G6.2 remains IN_PROGRESS. 先核对精确源文件、完整状态和官方控制器。


### G6.2.12：LiftPegUpright 官方关节增量示范重放（2026-10-31）

新增精确绑定 `LiftPegUpright-v1 / panda / pd_joint_delta_pos / SOURCE_REPLAY`。独立 provider 保留原 249 项 gate、86 个 provider 身份、17 项 ManiSkill 重放和 40 项官方规划/PPO。原始 8 维命令（七个关节增量及绝对夹爪）直送官方控制器，保留原生关节与夹爪映射；按官方旋转索引和高度条件验收，独立核对保存的 peg 终态；只恢复一次完整初态，不转换控制器或计为新增合成。

预算最多 20 候选／300 秒，实际 10 次候选、10/10 条成功、134 个控制步；完整训练读回通过。已达到 10 条目标，不追加候选。针对性测试 91 通过，完整回归 5052 通过／14 跳过。清理重复副本与测试夹具，保留正式数据、官方源及安装/下载缓存。精确边界与证据见 [G6.2.12 验收](validation/validation-maniskill-g6212-replay.json)。实际 API/UI 已通过，新模式可选，重放共 18 个准入绑定、覆盖 9 / 9 任务；已线性合入 main，完成文档提交后清理分支，不推送。下一项为 G6.2.13: exact official LiftPegUpright-v1/panda/pd_ee_delta_pose SOURCE_REPLAY source preflight; held scopes stay excluded; G6.2 remains IN_PROGRESS. 先核对精确源文件、完整状态和官方控制器。
