# 数据合成暂停与接续记录

2026-10-28起按用户批准的[官方接入阶段goal](../../design/data-generation-benchmark-plan.md)执行：页面收尾→RoboCasa→RoboTwin→ManiSkill。仅接入官方明确支持的组合；下方更大范围和旧暂停状态为历史记录，以新goal账本为准。

G0页面修复已于2026-10-28完成并上线（`ec3fad2`）；1724项回归通过，并发后台响应最长94ms，已有数据保持。下一阶段为RoboCasa官方MimicGen，具体状态以阶段goal账本为准。

[2026-10-27 检查点](generation-checkpoint-20261027-quota.md)仅作历史记录，其旧暂停及待部署状态不再代表当前状态。

用户于 2026-10-24 22:05（Asia/Shanghai）要求在 10 分钟内收尾，额度重置后继续。
本记录是暂停检查点，不是全部目标完成。没有安排自动任务；收到继续指令后按下文恢复。
完整范围与历史证据见 [推进账本](../../progress/data-generation-progress.md)。

## 本次收尾保存的成果

- 原生采集三绑定：ManiSkill PushCube、PickCube、RoboTwin stack_blocks_two clean，
  各完成 2 条小批和 20 条正式，共 60 条正式、22,354 控制周期、236,260 物理步。
  原始输入、原生状态、驱动、相机、成功谓词及独立数值审计通过。
  完整回归 1,177 项通过、0 跳过，前端构建通过；合后 52 项通过。
  `f1ec426` 已快进合入 main，完成分支/工作树已安全清理；测试数据库和构建信息另行保留。
  仅开放三个独立采集门禁。Portable、实物手柄/VR/真机和采集转扩增没有冒充通过。
  详见 [原生采集验收](../../validation/validation-native-capture-20261024.json)。
- 当前常驻服务仍加载 `c2ffacf`，未在本次收尾中重启。其旧生成目录为 141 项登记、
  91 项可用；新增采集功能的服务升级和实际页面复核留待恢复，不把磁盘 main 当作已运行服务。
  原有 42 条运行、5 个生成作业、5 个数据集、2 个训练记录未被本次验收修改。
- 选择单配方的 catalog 检查优化已经在 `67ccaac` / `e4456c5` 合入。
  原有完整目录/配方身份保持；不宣称默认全目录查询变快。

## 保留的在途分支

| 工作树（均位于 `/tmp`） | 分支 tip | 当前状态 |
|---|---|---|
| `sim-platform-generation-mujoco-state-refresh` | `af0592c` | 7 配方中 6 项完成当前绑定 2+20；RoboTwin Isaac 仅小批 2/2，正式 20 未开始；不合 main |
| `sim-platform-generation-libero-registry` | `a2b7361` | WIP：124 新登记源；首 12 源生成了小批 24、正式 240，但保存态审计发现真实不一致，12 门禁仍关闭 |
| `sim-platform-generation-robocasa-wave2` | `37b3b99` | 8 新任务配置与扩展审计器已冻结，1,175 项完整回归及构建通过；原生进度见下 |
| `sim-platform-generation-robocasa-predicates` | `f9c6b8e` | 上述 RC8 分支的实际祖先依赖，不能单独改写或清理 |
| `sim-platform-generation-simpler-expert` | `6a637b8` | Google move_near 专家代码及 1,220 项回归/构建通过；原生小批/正式尚未开始 |
| `sim-platform-generation-provider-registry` | `f0e89c0` | RoboTwin 冻结专家矩阵；100 组合已扫描 55，通过 53 个小批；正式每项 20 与剩余扫描待继续 |

所有在途分支均保留；未 push、未建 PR。环境软链接不是新增源码，不可整树 add/清理。
`/tmp` 工作树不能视为永久备份：若以后路径消失，从上述本地分支重新建立 worktree，
重新连接根目录环境，原始数据仍在项目 `.local-data`，不要创建空白环境替代固定运行身份。

## 优先处理的实际问题

LIBERO `libero-official-spatial-005` 正式批的 `demo_8` 末帧 104，在固定源、模型、BDDL
身份下重新 set_state+forward 后成功谓词为 False，发布时记录却为 True。
目前只确认不一致，尚未确定是步后几何缓存还是审计重建遗漏，不能写成已确认根因。
12 个新门禁仍关闭，原有 6 项需优先复核；此次未擅改其历史证据或成功阈值。
先诊断、界定影响；如果共有 provider 确有缺陷，撤销受影响准入，再修复并以新身份重验。

失败报告：`.local-data/validation/libero-registry-20261024-v1/phase01/saved-predicate-full-v1/libero-official-spatial-005-formal.json`
（SHA256 `412036c27905cf4b822186383245f02dd00ff65bd7414971c3a735463ab6f9a0`）。
保存态审计脚本 SHA256 为 `d533332f251aae881ad70fc72a7b0669920136a3761cd1373d6ca7e07864a244`。
4 个复杂任务各 2 条诊断已通过；全 264 条复核尚未通过。WIP 同时保存 44 项通过的专项测试
和三副本磁盘预算修正，详见该分支 `docs/generation-libero-registry.md`。

## 原生验证的接续位置

RoboCasa 原始目录：`.local-data/validation/generation-expansion-20261024/robocasa-registry-v1/`。
8 源共 860 个原始 episode 已下载、校验、安装和静态检查；尚未全部通过原生验收。

- CounterToCabinet：小批 2/2 全审计通过，正式生成 20/21、4,558 条命令；源动作、绑定和全部 20 条保存态审计通过，
  但新门禁尚未合入；详见 `pause-checkpoint-20261024.json`。原始输出在 `native-next-eight-v2/PickPlaceCounterToCabinet/`。
- CounterToDrawer：小批 2/3，全审计通过；首候选原生任务失败如实拒绝，第二候选有 328 条
  底座命令、双模式及 2.397 米实测移动。旧外部检查错误要求第一个候选必须成功，v2 改为
  至少一条真实成功的移动轨迹；成功谓词/种子/预算未改，旧失败和 STOP 保留。
  正式批因用户暂停安全取消，保留 2 条完整候选，不能计为正式 20 或与下批拼接。
  取消报告在 `native-next-eight-v3/PickPlaceCounterToDrawer/formal20/validation.json`。
- 另外六项小批及正式尚未开始。v2/v3 的 STOP 都保留；不要直接删除 STOP 重跑原脚本。
  恢复时先核已完成报告/源/代码身份，再写新的有界接续计划，正式未完成项使用独立新批次。

Isaac / MuJoCo：`mujoco-state-refresh-v2/restart-handoff-20261024-1411-v2.json`
（同一 expansion 根目录，SHA256 `bbdca4d63fd7fae80be6df39d7c101cae3918796ba5011ff770a3f6e8af287a5`）。
Panda Isaac 新正式 20/20 通过，RoboTwin Isaac 新小批 2/2、双审计通过，GPU 已释放。
小批 worker 124.8435 秒；原正式预算 3,600 秒/50 候选/8 GiB 可在恢复时重新核定，尚未运行。
保留五项旧证据的纯 CPU 链审计也通过，历史 worker 摘要不回写。
完成第七项后才做主线对齐、身份比较、全回归与构建、恢复相应门禁。
三项曾撤销的 MuJoCo 门禁仍关闭，Portable 采集还依赖其恢复。

## 恢复顺序和资源边界

1. 先读本记录、各分支说明和原始暂停索引；检查 status/diff/cached/worktree/近期提交。
   不覆盖在途文件，不改历史报告，不拼接不完整正式批次。开始新运行前复核剩余磁盘和活动进程。
2. 优先定位 LIBERO 成功不一致；其他独立任务可继续。GPU 串行交接：RoboTwin Isaac 正式批、
   后续 Portable 采集、Simpler 小批与正式，以及剩余 RoboTwin 专家矩阵按新的有限计划安排。
3. RoboCasa 两个 CPU llvmpipe 通道可继续剩余小批/正式；先确认保存态审计和绑定审计都通过。
   本次冻结树不因 main 合入采集而回写；需要 rebase 时先确保无 worker 和其他依赖分支占用。
4. 每个完整单元验证后按仓库约定 ff-only 合 main、合后检查、清理完成分支。
   常驻服务升级需保留现有用户记录并做前后比对。

磁盘实际数据全部保留。暂停时没有继续运行的未来额度消费；恢复须重新核预算：
RC 协调上界 44 GiB；RoboTwin Isaac 正式请求 8 GiB，保守三副本 24 GiB；Portable 两必需批次
各 2 GiB、三副本共 12 GiB。历史 RT 矩阵约 40.3 GiB 是经验估计而非上限，暂停期间释放。
LIBERO 下一阶段 12 源缓存约 7.739 GiB、输出保守 47.25 GiB，尚未批准/启动；不能同时承诺超出
可用空间。始终保持至少 220 GiB 空闲安全底线，来源下载与三份运行/发布副本分别计入。

剩余总范围仍包括所有 benchmark 的逐任务专家/来源覆盖、各配方正式批量、扩增与跨引擎绑定，
以及真实 VR/真机、多 GPU/多节点和生产数量目标。外部设备/节点缺失与软件未完成分开记录，
不会用预检、接口测试或小批结果代替全部验收。

暂停前主机核验：本任务 generation/capture worker、validator、保存态审计进程均为 0，
NVIDIA compute-apps 为空；v2/v3 STOP 均保留。常驻平台服务保持运行。

## 2026-10-25 接续更新：七项引擎配方已完成

以上仍是暂停时的历史快照。恢复后，冻结 `af0592c` 的 RoboTwin Isaac 使用独立新输出
`mujoco-state-refresh-v2/isaac-robotwin-formal20-resumed-20261025-v1/`，在原
3,600 秒／50 候选／8 GiB 预算内完成正式 20／20，双独立审计通过；worker 用时
1,173.14 秒，全部验收进程退出后已明确交还 GPU，没有自动启动 Simpler 或专家矩阵。

七项当前绑定现均具备小批 2 条和正式 20 条；对齐主线 `caf0b1b` 后，1,189 项完整回归、
构建和身份/目录对比通过。三项 MuJoCo 门禁据新完整证据恢复，四项 Isaac 换为当前身份
证据；历史报告、暂停索引、STOP 和失败输出不变。LIBERO 六项与 RoboCasa 四项关闭状态、
三项原生采集门禁保持原值。Portable 采集仍需自己的独立验收，不能用这七项替代。

后续进度以[本次重验记录](../../validation/validation-generation-mujoco-state-refresh-20261025.json)
和[推进账本](../../progress/data-generation-progress.md)为准；旧表格中的 6／7 和原分支 SHA 不再代表当前完成度。
