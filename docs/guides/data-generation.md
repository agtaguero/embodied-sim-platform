# 原生数据合成

在「数据合成 → 新建生成」可以用原生配方生成轨迹，也可以选择[遥操采集](data-capture.md)进入实时操控台。
自动配方支持 Benchmark 的原生专家脚本/策略、示范回放和官方示范扩增。
数据集卡片与详情按采集清单或冻结配方显示轨迹来源。导入与组合数据可在回放时查看所选轨迹记录的来源。
官方存在、平台已接入、当前环境已验收分别展示，配方登记不等于已取得生产准入。
按任务查询的实际范围见 `config/generation-workbench/native-methods.json`，各基准差异见[基准目录](../benchmarks/benchmarks.md)。

启用 Kubernetes 配方发布后，能力索引和新建生成页共用同一进程内按分钟缓存的
已发布目录。首次查询读取当前发布版本及其验收证据，轮询保留实际检查时间。
输入准备完成只表示依赖可用。当前执行身份的原生验收和官方导出读回有效时，
才展示该版本的成功条数和目标差额。索引不会启动本机扫描或提交任务，创建计划
和执行时依旧独立核验。

单机工作台的配方预检、作业进度、批次、历史回放与训练格式下载见[浏览器联调验收记录](../validation/synthesis-workbench-20261120.md)。

## 配置、执行与发布

选择任务、机器人、方法和后端，设置成功轨迹目标、候选次数、时间、步数和输出预算。
任务选择器分别列出普通生成和原生验收的配方数。如果只有登记声明，页面提示资格待预检。
如果普通生成配方数为零，但有可验收配方，可以从第一步直接配置原生验收。预算无效时相应字段会提示允许的范围，
其中最多尝试候选须覆盖目标轨迹数，且不超过 10,000 条。需要选择数据集的示范重放配方会先提示选源，
选好后再按该数据集的示范数收紧预算上限。未选源时不能进入预检。
预检后冻结计划，worker 核对身份再生成；候选经读回质检，只有合格成功轨迹进入发布数据集。
达到目标为 READY，有成功轨迹但不足目标为 PARTIAL，没有合格轨迹为 REJECTED。
任务失败、执行异常和停止原因分开记录，不能为了凑目标自动改变输入或成功判据。

`DATASET` 要求当前配方具有匹配身份的证据。首次验收或身份变化使用
[NATIVE_VALIDATION](native-synthesis-validation.md)，再执行官方导出读回与登记。
仓库基线位于 `config/generation/capability-gate.json`，新证据保存在当前实例数据根；
`docs/validation/validation-generation-capabilities.json` 是历史索引，不作为新证据写入目标。

配方向导和批量原生验收的显式刷新由接受请求的 API 实例返回 `catalog_status.explicit_refresh` 回执。状态查询
以同一个回执 ID 和 `completed_at` 确认完成，等待期间保留已读目录。其他副本的目录 revision 只用于
该副本的快照读回。长期读不到原回执时，界面保留已读目录并提示暂未确认结果。
结果为 `partial` 时更新可读配方，保留缺失证据的说明，完整证据检查时间 `checked_at` 仍为空。
回执记录刷新检查何时结束，冻结和执行仍按当前身份逐项复核。

批次/生产计划复用冻结的单项计划，管理整体预算、派发与进度；保存不等于启动。
批次并发数不保证跨服务互斥，资源模式以[执行容量](local-execution-capacity.md)为准。
取消、失败和重试保留原尝试，发布前再次核对当前身份与来源引用。

生成任务可以按类型、名称或 ID、执行状态和归档范围组合筛选。筛选先于分页。
「全部任务」和「生成批次」默认显示全部归档状态。选「未归档」会隐藏已归档批次，保留普通作业。
选「已归档批次」只显示归档记录。统一列表使用 `GET /api/generation-tasks`，可传 `archived=false` 或 `archived=true`。
需要批量读回成员、预算和容量的客户端可用 `GET /api/generation-batches` 查询完整批次记录。
批次和单个作业共用任务列表。从详情返回会恢复原筛选和页码。窄屏任务卡片直接显示状态、产量和产物入口。
作业详情的运行日志显示最近 500 条。需要逐页读取时，请从 `GET /api/generations/{job_id}/logs?cursor=0`
开始，将响应中的 `cursor` 用于下一次请求，每次最多返回 2,000 条。可选参数 `tail` 取 1 至 2,000，
只取游标之后最新的指定条数，仍按写入顺序返回。

## 官方来源与回放

SOURCE_REPLAY 使用固定的官方源，在当前原生环境中重放并重新判定成功，重新采集观测。
它不增加独立原始示范，不凭源数据成功标签直接发布。候选数受有限来源数约束。
MimicGen 使用冻结的官方源池，资产、源描述和任务绑定都进入身份。
官方原文件获取与导入是[数据管理](data-assets.md)操作，不属于新增合成能力。

跨引擎移植、自研几何专家、自研对象参考系扩增与 Portable 自动合成已退役。
Portable MuJoCo 仍用于部分资源功能和[手动采集](data-capture.md)，不属于 Benchmark 原生合成。

## 数据合同

每个数据集包含 `manifest.json` 和 `episodes/<candidate_id>.json/.npz`。
JSON 记录 profile、provenance、quality、源家族、划分及数组摘要；NPZ 使用无损压缩，读取禁用 pickle。

| 数组 | 长度 | 语义 |
| --- | --- | --- |
| `obs__*` | T+1 | 实际 RGB 与本体观测 |
| `state__*` | T+1 | 仿真特权状态，默认不作为策略输入 |
| `command__*` | T | 实际控制命令，与测量状态分开 |
| `rewards`、`terminated`、`truncated` | T | 奖励及终止/截断；终止标记仅允许在末转换 |
| `sim_time_ns` | T+1 | 从 0 开始的 int64 仿真时间；RoboTwin 官方动作边界允许同一时刻两次采样，其他配方严格递增 |

profile 明确关节顺序、单位、参考系、四元数顺序、相机及频率，不能按数组长度猜测控制语义。
早期 ManiSkill 完整求解轨迹另存 T 个布尔 `success`。该 profile 的 `terminated` 和 `truncated`
记录每一步的原生信号，求解器可能继续执行。原样 HDF5 和 LeRobot 的 `native.*` 保留这些值。
`iter_transitions` 的终止与截断、robomimic 的 `dones` 仅在末转换反映回合结束。
RoboTwin 官方阶段二以当前采样帧为状态、下一采样帧为动作；机械臂关节字段来自驱动目标。历史密集驱动轨迹按其冻结 profile 读取。
每个新 RoboTwin 回合的 NPZ 用一维 uint8 数组 `episode__robotwin_joint_path` 保存原生双臂路径文件；
该字段按回合存储，随原始数据和 LeRobot 溯源副本导出。
写入、发布和读取接口位于 `local_platform/data_assets/dataset.py`，训练侧可使用
`iter_transitions(dataset_directory)`，不从 MP4 反解观测。

源与派生轨迹继承 `source_family_id` 和 TRAIN/DEV 划分，TEST 禁止扩增。
按实际内容识别同源，改名、重导入或组合不能跨划分。导出与保留规则见[数据资产](data-assets.md)。

## 验证与维护

原生验收在独立数据根执行，协调设备，不修改其他任务的数据库或环境。
`scripts/validation/validate_generation_native.py` 检查原生轨迹，
`validate_generation_capability.py` 检查冻结计划、worker、候选账本与发布。
正式准入要求当前身份的真实成功数据及[官方 LeRobot 读回](../lerobot-export.md)。
开发回归与文档中的历史报告不能代替该流程。
