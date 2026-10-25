# 数据合成后续推进记录

本轮于 2026-10-24 从 `main` 的 `fe0b38f` 开始，用户授权持续推进此前列明的全部
未完成范围。以下是工作范围和验收账本，不以一个总百分比代替逐任务证据。
原始第一阶段证据见 [第一阶段验收](validation/validation-data-generation.json)。

## 范围与完成条件

| 工作项 | 起始状态 | 本轮完成条件 |
|---|---|---|
| ManiSkill 12 个规划器 | 3 个任务开放 | 每任务完整成功轨迹、预算内批量统计、RGB/动作读回、当前身份门禁 |
| RoboTwin 50 个任务的 clean/randomized | 1 个 clean 配方开放 | 100 个组合分别验收；失败和依赖缺失单独记录 |
| RoboCasa 365、LIBERO 130、Simpler 72、其余 ManiSkill 41 任务 | 无生成配方 | 可靠专家或真实示范采集/扩增来源，逐任务原生验收 |
| 已有原生任务示范扩增 | 仅独立 Portable 任务完成 | 正确分段、接触/参考系重定向、全程执行与新场景成功，源家族划分不泄漏 |
| 原生任务多引擎 | 两 Benchmark 专家仅 SAPIEN | 明确任务资产/动力学/控制/成功语义，在 MuJoCo、Isaac Sim 分别验收 |
| 人工示范采集 | ZIP 导入 | 键鼠/手柄原生采集闭环，外部设备协议，VR/真机实连验收分别记录 |
| 训练格式与生命周期 | 原始 ZIP/读取器 | 有语义约束的训练导出、源引用保护、可预览的保留与删除操作 |
| 批量与分布式生产 | 主线验收 10 条 | 可恢复的有界批量，明确数量目标，多节点/GPU实机验收 |

## 实施安排

各功能在独立 `codex/generation-*` worktree 实现；完成、合入和复核后清理其分支。
批量和集成由 `codex/generation-completion` 负责。原生矩阵运行期间冻结代码树，
新的门禁报告在独立证据工作区汇总。代码与运行数据目录隔离，GPU 作业串行交接。
112 个原有配方的依赖/资产预检通过不等同于原生成功。

本轮原始验收数据使用 `.local-data/validation/generation-expansion-20261024/`，
不覆盖主服务现有数据和历史验收输出。真实用户数据不作为生命周期删除测试对象。
每个完成单元经回归后本地提交、线性合入 main、合后复核并清理对应完成分支；
在途和未通过的工作保留在其主题分支。

## 外部输入

规模化生产的每任务目标数量、额外计算节点和 VR/真机设备尚待用户提供。
在此期间采用每配方 20 条的批量验收目标，完成现有硬件能够验证的部分。
接口或模拟设备测试不能冒充物理设备验收；多节点协议测试不能冒充多 GPU 实机吞吐。

批量生产命令与恢复规则见 [批量数据生产](generation-campaigns.md)。后续实现和
验收结果将追加对应提交与精简报告，未通过项不会通过编辑历史摘要直接开闸。

## 已验证的实现单元

批量协调器已实现有界派发、持久化恢复、响应丢失后的幂等追踪、取消及跨节点源家族
划分检查。18 项针对性测试和 744 项平台完整回归通过；本机现有服务的只读预检通过，
未用模拟节点的测试结果替代实机产量。证据见
[批量协调器验收](validation/validation-generation-campaigns-20261024.json)。

截至主线 `151e61f` 及本轮双引擎集成，以下独立单元已有本地验证；各阶段提交和证据分别保留，未推送远程：

| 单元 | 已完成证据 | 仍未覆盖 |
|---|---|---|
| 有界批量协调 | `0dd5812`；恢复、幂等追踪、取消、源家族跨节点划分检查 | 额外 GPU/节点实机吞吐与生产数量目标 |
| 数据导出与生命周期 | `a83602e`；原生无损 HDF5、受约束 robomimic 导出、保留预览、pin、引用保护和确认删除 | 未实际训练模型；不自动批量删除数据 |
| 原生人工采集 | `23d7aa5` 至 `95d6ca7`；Portable MuJoCo 键鼠/手柄入口、外部设备协议；真实浏览器键盘控制及释放/取消验收 | ManiSkill/RoboTwin 原生任务采集、物理 VR/真机实连 |
| ManiSkill 12 个规划器 | `b8435fd` 至 `361d2c5`；修复绘图兼容性；正式批量 240 条成功/303 候选，36,670 控制周期、48,842 RGB 帧；`f497ce0` 完成当前登记身份的每项 2 条复验 | 每项更大生产规模另按数量目标验收 |
| Provider 登记 | `f0e89c0`；固定 schema、限定模块、分层身份；834 项完整回归、主线 72 项复核；新身份 MuJoCo 1/1 | 登记本身不替代各 provider 的当前轨迹证据 |
| ManiSkill 原生示范扩增 | `2aa5b7d`、`b80297b`；PushCube/PickCube 各 20/20、共 2,886 控制周期；源家族/划分/变换审计通过；853 项完整回归、主线 83 项复核 | 仅同任务 Panda 的 XY 平移；旋转、其他任务和跨引擎重定向尚未完成 |
| 当前登记身份门禁 | `f497ce0`；12 项 ManiSkill 与 4 项 Portable 各 2 条，共 32 成功/39 候选、4,632 控制周期、5,929 RGB 帧 | 后续控制实现变化必须使用新身份重新验收 |
| 原版任务双引擎适配 | `ada2b55` 的 MuJoCo 绑定扩展至 Isaac PhysX/RTX；`1142c4d` 当前身份各 20/20，3,789/3,750 控制周期；实测增益及原始运动链审计通过；Portable 四配方另完成当前身份 80/80；集成完整回归 909 项通过 | 任务适配而非官方跨引擎成绩；其他 ManiSkill 任务及 RoboTwin 分别验收 |
| RoboTwin 原生示范扩增 | `151e61f`；stack_blocks_two clean 当前身份 20/20、82,560 物理步、22,160 相机观测；907 项完整回归、主线 115 项复核 | 一个源家族的共同 XY 平移；其他任务/随机配置/旋转和跨绑定仍待完成 |
| 固定官方示范重放 | `79d6e0a`、`e14497a`；PokeCube、RollBall、两个 LIBERO 任务各 20 条，共 80 条和 4,657 步逐值核对的原始动作；886 项完整回归、主线 96 项复核、前端构建 | 有限来源的一次初态恢复与原命令重放；不等于新场景扩增，其他任务仍待接入 |
| 官方源多机器人扩展与旧源复验 | `fa48783`；新增 AnymalC-Reach、PushT、TwoRobotPickCube、TwoRobotStackCube，连同旧四源各 20 条；160 条成功／204 候选，7,172 步原命令；964 项完整回归、134 项合后复核及前端构建 | 7/12/16 维动作、机器人与网格/纹理依赖冻结；PushT 首批 0/6 和正式 20/51 的失败记录保留，不承诺全部官方示范都能原生成功 |
| LIBERO 跨 suite 官方重放 | 独立 provider；goal/object/10/90 各 20 条，共 80 成功／81 候选、8,882 条原始动作；逐值与独立初态/模型/时间/RGB 审计通过 | 固定本机 Mesa llvmpipe 软件渲染；每项 50 条有限来源；其余 124 个官方文件尚未原生验收 |
| RoboCasa 官方有限源重放 | `PickPlaceCounterToSink` 新资产身份 2／2 小批及 20／20 正式批；4,142 条原动作、103,550 个物理步、8,324 个相机观察样本；993 项完整回归及前端构建通过 | 仅 1／365 任务、固定 108 条来源；不扩增场景，源首段 0.1 秒与重放每动作 0.05 秒的时间差异明确保留 |

详细证据与使用方法：

- [数据管理](generation-data-management.md)、[Provider 接入](generation-providers.md)。
- [ManiSkill 批量轨迹](validation/validation-generation-native-expansion-batches.json)。
- [Provider 登记验收](validation/validation-generation-provider-registry.json)。
- [原生示范扩增](native-demonstration-augmentation.md)、[40 条正式验收](validation/validation-native-augmentation-20261024.json)。
- [当前登记身份复验](validation/validation-generation-registry-pipelines.json)。
- [RoboTwin 首 7 个组合小批验收](validation/validation-generation-robotwin-first-seven-20261024.json)。
- [RoboTwin 第二阶段扫描与重试队列](validation/validation-generation-robotwin-scan-phase2-20261024.json)。
- [RoboTwin 第三阶段扫描](validation/validation-generation-robotwin-scan-phase3-20261024.json)、[新增 50 条原生扩增源](validation/validation-robotwin-source50-20261024.json)。
- [RoboTwin 第四阶段 8 项小批与异常归因](validation/validation-generation-robotwin-scan-phase4-20261025.json)。
- [RoboTwin 第五阶段 8 项小批与读回边界](validation/validation-generation-robotwin-scan-phase5-20261025.json)。
- [RoboTwin 原版资产 MuJoCo 重放](robotwin-native-engine-ports.md)、[两条完整小批验收](validation/validation-robotwin-native-port-mujoco-20261024.json)。
- [原版任务引擎适配](native-task-engine-ports.md)、[当前双引擎与 Portable 120 条验收](validation/validation-generation-native-engine-ports-20261024.json)。
- [RoboTwin 原生扩增](robotwin-demonstration-augmentation.md)、[20 条与密集驱动审计](validation/validation-robotwin-augmentation-20261024.json)。
- [官方示范重放](generation-source-replay.md)、[80 条源回放验收](validation/validation-generation-source-replay-20261024.json)、[源探测异常修复](validation/validation-generation-catalog-source-errors-20261024.json)。
- [八源 160 条当前身份验收及集成复核](validation/validation-generation-source-expansion-20261024.json)。
- [LIBERO 四个新 suite 使用方法](generation-libero-suite-replay.md)、[80 条正式验收](validation/validation-generation-libero-suites-20261024.json)。
- [RoboCasa 官方源重放](robocasa-source-generation.md)、[20 条当前资产身份验收](validation/validation-generation-robocasa-source-20261024.json)。

本地主服务已升级到 `e14497a`：123 项登记配方中 23 项当前可用，包括四项官方回放。
升级前后 42 条运行、5 个生成作业、5 个数据集和 2 个训练记录的 ID 均保持一致。
记录位于 `.local-data/validation/generation-expansion-20261024/live-source-upgrade-v1/`。
源回放分支已完成清理；其他在途功能继续保留独立工作区。

本轮在 `aedacb1` 代码基点追加 RoboTwin 首 7 个组合的当前门禁：每组合 2 条，
共 14 条成功／16 个候选、3,357 个观察窗口、50,253 个实际物理子步、13,484 个
RGB 相机观察样本。原始执行树冻结在 `f0e89c0`；7 份报告的完整配方及执行身份
均与当前选定 provider 一致。逐条复核数组摘要、实际驱动命令、T+1、原生成功和
训练读取器后，保留原 24 个门禁条目并新增 7 个，当前代码 catalog 为 123 项登记、
30 项可用。这是代码与本机运行身份的检查结果；上文主服务快照仍为升级时的 23 项，
本次文档更新没有重启主服务。

本地主服务随后升级到 `f7219b1`，当前为 125 项登记、32 项可用；上述四类记录
全部 ID 再次核对一致。主线合后 106 项检查通过，浏览器只读验证了原版任务的
MuJoCo/Isaac 选择，以及 RoboTwin 扩增缺少源示范时阻止提交。完整实现分支和
工作树已清理，原始数据保留。见[服务升级复核](validation/validation-generation-engine-service-20261024.json)。

随后在 `607eb45` 证据基点核对冻结执行树 `f0e89c0` 的第二阶段结果：RoboTwin
累计扫描 31／100 个组合，30 个组合各通过 2 条，共 60 条成功轨迹、10,877 个
控制观察窗口、162,744 个物理子步和 43,748 个 RGB 相机观察样本。全扫描共尝试
97 个候选、拒绝 36 个；另保留 `dump_bin_bigbin.randomized` 的 1 条 PARTIAL
轨迹，该组合在 8 次预算内未达到 2 条，未加入门禁。
本阶段新增 23 个通过组合，原有 33 个门禁条目逐值保留；当前代码 catalog 为
125 项登记、55 项可用。上述主服务快照仍是升级时的 32 项，本次证据更新没有
重启服务。31 份原始报告和冻结计划均已核对当前完整身份，60 条通过轨迹和
1 条部分结果分别回读；所有历史报告保持原样。

随后在 `47964f9` 证据基点核对同一冻结执行树的第三阶段：新增扫描 24 个组合，
23 个各通过 2 条；累计已扫描 55／100 个组合、53 个通过，保留 108 条成功轨迹／
160 个候选（其中 2 条属于未达目标的 PARTIAL）。通过组合共 19,156 个观察窗口、
286,584 个物理子步、77,048 个 RGB 相机观察样本。新增的
`open_microwave.randomized` 在 240 秒预算内完成 1／6 条，未进入门禁；原有随机
倒桶 PARTIAL 也继续保持关闭。旧 61 个门禁条目逐值不变，新增 23 个，当前代码
catalog 为 130 项登记、83 项可用。旧原始报告与执行身份保持原样，本次没有重启服务。

同轮另完成 `stack_blocks_two.clean` 原生示范扩增 50／50 条（seed 4242），
13,800 个控制窗口、206,400 个真实物理步和 55,400 个相机观察样本。独立审计确认
50 个平移场景唯一，与此前 20 条没有场景或轨迹重复；完整源动作索引、FK/IK、
真实原生成功与 TRAIN 源家族均保留。它们仍来自同一个专家源家族，不能算作
50 个独立来源。新增语料用于有限源跨引擎重放的后续单独验收；旧扩增门禁和
20 条证据没有被替换，跨引擎成功不由本语料的原生成功代替。

本地主服务随后升级到 `7ce7a20`，目录为 134 项登记、87 项可用，其中 LIBERO
官方有限源重放为 6／130 项。升级前后 42 条运行、5 个生成作业、5 个数据集和
2 个训练记录的 ID 与状态一致；主线 112 项合后检查通过。真实浏览器逐项确认新增
四配方可选、显示已验收及 50 条有限来源，没有创建计划或作业。见
[LIBERO 服务升级复核](validation/validation-generation-libero-service-20261024.json)。
该 LIBERO 实现分支和工作树现已安全清理，忽略的工作树资料已保留；记录位于
`.local-data/validation/libero-suites-20261024-v1/worktree-cleanup-preserved/cleanup.json`。

## 在途与剩余范围

LIBERO 的 130 个官方文件已完成固定 revision 的任务元数据映射；6 个既有来源绑定继续保留。
新增 124 个来源（96,997,707,358 字节）通过独立 registry 登记，缺源或未完成当前原生验收的
配方仍不可用。首阶段 12 个文件、8,561,190,228 字节已完整下载，缓存与安装文件为同 inode
硬链接；这些 12 项的旧成功记录因共有状态错位缺陷不能准入，需新身份 2→20 与初末态
BDDL/proprio 复算。登记数、已下载数和当前验收数分别记录。
参见 [LIBERO 分阶段来源与验收](generation-libero-registry.md)。

本阶段证据合入前，主服务运行 `47964f9` 对应代码：130 项登记、60 项可用。升级前后 42 条运行、
5 个生成作业、5 个数据集和 2 个训练记录的 ID 与状态全部保持一致，见
[八项源回放服务升级](validation/validation-generation-source-service-20261024.json)。
当时新增 23 个门禁后的目录为 130／83，动态门禁已生效；最新服务快照以
上文 LIBERO 升级后的 134／87 为准。

- RoboTwin 100 个 clean/randomized 组合截至 2026-10-25 已扫描 71 个、69 个通过
  每项 2 条小批，剩余 29 个尚未扫描；`dump_bin_bigbin.randomized` 与
  `open_microwave.randomized` 仍为 PARTIAL，另列 40 候选的有界补验队列，
  时间预算另行冻结，使用新输出保留原结果。69 个通过组合均仍待最低 20 条扩验，
  不能把每项 2 条当作批量完成；第四、五阶段共 16 项尚未新增准入门禁。
  dump_bin_bigbin 两变体、hanging_mug.randomized、lift_pot.randomized、
  move_pillbottle_pad.clean 与 open_microwave.randomized 扩验需单独冻结预算。
  累计 140 条接受轨迹／204 候选（含两条 PARTIAL），64 次拒绝按原因拆分为
  25 次初始物体不稳定、10 次任务失败、19 次运动规划失败、2 次规划关节越限及
  8 次其余原生执行异常。原始账本中不稳定异常仍记在 native_execution_error 内，
  本表仅作分类。最新固定 8 项窗口完成后已交还 GPU；下一项为
  `place_phone_stand.randomized`，须重新取得运行窗口和磁盘预算。
- RoboTwin stack_blocks_two clean 扩增已完成最终身份 20/20 并合入主线；旧批次
  取消前的 14 条完整原始轨迹及报告继续保留，未用于当前门禁。
- Isaac Sim 原版 Panda/PushCube 及受 Portable 角度驱动单位修正影响的六个
  配方均完成当前身份各 20/20；该次服务升级时目录为 125 项登记、32 项可用。RoboTwin 原版
  Aloha/stack_blocks_two clean 的 MuJoCo 有限源重放另已通过当前身份两条小批，
  共 8,256 个源驱动、66,048 个目标物理子步、552 窗口和 554 帧 RGB；原生源码
  专家没有跨引擎执行。Isaac Sim 后续已完成当前身份 20／20，82,560 个原驱动对应
  同数 PhysX 步、5,520 窗口及 5,540 帧 RGB；两次独立读回审计通过，
  见 [Isaac 批量验收](validation/validation-robotwin-native-port-isaac-batch20-20261024.json)。
  MuJoCo 当前身份 20 条扩验已完成：20／29、82,560 个原驱动、660,480 个目标物理
  子步；两次独立审计通过。20 个增强源 episode 同属一个 TRAIN 家族。旧两条小批
  和 9 条末态失败候选保持原样，见[20 条批量验收](validation/validation-robotwin-native-port-mujoco-batch20-20261024.json)。
- 人工示范采集仍需扩展到 ManiSkill/RoboTwin 原生任务，补夹爪与双臂协议、严格
  固定控制周期和任务独立门禁；当前 Portable 证据不能替代这些原生验收。
- 八项官方源回放已在 `e16e7c8`、`dc7bf68`、`fa48783` 合入主线：包含新增
  AnymalC-Reach、PushT、TwoRobotPickCube、TwoRobotStackCube 与原四项，每项
  20 条、共 160 条成功／204 个候选，7,172 条原始命令逐值核对。PushT 的旧失败
  批次保留，未改动作或成功阈值。见
  [八项源回放验收](validation/validation-generation-source-expansion-20261024.json)。
- LIBERO 四项（执行树 `3ff6bc4`）正式 80／81、8,882 原动作已完成；源初态、模型、
  原生成功、家族与逐值动作经独立审计通过，使用实际 Mesa llvmpipe／CUDA 0，
  不占 NVIDIA。book 的一条失败保留；其余 124 文件目前仅调查元数据。
- 其余新增单元仍在独立分支：SO100 官方专家（`37b9243`）980 项 CPU 回归通过，但原生
  轨迹为 0。RoboCasa 最小源单元历史 v1 的 2／2 及 20／20 因初始化语义资产身份
  不完整而保留为历史；补齐 551 个 XML/YAML 后，新安装与独立输出已完成 2／2 和
  20／20 当前身份验收及审计。RoboTwin Isaac 适配（执行树 `4c30351`）另已完成
  2／2 及 20／20 验收。同步最新主线后 1,025 项完整回归与构建通过，
  原有 135 个配方身份未改；代码目录为 136 项登记、89 项可用。两项尚未重启
  主服务，上文 134／87 仍是最近服务快照。
- RoboCasa、其余 LIBERO/Simpler/ManiSkill 任务仍需逐任务可用专家或真实示范来源、
  原生采集/扩增和正式验收。已有评测任务、依赖预检、接口测试均不算生成覆盖。
- 物理 VR/真机、额外计算节点和生产规模目标仍待外部输入。当前可用硬件上的软件
  实现和验收继续推进；不把缺少这些输入扩大为其他工作的阻塞。

所有原始数据继续保留在忽略的验收目录；历史报告、旧模型身份和用户数据不回写。
本表是阶段账本，不表示全部范围完成。


### RoboCasa 与 RoboTwin Isaac 服务升级

主线 `4c359e3` 已完成线性合入，Isaac 的主线 95 项复核通过，专用工作树和分支已安全清理；
测试数据库与构建信息另行保留。常驻服务在空闲状态平滑升级至该代码，现为 **136 项登记、
89 项可用**。原有 42 条运行、5 个生成作业、5 个数据集、2 个训练作业与 0 个采集会话
的 ID/状态完全保持；并行原生验收 worker 未触碰。

浏览器实测 RoboCasa 显示 108 条有限官方来源且可检查计划；RoboTwin 原版重放能选择
MuJoCo/Isaac Sim，Isaac 显示已验收，但在常驻库缺少合格源示范时禁用计划提交。
未创建实际用户作业。详见[服务升级验收](validation/validation-generation-rc-isaac-service-20261024.json)。


### MuJoCo 同帧状态审计与临时准入撤销

后续独立采集审计发现 Portable MuJoCo 在 `mj_step` 后直接保存派生位姿，导致关节状态
和 TCP/物体位姿可能相差最后一个物理步；CPU 复现最大 TCP 差约 0.335 毫米。
原版 Panda MuJoCo 绑定存在相同遗漏。现撤销这三项 MuJoCo 配方的当前准入，
保留旧门禁内容、原始报告和数据集作历史；修复后需新完整轨迹及同帧审计，不能复用旧通过状态。
目录暂为 **136 项登记、86 项可用**。原版 RoboTwin MuJoCo 已有步后刷新，不受此缺陷影响。

共享代码身份还会使四项 Isaac 配方在修复树中换身份，已纳入新验收队列；这不表示已确认
Isaac 有同一物理时序缺陷。RoboTwin 原生采集独立树继续执行，Portable 扩验已暂停。
详见[准入撤销记录](validation/validation-generation-mujoco-state-admission-20261024.json)。


### SO100 官方专家原生验收

SO100 PickCube 官方专家从冻结执行树 `37b9243` 完成 2／2 小批及 20／23 正式批，
正式批 1,818 条控制、1,838 帧 RGB；2 次运动规划失败、1 次原生任务失败保留。
独立审计重新计算每帧原生成功判据并核验 54 个资产文件、6D 绝对弧度命令、状态和时间。
同步主线后的 1,041 项完整回归与前端构建通过，旧 136 个配方身份保持。
新增后代码目录为 **137 项登记、87 项可用**，先前撤销的三项 MuJoCo 准入不恢复。
常驻服务尚未加载新增 SO100，仍以上一服务快照为准。
详见 [SO100 使用说明](maniskill-so100-generation.md) 与
[正式验收](validation/validation-generation-so100-native-20261024.json)。


### YCB 原生几何规划器验收

`PickSingleYCB-v1` 的独立本地几何规划器完成 2／2 小批及 20／25 正式批，使用原版
Panda 腕部相机、采样、控制、物理和成功判据。正式批共 2,108 条控制、4,256 帧双相机
RGB，20 条接受轨迹覆盖 18 种物体，5 条拒绝的物体和种子完整保留。全部 530 资产
文件、每候选物体记录、动作/状态/时间和每帧原生成功判据的独立读回审计通过。
它是本地几何脚本，不能称为官方任务专家或全部 YCB 物体覆盖。
新增后代码目录为 **138 项登记、88 项可用**，旧 137 项完整配方和 15 个 provider
身份不变。常驻服务仍待加载新增 SO100/YCB。详见
[YCB 使用说明](maniskill-ycb-generation.md) 与
[正式验收](validation/validation-generation-ycb-native-20261024.json)。


### SO100/YCB 服务加载与合后复核

SO100 `5a793fa`、YCB `1a6f48d` 已线性合入主线，合后 77 项检查通过，两条临时分支
及 worktree 已安全清理，独立运行数据保留。YCB 第二位独立评审重新读取全批并复算
成功判据与候选物体分布，结果一致。
常驻服务已加载 `1a6f48d`，目录为 **138 登记／88 可用**；浏览器实测两项新配方均
显示已验收及正确机器人/控制模式，未提交新作业。42 个运行、5 个生成、5 个数据集、
2 个训练作业的 ID 和状态不变。第一次冷目录扫描超过 45 秒；同一健康进程重试
11.47 秒完成，没有再次重启。三项 MuJoCo 撤销门禁继续关闭。
详见 [服务升级读回](validation/validation-generation-so100-ycb-service-20261024.json)。

## RoboCasa 三个官方来源扩展（2026-10-24）

CabinetToCounter、StoveToCounter、CounterToStove 分别完成当前冻结 provider 的
2 条小批与 20 条正式成功轨迹。正式共 60／60 条、12,562 个原始控制命令、
314,050 个物理步和 25,244 帧真实 RGB。全部 66 条完成源动作、初态、时钟、
family、fixture、RGB 回读，以及绑定固定原生源码与来源后的独立初末状态
接触／距离成功判据复核。每项正式首条均含底盘移动，两种原生模式均保留。

这是有限官方示范重放，不是新场景扩增，也不是官方 benchmark 成绩。
其余 RoboCasa 任务继续推进；下一批八源的静态准备不算作原生验收通过。
主线集成和服务状态见[本单元验收记录](validation/validation-generation-robocasa-registry-native-20261024.json)，
使用方法见[RoboCasa 多来源重放](robocasa-registry-generation.md)。

三来源实现 `c2ffacf` 已线性合入 main，完整回归 1129 项、合后复核 110 项及前端构建通过。
服务已更新并回读 141 项配方／91 项可用；原有 138 项配方内容和全部 17 个 provider
身份未改变，42 条运行、5 个生成作业、5 个数据集、2 个训练作业的 ID 与状态不变。
本次只做本地提交，未推送。

### 2026-10-24 额度前暂停检查点

用户要求 10 分钟内收尾，未完成部分记录后下次继续。三项原生采集已完成各 2+20，
经 1,177 项完整回归、构建与 52 项合后检查，`f1ec426` 已快进 main 并清理完成分支。
其余在途分支、LIBERO 保存末态成功不一致、RC8 有界批次中断和 Isaac 6/7 状态，
统一见 [暂停与接续记录](generation-resume-20261024.md)。原始证据均保留，目标未完成；
不安排后续自动运行，不重启现有服务，等待用户恢复。

### 2026-10-25 恢复：LIBERO 同帧成功判定修复

用户已恢复任务。单例 104 条原动作精确复现全部 105 帧保存状态及原返回末端位置，
同一末态仅 forward 后接触消失，成功由 True 变为 False，确认步后状态与派生缓存错位。
原有六项 LIBERO 当前准入暂时撤销；十二个新任务仍未开放，历史数据和通过记录原样保留。
旧六项共享同类执行顺序，不表示逐条旧轨迹都已证实失败。后续统一刷新观测/奖励/成功判定，
以新身份逐源重新执行 2+20 和保存态复核。详见
[准入撤销记录](validation/validation-generation-libero-state-admission-20261025.json)。

### 2026-10-25 恢复：RoboCasa 同帧观测审计与准入撤销

两条已保存轨迹的初态观测与状态完全一致，末态关节位置最多相差 0.00353 弧度、
末端位置最多相差 1.22 毫米。独立复核确认这些传感器没有延迟或过滤，差异来自步末缓存，
不能用先前通过的初末任务成功判据审计替代观测同帧检查。暂时撤销旧四项 RoboCasa 准入，
目录变为 141 项登记／81 项可用；不是断言每条旧轨迹的任务成功判据都错误。

八源扩展的两条正式批已安全取消，DrawerToCounter 保留 5／9 条候选接受记录，
CounterToDrawer 保留 15／16 条。取消作业的部分数据保留，但不拼接为新身份正式批。
共享执行顺序修复后，旧四源及新八源需要重新执行 2+20、原动作绑定及保存态观测/判据审计。
详见[准入撤销记录](validation/validation-generation-robocasa-state-admission-20261025.json)。

### 2026-10-25 MuJoCo 同帧修复与七项引擎配方重验

Portable 和原版 Panda MuJoCo 现在在物理步后刷新派生状态，保证关节、TCP、物体和
RGB 对应同一时刻；轨迹保留原生命令/状态精度，避免保存时强制 float32 引入不可重放误差。
Panda Isaac 材质只使用冻结资产清单明确声明的纹理，不读取同名的额外 PNG。

受代码身份变化影响的七配方均完成独立小批 2／2 和正式 20／20，共 140 条正式轨迹、
22,656 个控制观察窗口和 22,796 帧 RGB；三项 MuJoCo 恢复准入，四项 Isaac 更新为新身份
证据。最后一项 RoboTwin Isaac 在原 3,600 秒／50 候选／8 GiB 预算内完成，worker 用时
1,173.14 秒；20 个源 episode 属于同一个源家族，执行 82,560 个原始驱动和物理步。
历史失败、超时、PARTIAL 及暂停 STOP 保留，没有拼接旧批次。

MuJoCo 独立命令重放和同帧 FK 通过，误差约 1e-15；Isaac 的独立数组、源链、时钟、
保存态成功判据与 FK 读回通过，其中 RoboTwin TCP 最大位置误差为 5.58e-7 米。
Isaac 审计没有重新执行 PhysX 动力学或独立渲染，原版任务适配也不等于官方跨引擎成绩。

对齐 `caf0b1b` 后，1,189 项完整回归和前端构建通过；五个受影响 provider 与原生验收
身份一致，其余 12 个 provider 和 134 个完整配方对象不变。代码目录为 **141 登记／84 可用**，
LIBERO 六项与 RoboCasa 四项仍关闭，三个原生采集门禁保持可用。Portable 采集尚待独立
新身份验收，本单元没有重启常驻服务。各执行树的原始 worker 摘要保留，不以合后新摘要回写。
详见[七项重验与精度审计](validation/validation-generation-mujoco-state-refresh-20261025.json)。

### 2026-10-25 主线复核与采集服务上线

七项状态修复/精度/纹理绑定重验已通过，`19e397d` 线性合入 main；root 重新核对 48 份
证据摘要与 7 项门禁关联，107 项合后测试通过，完成分支和工作树安全清理，测试数据库与
构建元数据另行保留。磁盘目录为 141 登记／84 可用；LIBERO 六项、RoboCasa 四项仍关闭。

此前常驻服务已从 `c2ffacf` 平滑升级至 `64ca189`，三项原生采集经公开 API 和真实 Chrome
页面检查可用，Portable 仍待独立采集重验。42 条运行、5 个生成、5 个数据集、2 个训练和
0 个采集会话的 ID/状态完全保持；页面检查未提交作业、未发采集写请求。RoboCasa 门禁
随后动态读回为 141／81；本段不把磁盘新主线当作已运行服务，七项修复代码的服务加载需
另行确认。详见[采集服务验收](validation/validation-native-capture-service-20261025.json)。

本轮仍在执行：LIBERO 当前身份旧六源按 2→审计→20→审计逐源验证，首源小批已通过；
RoboCasa 共享步后刷新、八项自身状态审计已通过 122 项定向检查，待原生诊断及新 12 源
验收；Simpler 首个 2 条／8 候选／600 秒／80 动作有界小批已启动。上述在途项未新增准入，
原始计划和进度保存在 `.local-data/validation/` 独立目录，不覆盖历史报告。


### 2026-10-25 服务加载与原生重验中的故障定位

常驻服务已加载 `f0efc9b` 的七项修复，公开目录精确读回 **141 登记／84 可用**，
三项原生采集可用，Portable 采集仍关闭。42 条运行、5 个生成、5 个数据集、2 个训练和
0 个采集会话的 ID/状态与升级前完全一致。旧进程正常退出超过脚本的 15 秒等待，
后续确认进程退出和端口空闲后仅启动一次；没有强杀，也未触碰并行验收 worker。
更新证据见[服务记录](validation/validation-native-capture-service-20261025.json)。

Simpler 冻结 `6a637b8` 的首个有界小批接受 **0／8**，全部因连续三次原生 IK 失败而拒绝，
未启动正式 20、未发布数据集或开放门禁。原策略第 7 步开始把超过原生腕关节上限的
IK 目标实际下发，第 20 步超出约 0.270 弧度；基坐标命令核对正确。这说明当前路径违反
关节约束，不能据此断言所有 IK 分支均不可达。下一步是加入限位和 FK 约束的有限规划，
检查实际插值驱动与跟踪，再冻结新身份重跑。禁止直接夹取关节值或改变原生成功判据。
失败批、三次有界诊断及脚本摘要见
[Simpler 原生诊断](validation/validation-generation-simpler-native-diagnostic-20261025.json)。

本段记录时，LIBERO 旧六源前三项各 2+20 及审计通过，第四项小批通过、正式批在执行；
RoboCasa 两 provider 已修复，共享步后刷新不重复推进有状态 fixture，CounterToDrawer
321 条原命令的 322 帧、八项自身状态均精确对应当前物理状态，独立判据逐帧一致。
旧四源与新八源以 `c974346` 开始全新 2+20，首 Sink 小批和三项审计已通过。
Portable 采集工具 `c9976f2` 完成 1,252 项完整回归及构建，GPU 已从 Simpler 诊断归还，
按新 2→独立物理重放审计→20 计划验收。以上在途项没有写入新门禁；冻结树运行时不改写。


### 2026-10-25 Portable 采集恢复准入

当前身份 Portable 采集完成独立小批 2／2、正式 20／20，22 个唯一种子/源家族，
每条 120 个输入、1,440 个物理步、121 帧 RGB。原始 float64 HTTP 请求、返回状态与
保存数组逐字节一致；直接 MuJoCo 重放、同帧 FK 与独立 NumPy 命令目标审计通过。
RGB 仅解码检查，未独立重渲染；22 个扩增计划达到 READY，未将计划检查冒充实际扩增。

`ae6ea38` 已线性合入 main；完整回归 1,252 项、前端构建及主线 140 项复核通过。
17 个 provider、worker 和全部 141 个生成配方对象不变，仅恢复第四项采集准入。
常驻服务未重启，公开 API 已读回 **4／4 采集可用**；生成目录仍为 141／84。
完成分支/工作树已删除，测试数据库及构建元数据先行保留，未推送远程。
详见[Portable 采集完整验收](validation/validation-portable-capture-refresh-20261025.json)。

Simpler 的单回合参数诊断使抬升阶段完成，但后续接近阶段仍在关节限位前停止；
三个诊断分别执行 56、71、58 个原生动作，均未成功，不能算成验收轨迹。
静态全路径检查得到新的可行姿态候选，仍需验证实际跟踪和接触规划。
生产 provider 保持原冻结代码，失败、缓存生成/保留和接续依据均写入原诊断记录。


### 2026-10-25 LIBERO 六项同帧修复重验

三种 SOURCE_REPLAY provider 统一为单次原动作 step 后 native forward、原生 metadata 更新、
强制重采样相机及 proprio，再计算当前 BDDL、reward 和 horizon。旧两项也显式绑定 Mesa
软件设备、驱动身份与逐候选 llvmpipe/CUDA0 实测；额外 forward/采样会改变 warmstart 和
内部采样时钟，全部作为新执行身份验收，旧报告原样保留。

旧六项各小批 2/2，正式共 120/121、12,135 条原始 float64 命令与 24,510 帧 RGB。
书本任务 demo_46 原动作耗尽未成功被如实拒绝。12 个数据集全部通过原动作读回以及
**初末态** fresh BDDL false/true、六类 proprio 精确复算；小批 12 个家族与正式批重叠，
正式只有 120 个独立源家族。没有声称所有中间帧或 RGB 完成独立重算。

固定 registry 同时登记其余 124 项，但均保持未准入，包含已安装的首阶段 12 项。
下一批下载/原生执行未启动；正式批进程已全部退出。输出三副本实际约 1.84 GiB，
低于单次六源预留 11.8125 GiB。见[六项修复验收与报告索引](validation/validation-generation-libero-current-state-20261025.json)。

本单元合入前完整回归 **1,334 passed、0 skipped**、前端构建通过，完整目录快照为
265 项登记／90 项可用；主线其他 135 个完整配方对象和 15 个既有 provider 身份不变。
独立代理对 132 条数据索引、NPZ、初末审计及源家族绑定复核通过。登记增加不表示
额外 124 项已验收，门禁仅恢复本轮有完整新证据的六项。


### 2026-10-25 RoboTwin 第四阶段有界扫描

冻结执行树 `f0e89c0` 在 07:40:54—07:50:24 UTC 完成预定 8 个组合，共用时
569.80 秒；每项 2 条，共 16 条成功／22 候选、2,745 个观察窗口、41,074 个实际
物理步和 11,044 个四路 RGB 相机观察样本。未执行第 9 项，也未自动重试旧 PARTIAL。
新输出经独立 CPU 读回，摘要链、密集驱动掩码、填充、T+1、按实际 timestep 计算
的累计时钟及 RGB 变化均通过。独立读回没有重算缺少夹爪缓存、功能点配置或冻结
目标的完整原生成功谓词，也未做物理重放；成功来自执行现场的原生检查。

6 次拒绝完整保留，其中两次执行异常分别为 `place_empty_cup.randomized` 的初态
物体不稳定，以及 `place_fan.clean` 的空目标位姿断言。后者在固定原生专家中存在
抓取位姿为 None 后仍构造移动动作的路径，但保存日志没有 traceback，不能认定
已动态确认该具体调用链。没有修改原生源码、阈值或失败记录。

8 个配方的完整身份及 provider 身份与主线 `5546ead` 一致。本轮只记录小批证据，
没有新增门禁；全部最低 20 条扩验仍待完成。旧 55 份报告、原 STOP、原 matrix.json
共 57 个文件保持字节不变。窗口结束后 worker 全部退出，GPU 和本窗口未使用的
预留额度已归还；下一窗口需要重新协调。见
[第四阶段报告](validation/validation-generation-robotwin-scan-phase4-20261025.json)。


### LIBERO 合后复核、服务加载及 Simpler 关节检查

LIBERO 单元已以 `5546ead` 线性合入主线，合后 107 项检查通过；工作树和分支已安全清理，忽略数据另存 SHA 清单。常驻服务随后加载 `a52cce4` 的已验收代码，完整目录读回为 **265 登记／90 可用**，4 个采集入口可用。原有 42 条运行、5 个生成作业、5 个数据集、2 个训练作业及 0 个采集会话的 ID/状态完全保持。新增 124 个 LIBERO 来源仍未准入。详见[LIBERO 验收及合入记录](validation/validation-generation-libero-current-state-20261025.json)。

Simpler 独立分支保存了关节限位修复 `757da10`，172 项相关检查及 1,227 项完整回归通过，尚未合入主线。新原生诊断确认限位保护能在首个物理步前拒绝非法 IK；另一姿态完成 80 个合法动作但任务超时，进一步记录显示前臂与底座的非零自接触。需要继续解决路径碰撞，仍为 0 条接受轨迹、未开放正式批次或准入。详见[诊断与续作记录](validation/validation-generation-simpler-native-diagnostic-20261025.json)。


### 2026-10-25 RoboTwin 第五阶段有界扫描

同一冻结树 `f0e89c0` 按 v2 计划在 08:07:50—08:16:37 UTC 完成下一批 8 个组合，
用时 526.43 秒；16 条成功／22 候选，2,428 个观察窗口、36,316 个实际物理步、
9,776 个四路 RGB 相机观察样本。v1 计划因增加 LIBERO 6 GiB 预留而未执行，
原样保留；实际 v2 为其他任务预留 51.75 GiB、本窗口预留 48 GiB，底线 220 GiB。
本批没有预算中止、自动重试或第 9 项。旧 63 份报告、STOP、matrix.json 共 65 个
文件 SHA 保持不变，结束后 worker 全退，GPU 与本窗口未来预留已归还。

独立 CPU 读回全部通过；可唯一识别角色的 10 条 mouse/basket/stand 轨迹额外满足
可见末态几何分量，scale/phone 的 6 条缺少功能点配置，未复算该部分。全部 16 条
完整原生成功谓词仍依赖未保存的夹爪缓存、接触对或初始化高度等输入，因此本报告
不宣称独立重算完整成功或做过物理重放。6 次拒绝为任务失败 2 次、运动规划失败
3 次、初始化物体不稳定 1 次；最后一项明确为 `place_object_scale.randomized`
的 `086_woodenblock`，没有放宽原生稳定性检查。

8 个配方及 provider 的当前主线身份均与执行报告一致。本轮继续仅记录小批，
不新增门禁；累计已扫描 71／100，69 个组合待最低 20 条扩验、2 个 PARTIAL 待
单独补验、29 个尚未扫描。见
[第五阶段报告](validation/validation-generation-robotwin-scan-phase5-20261025.json)。

### 2026-10-25 Simpler 绕行与持续推物验证

在关节限位保护基础上，离散 CPU 碰撞筛查及原生诊断定位了前臂绕行和推物停滞问题。
固定目标没有随实测 TCP 前进，且假定的手部前沿与闭合后实际几何不符；修正后的
诊断在第 77 步首次满足未修改的原生成功条件。诊断不计入正式接受数量。

独立分支已冻结 `2c0dabc`：加入两个绕行阶段、按实测 TCP 持续推进，并在下降及
推物阶段补偿手部下沿高度。实际发出路径仍经过粗略物体碰撞盒检查，关节保护、
原生控制器、成功判据和 80 步限制保留。完整回归 1,235 项通过；生产代码未再改动，
随后补充的相关测试合计 186 项通过。粗略盒与离散筛查不保证全机器人碰撞安全。

新版本小批 **2／2** 及独立保存状态审计均通过，共 151 个命令、25,821 个物理驱动
样本和 2 个源家族。随后正式批按固定 50 候选预算结束为 **14／50，PARTIAL**，
未满足目标 20 条：21 次原生未成功结束、11 次粗略几何检查拒绝、4 次 IK 越限拒绝。
14 条保存状态逐条独立复算通过，共 1,006 命令、172,026 物理驱动样本；这不能将
PARTIAL 改称正式通过，小批 2 家族均与其重叠。正式失败没有保存完整末态，不能
把 21 次未成功结束全部归为超时，也不能把几何检查拒绝当作物理接触证据。

失败场景 44 的补充诊断中，下降阶段末子步记录显示前臂持续接触源饮料罐，TCP
停在目标高度上方约 9.5 厘米；单次加大俯仰角则在第 35 动作前触发 IK 限位保护。
下一步需要整条机械臂的障碍感知路径，而不只是 TCP 清障。门禁继续关闭，`2c0dabc`
保留为未合入 WIP；没有修改原生成功判据、延长预算或拼接诊断补足 20 条。
本批与诊断进程均已退出，GPU 已交给下一 RoboTwin 固定窗口；原始历史保持。
见[运动修正与新批次记录](validation/validation-generation-simpler-motion-20261025.json)。
