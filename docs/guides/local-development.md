# 本地开发与验收

当前工程分区见[工程目录与路径约定](../project-layout.md)。前端位于 `apps/web/`，测试位于 `tests/`，运行规格位于 `config/runtime-specs/`；旧入口已撤销。本文的命令按当前路径展示，历史测试结果和原始 JSON 证据保持原样。

> 历史说明：0.11 已收敛为五套机器人基准，前期控制任务与倒立摆训练入口已移除。当前安装及目录以[五套基准接入说明](../benchmarks/benchmarks.md)为准；下文的 0.10 实现、旧安装命令和验收描述属于历史资料。2026-10-23 已撤除旧 Isaac Sim 安装和 Cartpole 资产，OFT 使用的 IsaacLab Python 环境及构建缓存继续保留，见[退役功能文件清理](../records/2026-11/project-layout-history.md#退役功能文件清理)。

## 0.10 阶段实现记录

当前 `0.10.0-dev` 在单台开发机提供 React 工作台、FastAPI 管理 API、SQLite 运行/模型记录，以及受控 subprocess 仿真、训练和策略进程。已有真实模型注册、CEM 训练和独立 gRPC 评测链路，详见[模型训练与评测](model-training.md)。三种公开 VLA 的安装、原生 LIBERO 评测入口和当前验收边界见[公开模型集成](vla-models.md)。Kubernetes、PostgreSQL、生产 OIDC、集群资源配额是后续集群阶段工作，不作为本地启动前置。控制面不导入原生仿真器或加载模型权重，用户不能提交任意代码、命令或 import 路径。

## 启动与文件

从项目根执行：

```bash
./scripts/setup/setup_local.sh
./scripts/run_local.sh
```

工作台默认位于 [http://127.0.0.1:8080](http://127.0.0.1:8080)，仅面向本机开发。平台 Python 环境在 `.venv/`。当前实例的持久化内容默认位于 `.local-data/platform/`，包括 SQLite 数据库、运行日志和结果；停止服务不会删除这些文件，目录职责见[数据保留与运行实例](data-retention.md)。原生仿真环境单独配置，Isaac Sim 6.2 的隔离安装可放在 `.runtimes/isaacsim-6.2/`，已有其他版本不就地升级。

setup脚本需要Python3和Node.js 22或更新版本；优先用已安装uv准备Python依赖，再构建React前端。`SIM_PLATFORM_PORT`可覆盖默认8080，`SIM_PLATFORM_DATA`可指定本地数据目录。默认数据库是 `.local-data/platform/platform.sqlite3`，每次运行的spec、worker日志和result位于 `.local-data/platform/runs/<run_id>/`；相对的 `SIM_PLATFORM_DATA` 按服务启动目录解析为绝对路径。0.10 阶段旧实例直接使用 `.local-data/` 根目录，不会自动迁移。

模型索引位于数据目录的 `models.sqlite3`，检查点在 `models/<model_id>/`。0.10 阶段的本地连续控制（CEM）训练入口已移除，`/api/training/jobs` 系列接口均返回 410；旧 `.local-data/training/<job_id>/` 只是历史资料。默认根 `.venv` 安装固定的 Gymnasium/MuJoCo、NumPy、gRPC、Protobuf 与 safetensors 依赖。私有 RPC 配置中的 token 和 endpoint 仅以属主可读（0600）文件交给子进程，不属于可下载模型产物。

以下是历史隔离运行时的安装入口；当前五套基准使用[基准安装说明](../benchmarks/benchmarks.md)中的命令。仅复原旧实验或重建共享依赖时才需要旧安装入口：

```bash
./scripts/setup/setup_runtimes.sh cpu
./scripts/setup/setup_runtimes.sh robosuite
./scripts/setup/setup_runtimes.sh maniskill
./scripts/setup/setup_runtimes.sh isaacsim-6.2
./scripts/setup/setup_libero.sh
```

该脚本需要uv，安装目录分别为 `.runtimes/cpu/`、`.runtimes/robosuite/`、`.runtimes/maniskill/`、`.runtimes/isaacsim-6.2/`。安装结束后在设置/系统页面刷新检查；安装命令退出成功不能替代真实任务启动。设置页允许本机管理员为已登记runtime指定Python可执行文件的绝对路径，运行请求本身只接受已注册任务/后端/策略ID。

LIBERO 使用独立脚本，在 `.runtimes/libero/` 安装 Python 3.10、robosuite 1.4.0、MuJoCo 2.3.7、CPU PyTorch 2.2.2；源码在 `.runtimes/libero-source/` 固定为 `8f1084e3132a39270c3a13ebe37270a43ece2a01`。脚本校验已有 checkout，不静默重置不同 revision。依赖见 `config/runtime-specs/libero/requirements.txt`，源码及资产摘要见 `config/runtime-specs/libero/source.json`。可用 `LIBERO_SOURCE_REPOSITORY` 指定同一 revision 的来源仓库。每次运行使用隔离的 LIBERO 配置目录，不修改用户已有 LIBERO 配置。

Isaac Sim 首次启动需要接受 NVIDIA Omniverse 许可协议；新的安装环境会单独提示。安装脚本不代替使用者接受许可。确认接受后可以在运行服务的终端设置 `OMNI_KIT_ACCEPT_EULA=YES`，或在该解释器首次交互导入时按官方提示确认。

ManiSkill安装使用Python3.12，先从官方PyTorch CPU索引安装`torch==2.7.1+cpu`，再按 `config/runtime-specs/maniskill/requirements.txt` 固定依赖版本。通过的组合为ManiSkill3.0.1、SAPIEN3.0.3、Gymnasium1.4.0；不覆盖已有conda环境。当前执行固定为Panda、`pd_joint_delta_pos`、`obs_mode=state`、`sim_backend=physx_cpu`、`render_backend=none`。此状态模式不要求GPU图像渲染；渲染或GPU并行能力须另行验收，见[官方安装说明](https://maniskill.readthedocs.io/en/latest/user_guide/getting_started/installation.html)。

使用工作台时先查看目录中的依赖和运行状态，再选择 benchmark、任务、运行时/物理后端和检查参数。提交后查看状态及日志；运行失败应保留原始错误和输出，取消需要停止整个执行进程组。服务重启后未完成的运行须标为中断，不根据旧PID继续显示运行中。

0.6.1 合同联调 Mock 已于 2026-11-01 随历史参考工程退役，需要查阅时按[历史工程恢复说明](../records/2026-11/project-layout-history.md#历史参考工程退役)从 Git 检查点导出。当前 SQLite 实现可验证本地记录持久化，但不覆盖 PostgreSQL 并发事务或 K8s 协调器验收。

本地 API 版本为 `0.10.0-dev`、前缀 `/api`，包括 health、benchmarks、system、runs、logs、cancel、settings、models、evaluations 和 training/jobs，完整字段见[服务生成的 OpenAPI](http://127.0.0.1:8080/docs)。新增 `GET /api/models/pretrained`、`POST /api/models/pretrained/{key}/validate` 和 `POST /api/models/{id}/cancel-validation`；模型安装完整性不等于已通过前向验证。训练环境实现 `DescribeShard`、`Reset`、`Step`、`GetCommandResult` 四 RPC；固定检查点评测走独立策略服务。本地 HTTP API 不是 0.6.1 `/v1/projects/{project_id}` 的兼容实现，完整集群资源生命周期、机器人可移植任务及合成数据/导入流水线尚未完成。

当前模型评测从前端固定方案创建，使用 `/api/protocol-plans`、
`/api/libero-executions` 及其他基准原生执行接口。旧快速计划、批次、模型兼容性查询
和直接模型评测提交接口已退役；`POST /api/runs` 只开放环境检查。
资源评测使用独立 `/api/resource-evaluation` 接口，仍保留其计划、执行及恢复能力。
共享策略通信和冻结身份校验继续使用，见[接入边界](../benchmarks/algorithm-benchmark-integration.md)。

运行环境、源码与 RPC overlay 分别位于 `.runtimes/envs/`、`.runtimes/sources/` 和
`.runtimes/overlays/`；各环境不得引用兄弟环境的包。安装优先复用缓存，具体命令以
[当前运行环境布局](runtime-layout.md)为准。上文旧版本说明不作为当前安装指引。
新版验收通过前端创建并执行固定方案；短闭环、历史报告及模型前向通过均不能替代
完整评测。当前完成项和未覆盖范围见[改造进度](../progress/native-modules-progress.md)。

## Benchmark、运行时和物理后端

三个概念分别登记：benchmark定义任务和评价协议；runtime固定执行框架、版本和启动器；physics_backend固定实际物理解算后端。一次运行保存完整选择、版本和参数，不在故障恢复时自动切换。

当前环境检查目录包含 Classic Control、MuJoCo Locomotion、robosuite、ManiSkill、Physics Lab、LIBERO-10 和 Isaac Lab Cartpole。2026-10-22 的 ManiSkill PickCube/PushCube 真实采样证据保留在历史验收记录中；任务 success 为 false 不影响其作为初始化/reset/step 检查的用途。Physics Lab 的落体/接触场景用于验收 MuJoCo、Isaac Sim 6.2/PhysX 及 Newton 执行路径，不等价于同一机器人策略 benchmark 已经跨引擎通过。

LIBERO 目录提供固定顺序的 10 个原生任务；UI 与 API 的 `init_state_index` 范围为 `0–49`。环境检查中每个回合使用选定官方初态，原生 5 个 settling/warmup 步不计入 `max_steps`、reward 或策略评分，控制频率为 20 Hz。`random`/`zero` 环境检查与原生相机采集已经验收，结果使用原生 BDDL `env.check_success`，不能称为训练模型的 LIBERO 成绩。真实 HTTP 录像例证位于 `validation-local/libero-http.json`。公开 VLA 使用独立评测入口，要求检查点真实前向验证通过；其协议采用 10 步预热和递增初态，详见[公开模型历史共同案例协议](vla-models.md#历史共同案例协议)。

下表是原生基准和正式可移植任务的接入规则，不表示这些条目均已在本机完成。

| 类型 | 绑定规则 | 开放运行条件 |
|---|---|---|
| LIBERO 原生基准 | LIBERO/robosuite/MuJoCo版本及任务资产固定 | 原生依赖、BDDL、初态与任务启动均通过检查 |
| ManiSkill 原生基准 | ManiSkill/SAPIEN及原生控制、观测模式固定 | 当前开放PickCube/PushCube的CPU状态模式；图像模式另验Vulkan和渲染 |
| Isaac Lab 原生任务 | Isaac Lab源码revision、Isaac Sim版本、physics配置固定 | 精确版本和所选任务/后端启动验证通过 |
| 可移植任务 | 同一TaskRelease下选择一个已验证binding | 目标任务、机器人、控制器、运行时、物理后端、用途全部匹配 |

Isaac Sim目标固定6.2.0；PhysX和Newton分别登记，不因其中之一能启动就宣布另一个也可用。NVIDIA的[6.2发布说明](https://docs.isaacsim.omniverse.nvidia.com/latest/overview/release_notes.html)记录了Newton 1.6.1及PhysX更新。这些上游事实不能代替本机任务验证。

已接入Isaac Lab，NVIDIA[安装指引](https://build.nvidia.com/playbooks/isaac/instructions)给出的6.2候选是 `release/3.0.0` 上的 `4b081ff69eee56bb65137b762f2d265eb92ec36e`；旧 `v3.0.0-EA` 针对6.1。该指引含aarch64硬件路径，本机安装需按实际架构选择，不能逐字照抄。

Isaac Lab 的原生 `Isaac-Cartpole-Direct` 已完成 PhysX / Newton 单独验收，并支持原生 RTX 预览和录像。运行 `./scripts/setup/setup_isaaclab.sh` 安装专用环境；其 Warp 固定 1.17，与 Physics Lab 的环境独立。每个后端均验证原生 300 步回合，以及录像开关前后轨迹一致。证据见 [Isaac Lab 验证](../../config/runtime-specs/isaaclab/validation.json) 与 [v0.9 集成验证](../validation/validation-v0.9.json)。只开放已验证的 Cartpole，不把其他 Isaac Lab 任务自动纳入支持范围。

目录状态至少区分“登记存在”“依赖可发现”“进程启动通过”和“任务验证通过”。有适配器且依赖满足时可以先提交标记为环境检查的运行，取得首次实测证据；未通过任务验收不得发布正式评分/生成能力。版本不符、依赖未安装、功能尚未实现时显示实际原因；Python包存在或GPU可枚举都不足以证明任务可运行。受限执行环境可能无法读取GPU设备，诊断必须区分权限限制与宿主驱动状态，不能仅凭一次受限探测失败判定驱动损坏。

## 环境检查与正式模型评测

环境检查可使用注册的随机动作或脚本策略，验证初始化、reset、step、图像/状态读取、终止与清理。运行记录必须标识这类用途；即使任务返回success，也不能作为某个已注册模型的正式benchmark成绩。

已完成本机验收的模型链路包括 `linear-tanh-v1` 连续控制基线：真实 safetensors 检查点经独立验证后置为 READY，再由独立策略进程通过 gRPC 给真实 MuJoCo 环境提供动作。环境负责物理推进与评分，控制面复核模型/协议身份、回合结果与汇总。固定平台协议为 `InvertedPendulum-v5` 的 10 回合 × 200 步、seeds `100000–100009`，成功表示在 200 步内没有原生 termination。这是平台定义的存活指标，不是 Gymnasium 官方 success 指标，不能作为 VLA 的验收证据。三套 VLA 的双相机输入、动作 chunk 和任务语言链路已经实现，但真实权重的本机验收状态单独记录。

训练器与原生环境也是独立进程，仅经训练四 RPC 交换观测/动作/回报；NumPy CEM 更新真实参数，训练 seeds 全部小于 100000。训练报告必须匹配本任务配置、RPC epoch 和权重 SHA，模型 READY 与训练 succeeded 在一个 SQLite 事务中发布。取消先提交则不发布检查点，发布已经完成则返回既有 succeeded；墙钟/采样预算耗尽导致失败，服务重启不自动重放训练或接续参数更新。使用和产物格式见[模型训练与评测](model-training.md)。

本地 CEM 训练固定一个原生环境槽；四 RPC 环境服务另有两个独立 CPU 环境槽的 batch 回归，覆盖 mask、subset reset 和 DONE 缓存。它不是原生 GPU 向量化，也不表示训练调度已支持多节点。原生 GPU 向量化适配仍需后续 ADR。

评测warmup固定不占 `max_control_steps`。预热完成后以当前观测作为obs[0]，评分步数从0开始；warmup不累计reward或成功保持计数，单独留日志。评分transition仍严格T个动作、T+1帧观测。原生参考runner对照需同时记录warmup步数、评分步数与总物理步数。

## 本地里程碑

| 阶段 | 可检查的完成条件 |
|---|---|
| L0 平台启动 | setup/run脚本成功，浏览器能打开工作台，API可访问 |
| L1 持久化和进程 | 创建、运行、日志、取消和结果落盘；重启后记录保留，未完成运行不假装仍在执行 |
| L2 首个真实环境 | 一个已固定版本的真实任务完成reset/step/终止；保存实际运行结果，明确为环境检查 |
| L3 多benchmark/后端 | 第二个原生benchmark独立运行；可选后端仅开放已验证组合；Isaac Sim6.2精确版本单独验收 |
| L4 正式模型链路 | 真实checkpoint＋独立策略进程＋固定案例通过原生参考对照，结果含模型与运行时身份 |

原生引擎未准备好不阻塞 L0/L1，但 L2–L4 不能用 Mock 替代。早期集群 V1 的真实系统发布门及 P/SP/PKG 门禁已随历史工程退役；可从检查点 `checkpoint/2026-11-01-before-residue-cleanup` 中的 `archive/embodied_platform_v0_6_1/docs/integration_gates.md` 查阅，恢复方式见[工程目录](../records/2026-11/project-layout-history.md#历史参考工程退役)。它们是后续集群设计的历史参考，不是当前本地平台的验收结论。

本地 L4 已有单个连续控制模型的训练、注册、独立策略评测及原生参考对照证据，见 [validation/validation-models.json](../validation/validation-models.json) 和 [validation/validation-model-reference.json](../validation/validation-model-reference.json)。该范围不能推广为全部机器人任务或完整集群 V1。

## 修订证据

历史工程的 `validation/`、`SHA256SUMS.txt` 和 PostgreSQL 参考迁移已保存在退役前 Git 检查点中。旧迁移顺序为 001→002→003→004，004 补充验证/导入作业生命周期并升级发布不可变性保护；这些 SQL 未经真实 PostgreSQL 验收，不属于当前 SQLite 初始化流程。当前修改须记录新的测试结果，不回填旧报告或重生成旧摘要来掩盖版本变化。

2026-10-22 在宿主环境执行 `.venv/bin/python -m pytest -q tests`，结果 **137 passed，24.11 秒**。其中 12 项新测试覆盖真实训练注册、发布与取消的提交边界、训练产物/配置/身份不匹配和排队期间代码或包漂移；另有正式评分、模型下载、策略 RPC 和训练四 RPC 等回归；新增 40 项目录测试覆盖源码资产、GPU、精确版本与后端插件的准入。唯一 warning 是 Starlette/httpx 的迁移提示。受限沙箱内 TestClient/gRPC 可能受网络权限影响，不能将其挂起误报为宿主功能失败。该测试记录与早先 HTTP 运行证据分开保留。

## 画面与录像

新增 `capture_mode=none|preview|video`。前端默认 video，API默认 none 兼容旧客户端；详细原生画面、模拟时间、预算、取消和验收规则见[可视化说明](visualization.md)。上述最初状态模式的历史验收记录仍保留；现在 ManiSkill 可通过 SAPIEN GPU 相机读回 RGB，CPU PyTorch 环境无需变更。
