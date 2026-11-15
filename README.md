# 具身仿真平台 · 本地工作台

当前版本 **0.11.0-dev**。平台管理 **RoboCasa、LIBERO、RoboTwin、ManiSkill、SimplerEnv** 的原生任务、独立运行环境、执行记录、预览和录像，并接入 **RoboDojo** 原生评测。新版六基准评测仍在完整验收中，逐项范围与缺口见[验收清单](docs/guides/native-evaluation-acceptance.md)。

## 工程结构

| 位置 | 内容 |
|---|---|
| `local_platform/` | 当前后端、调度、仿真与模型适配器 |
| `apps/web/` | React 工作台 |
| `config/requirements/`、`config/runtime-specs/` | Python 依赖、基准与模型版本及任务清单 |
| `contracts/`、`tests/` | 接口协议与平台回归测试 |
| `scripts/setup/`、`scripts/validation/`、`scripts/dev/` | 安装、验收与开发工具 |
| `docs/`、`docs/validation/` | 说明文档与 JSON 验收报告 |

工程仅使用上表中的当前路径。虚拟环境、第三方源码和补充包分别放在 `.runtimes/envs/`、`.runtimes/sources/`、`.runtimes/overlays/`；独立资产归入 `.runtimes/assets/`，安装包和下载暂存分别归入 `.cache/wheels/`、`.cache/downloads/`。环境之间不借用彼此的包；固定 Python 基底、源码与资产按职责管理。构建缓存、模型权重和历史记录保留，重复缓存只有逐文件核对一致后才去重。涉及模型运行身份的变更必须按正式流程验证。当前布局、离线复用和恢复方法见[环境独立性](docs/guides/runtime-layout.md)，数据边界见[工程目录](docs/project-layout.md)，日常协作见[Git 版本管理](docs/version-control.md)。

## 当前基准目录

| Benchmark | 固定接入范围 |
|---|---|
| RoboCasa365 | 365 个官方注册任务，原子与复合任务；pretrain / target 划分 |
| LIBERO | Spatial、Object、Goal、90、10，共 130 个任务；官方初始状态 |
| RoboTwin 2.0 | 50 个双臂任务；clean / randomized 配置 |
| ManiSkill 3.0.1 | 53 个正式任务；排除 21 个控制测试、空环境及无成功判据的场景模板 |
| SimplerEnv | 25 个官方便捷预设及 47 个底层原生场景条目，另支持 437 个官方环境参数预设；不能把这些入口相加称为独立任务数 |

完整任务名称、套件、原生 ID、时长及上游身份记录在 `config/runtime-specs/<benchmark>/tasks.json`。ManiSkill 2 软体任务不属于 ManiSkill 3.0.1 的这份发布清单。

Classic Control、MuJoCo Locomotion、独立 robosuite 小任务、Physics Lab、Isaac Cartpole 已从活动目录和新运行入口移除；倒立摆 CEM 训练、线性权重导入及执行实现已删除。新版评测按具体检查点登记 π0.5、GR00T N1.7、OpenVLA-OFT、Octo 和 PPO 的原生组合；LIBERO专用权重不再作为跨基准实验能力展示。旧运行及验收记录仅作历史证据。

## 启动与安装

```bash
./scripts/setup/setup_local.sh
./scripts/run_local.sh
```

打开 [本地工作台](http://127.0.0.1:8080)。控制面使用 React、FastAPI、SQLite；原生仿真在各自独立 Python 进程运行。当前实例的数据库、运行结果和媒体默认保存在 `.local-data/platform/`；隔离实例可显式设置 `SIM_PLATFORM_DATA`。共享官方源、维护账本和历史验证资料使用 `.local-data/` 下各自目录，见[数据保留与运行实例](docs/guides/data-retention.md)。

安装上述五套通用基准的独立环境和运行资产（不下载训练示范数据）：

```bash
./scripts/setup/setup_benchmarks.sh all
```

也可以将 `all` 替换为 `robocasa`、`libero`、`robotwin`、`maniskill` 或 `simpler` 单独安装。各基准的源码、依赖和资产要求不同；安装失败会明确保留错误，不以目录存在代替执行通过。已有源码版本不同的 checkout 不会被静默重置。详情见 [五套基准接入说明](docs/benchmarks/benchmarks.md)。RoboDojo采用独立的锁定源码、资产和策略安装，见[原生接入说明](docs/benchmarks/robodojo-native-readiness.md)。

## 使用

- **资产与场景**：管理固定资源版本、实际文件及完整依赖包；支持 [MJCF/URDF 原生检查与 GLB 交互预览](docs/guides/asset-inspection.md)，并提供有边界的 Panda 模板编辑和试运行。
- **场景编辑**：在[组合编辑器](docs/guides/scene-composition.md)中添加、替换和摆放固定资产，编辑相机、灯光和物理，保存新版本并实际编译 MuJoCo 场景；任务资格独立验证。
- **组合任务**：从固定场景创建[完整 Panda 推物任务](docs/guides/composed-tasks.md)，保存真实积分初态、精确恢复并记录接触推动与任务判据；属于配置试运行，不计为模型评测成绩。
- **Benchmark**：查看固定版本的完整任务清单、套件、依赖与资产状态。
- **创建运行**：按套件筛选和搜索任务，使用任务原生默认配置，设置回合、步数、种子与画面采集。
- **整套运行**：一次冻结所选套件的全部任务，按各任务默认时长排队；可查询、取消并查看每项结果。任何选定任务未就绪时整套拒绝，不静默跳过。
- **画面与结果**：原生预览、逐回合 MP4、回放、下载、日志、配置和执行身份。
- **运行记录管理**：默认每页 10 条，可切换 20 / 50 条，支持全量历史搜索与状态筛选；环境和模型批次内的任务也按页显示。已结束的运行可通过删除按钮清理，确认后同步删除本地日志、媒体、结果及运行记录。执行中或尚在收尾的运行不能删除；所属批次保留原计划规模并标记已清理数量，不再生成完整汇总成绩。历史数据由用户手动选择删除，不按时间自动清理。
- **模型评测**：选择固定检查点与官方参考或自定义方案，经兼容性核验后冻结并提交各基准原生执行。展示配置进度、原生日志、案例结果及对应录像；失败或取消配置显式重试，保留旧尝试。原生evaluator负责控制与评分规则，READY、完整执行、读回及官方成绩可比分别记录。支持范围见[算法与原生接口](docs/guides/generic-policy-io.md)。
- **数据合成**：按已验证的任务／方法／后端配方冻结计划，运行脚本专家或示范扩增，记录候选拒绝、预算、取消与重试。支持 ManiSkill / RoboTwin 原生专家适配，以及独立 Panda 推方块任务在 MuJoCo / Isaac Sim 的脚本和扩增；逐任务实际开放范围见页面覆盖表。
- **数据集**：独立保存带来源和划分的无损轨迹，导入人工示范 ZIP、下载数据、逐帧查看真实 RGB。数据合成不复用评测短步通过状态；全任务与跨引擎覆盖仍需逐项实现和验收。详见[数据合成与示范扩增](docs/guides/data-generation.md)。

任务的“可提交”表示通过当前依赖、源码及资产准入检查；全量原生执行证据与模型成绩分别记录。随机/零动作运行和套件批次是环境检查，不能作为模型排行榜成绩。RoboCasa 固定上游版本中 48 个注册任务没有公开的对应评测 horizon 映射，目录标记 `protocol_available=false`。

本地 API 前缀 `/api`，可查看 [API 文档](http://127.0.0.1:8080/docs)。`/api/batches` 提供环境套件检查；`/api/protocol-plans` 管理版本化评测方案，各基准的 `*-executions` 接口负责原生执行、尝试和证据。固定资源实例评估使用 `/api/resource-evaluation`。平台采用本机执行队列，恢复与重试遵守各冻结原生合同；需要保持连续RNG的序列从规定的首例重跑。接口分工见[协议目录](docs/guides/evaluation-protocol-catalog.md)和[算法接口](docs/guides/generic-policy-io.md)。

## 验证与历史证据

当前代码的[完整平台回归](docs/validation/validation-evaluation-final-platform-regression-20261113.json)为8170通过、0失败、1个环境限定模块跳过，另有同代码独立环境补验；[前端295项、构建与真实失败页验证](docs/validation/validation-native-empty-failure-ui-20261113.json)已完成。原生完整评测及资格缺口见[验收清单](docs/guides/native-evaluation-acceptance.md)。以下保留历史接入记录，不作为新版通过依据。

逐项原生检查已覆盖 [RoboCasa365 全量](docs/validation/validation-benchmarks-robocasa.json)、[LIBERO130 全量](docs/validation/validation-benchmarks-libero.json)及 [SimplerEnv 72 个入口](docs/validation/validation-benchmarks-simpler.json)。[ManiSkill 验收](docs/validation/validation-benchmarks-maniskill.json)记录 48/53 个任务及真实 CUDA 物理/视觉执行证据，另 5 个任务的官方资产源故障。[RoboTwin 验收](docs/validation/validation-benchmarks-robotwin.json)记录 5 个 clean 几何任务，余下任务仍需完整物体及背景资产。[HTTP 验收](docs/validation/validation-benchmarks-http.json)覆盖五套基准各一个原生任务、真实预览和完整批次提交。短步运行只验证接入可执行性，不是机器人任务完成成绩。

```bash
.venv/bin/python -m pytest -q
cd apps/web
npm run build
npm test
```

[原公开 VLA 验收](docs/guides/vla-models.md)、[三个模型同案例证据](docs/validation/validation-vla-same-case.json)保留原始身份和结果。完整模型与任务兼容性以相应协议及真实运行证据为准。

[历史跨基准真实模型验收](docs/validation/validation-model-benchmark-integration.json)记录三套原权重重新验证，以及 π0.5 在五套基准、OFT 在 ManiSkill、GR00T 在 Simpler 的七次真实短闭环。每项仅执行两条原生命令，校验动作证据和视频完成状态；这是接入验收，不是任务能力或全套件成绩。

[资产更新后的复查](docs/validation/validation-model-benchmark-assets-refresh.json)：RoboTwin clean/randomized 各 50 项已通过资产准入，三套模型完成新资产下的三次真实短闭环；固定种子初始化失败单独保留。该次记录中ManiSkill还有5项缺资产；记录中的准入与页面状态仅对应当时身份，当前资格须重新核验。

[通用协议迁移验收](docs/validation/validation-generic-policy-io.json)：644 项测试通过；三模型重新验证且权重未变；三算法 × 五 Benchmark 的 15 项真实两步闭环及动作记录、视频校验全部通过。另有 8 个原生探针覆盖夹爪、相机和规划拒绝。跨机器人映射仍属实验性适配，不代表全任务成功率。

早期设计、合同联调、SDK 与集群参考工程已于 2026-11-01 从工作树退役，保留在 Git 检查点 `checkpoint/2026-11-01-before-residue-cleanup`，查阅和恢复方法见[历史参考工程退役](docs/records/2026-11/project-layout-history.md#历史参考工程退役)。旧基线训练、控制任务及物理测试文档继续作为历史证据，不代表当前活动目录。
