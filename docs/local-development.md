# 本地开发与验收

## 当前阶段

先在单台开发机上实现可用平台：React 工作台、FastAPI 管理 API、SQLite 运行记录、受控 subprocess 仿真进程及可查看的日志/结果。Kubernetes、PostgreSQL、生产 OIDC、集群资源配额是后续集群阶段的工作，不作为本地启动前置。控制面不导入原生仿真器，用户不能提交任意代码、命令或 import 路径。

## 启动与文件

从项目根执行：

```bash
./scripts/setup_local.sh
./scripts/run_local.sh
```

工作台默认位于 [http://127.0.0.1:8080](http://127.0.0.1:8080)，仅面向本机开发。平台 Python 环境在 `.venv/`。持久化内容位于 `.local-data/`，包括 SQLite 数据库、运行日志和结果；停止服务不会删除这些文件。原生仿真环境单独配置，Isaac Sim 6.2 的隔离安装可放在 `.runtimes/isaacsim-6.2/`，已有其他版本不就地升级。

setup脚本需要Python3和Node.js 22或更新版本；优先用已安装uv准备Python依赖，再构建React前端。`SIM_PLATFORM_PORT`可覆盖默认8080，`SIM_PLATFORM_DATA`可指定本地数据目录。默认数据库是 `.local-data/platform.sqlite3`，每次运行的spec、worker日志和result位于 `.local-data/runs/<run_id>/`。

可选隔离运行时安装入口如下；只按需要安装对应环境，Isaac Sim不是工作台启动前置：

```bash
./scripts/setup_runtimes.sh cpu
./scripts/setup_runtimes.sh robosuite
./scripts/setup_runtimes.sh maniskill
./scripts/setup_runtimes.sh isaacsim-6.2
```

该脚本需要uv，安装目录分别为 `.runtimes/cpu/`、`.runtimes/robosuite/`、`.runtimes/maniskill/`、`.runtimes/isaacsim-6.2/`。安装结束后在设置/系统页面刷新检查；安装命令退出成功不能替代真实任务启动。设置页允许本机管理员为已登记runtime指定Python可执行文件的绝对路径，运行请求本身只接受已注册任务/后端/策略ID。

Isaac Sim 首次启动需要接受 NVIDIA Omniverse 许可协议；新的安装环境会单独提示。安装脚本不代替使用者接受许可。确认接受后可以在运行服务的终端设置 `OMNI_KIT_ACCEPT_EULA=YES`，或在该解释器首次交互导入时按官方提示确认。

ManiSkill安装使用Python3.12，先从官方PyTorch CPU索引安装`torch==2.7.1+cpu`，再按 `runtime-specs/maniskill/requirements.txt` 固定依赖版本。通过的组合为ManiSkill3.0.1、SAPIEN3.0.3、Gymnasium1.4.0；不覆盖已有conda环境。当前执行固定为Panda、`pd_joint_delta_pos`、`obs_mode=state`、`sim_backend=physx_cpu`、`render_backend=none`。此状态模式不要求GPU图像渲染；渲染或GPU并行能力须另行验收，见[官方安装说明](https://maniskill.readthedocs.io/en/latest/user_guide/getting_started/installation.html)。

使用工作台时先查看目录中的依赖和运行状态，再选择 benchmark、任务、运行时/物理后端和检查参数。提交后查看状态及日志；运行失败应保留原始错误和输出，取消需要停止整个执行进程组。服务重启后未完成的运行须标为中断，不根据旧PID继续显示运行中。

`embodied_platform_v0_6_1/` 的 `make mock` 只用于历史合同联调，与根目录本地平台不同。两者默认都占8080，不同时启动。SQLite实现可验证本地记录持久化，但不覆盖PostgreSQL并发事务或K8s协调器验收。

本地API版本为 `0.8.0-local`、前缀 `/api`，包括health、benchmarks、system、runs、logs、cancel和settings，完整字段见[服务生成的OpenAPI](http://127.0.0.1:8080/docs)。这是本地阶段接口，不是0.6.1 `/v1/projects/{project_id}` 的兼容实现；模型注册、数据生成/导入和训练gRPC等仍按旧合同推进后续工程。

## Benchmark、运行时和物理后端

三个概念分别登记：benchmark定义任务和评价协议；runtime固定执行框架、版本和启动器；physics_backend固定实际物理解算后端。一次运行保存完整选择、版本和参数，不在故障恢复时自动切换。

当前环境检查目录包含Classic Control、MuJoCo Locomotion、robosuite、ManiSkill和Physics Lab；LIBERO仍是待接入入口。2026-10-22实测ManiSkill的PickCube-v1、PushCube-v1各两回合、每回合20步随机动作，完成原生reset/step、结果写入和资源关闭；任务success均为false，环境执行通过不表示任务策略成功。Physics Lab的落体/接触场景用于验收MuJoCo、Isaac Sim6.2/PhysX及Newton执行路径，不等价于同一个机器人策略benchmark已经跨引擎通过。下表是原生基准和正式可移植任务的接入规则，不表示这些条目均已在本机完成。

| 类型 | 绑定规则 | 开放运行条件 |
|---|---|---|
| LIBERO 原生基准 | LIBERO/robosuite/MuJoCo版本及任务资产固定 | 原生依赖、BDDL、初态与任务启动均通过检查 |
| ManiSkill 原生基准 | ManiSkill/SAPIEN及原生控制、观测模式固定 | 当前开放PickCube/PushCube的CPU状态模式；图像模式另验Vulkan和渲染 |
| Isaac Lab 原生任务 | Isaac Lab源码revision、Isaac Sim版本、physics配置固定 | 精确版本和所选任务/后端启动验证通过 |
| 可移植任务 | 同一TaskRelease下选择一个已验证binding | 目标任务、机器人、控制器、运行时、物理后端、用途全部匹配 |

Isaac Sim目标固定6.2.0；PhysX和Newton分别登记，不因其中之一能启动就宣布另一个也可用。NVIDIA的[6.2发布说明](https://docs.isaacsim.omniverse.nvidia.com/latest/overview/release_notes.html)记录了Newton 1.6.1及PhysX更新。这些上游事实不能代替本机任务验证。

若接入Isaac Lab，NVIDIA[安装指引](https://build.nvidia.com/playbooks/isaac/instructions)给出的6.2候选是 `release/3.0.0` 上的 `4b081ff69eee56bb65137b762f2d265eb92ec36e`；旧 `v3.0.0-EA` 针对6.1。该指引含aarch64硬件路径，本机安装需按实际架构选择，不能逐字照抄。

目录状态至少区分“登记存在”“依赖可发现”“进程启动通过”和“任务验证通过”。有适配器且依赖满足时可以先提交标记为环境检查的运行，取得首次实测证据；未通过任务验收不得发布正式评分/生成能力。版本不符、依赖未安装、功能尚未实现时显示实际原因；Python包存在或GPU可枚举都不足以证明任务可运行。受限执行环境可能无法读取GPU设备，诊断必须区分权限限制与宿主驱动状态，不能仅凭一次受限探测失败判定驱动损坏。

## 环境检查与正式模型评测

环境检查可使用注册的随机动作或脚本策略，验证初始化、reset、step、图像/状态读取、终止与清理。运行记录必须标识这类用途；即使任务返回success，也不能作为某个已注册模型的正式benchmark成绩。

正式模型评测仍要求固定真实检查点、模型manifest、PolicyIO golden、案例清单及评价协议。环境与策略使用独立进程，经gRPC获取动作；环境负责物理推进和评分，策略负责历史、预处理和动作chunk。首个本地正式评测完成前不得把环境检查页面或toy数据宣称为模型平台已验收。

首版每个TaskRuntime只持有一个环境；需要多个环境时由Worker维护固定env_ids的实例池。原生GPU向量化适配是后续ADR，需要验证唯一物理推进、subset reset、DONE观测缓存和部分失败，不在单环境接口中隐式推进整个batch。

评测warmup固定不占 `max_control_steps`。预热完成后以当前观测作为obs[0]，评分步数从0开始；warmup不累计reward或成功保持计数，单独留日志。评分transition仍严格T个动作、T+1帧观测。原生参考runner对照需同时记录warmup步数、评分步数与总物理步数。

## 本地里程碑

| 阶段 | 可检查的完成条件 |
|---|---|
| L0 平台启动 | setup/run脚本成功，浏览器能打开工作台，API可访问 |
| L1 持久化和进程 | 创建、运行、日志、取消和结果落盘；重启后记录保留，未完成运行不假装仍在执行 |
| L2 首个真实环境 | 一个已固定版本的真实任务完成reset/step/终止；保存实际运行结果，明确为环境检查 |
| L3 多benchmark/后端 | 第二个原生benchmark独立运行；可选后端仅开放已验证组合；Isaac Sim6.2精确版本单独验收 |
| L4 正式模型链路 | 真实checkpoint＋独立策略进程＋固定案例通过原生参考对照，结果含模型与运行时身份 |

原生引擎未准备好不阻塞L0/L1，但L2–L4不能用Mock替代。完整集群V1继续执行[真实系统发布门](../embodied_platform_v0_6_1/docs/integration_gates.md)及P/SP/PKG门禁。

## 修订证据

`embodied_platform_v0_6_1/validation/`与`SHA256SUMS.txt`保留历史内容。此次修改的代码和文档须记录新的测试结果；不回填旧报告，不重新生成旧摘要来掩盖版本变化。PostgreSQL参考迁移按001→002→003→004执行，004补充验证/导入作业生命周期并升级发布不可变性保护；这些SQL尚需真实PostgreSQL验收。

## 画面与录像

新增 `capture_mode=none|preview|video`。前端默认 video，API默认 none 兼容旧客户端；详细原生画面、模拟时间、预算、取消和验收规则见[可视化说明](visualization.md)。上述最初状态模式的历史验收记录仍保留；现在 ManiSkill 可通过 SAPIEN GPU 相机读回 RGB，CPU PyTorch 环境无需变更。
