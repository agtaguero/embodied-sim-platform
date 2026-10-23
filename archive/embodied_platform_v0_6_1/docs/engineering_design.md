# 具身仿真平台 V1｜工程开发基线 0.6.1

版本日期：2026-10-22。适用对象：前端、控制面、调度、引擎、策略、数据、训练 SDK、QA/SRE 团队。

**交付性质：工程设计、机器契约与 CPU 联调替身，不是已部署的生产平台。** 本版在0.6基础上增加生成器独立打包、按需安装与精确版本准入；继续执行正式评测策略和引擎分离，保留原生基准评测、可移植任务、多后端可选且单次固定引擎的边界。2026-10-22 补充本地开发阶段：以 React、FastAPI、SQLite 和受控子进程先实现单机平台；集群版保留为后续发布目标。团队以本版契约、示例、Mock 与任务书为共同开发输入。

## 本次修订摘要

**一份生成源码，多镜像按需安装；不是每个benchmark都打入全部生成脚本。** 评测算法仍独立容器；受控生成器仍与所选引擎同容器；单次作业/会话固定一个后端。采用新生成代码的镜像需要重建和验证，已有运行不自动升级。

| 项目 | 0.6.1规则 |
|---|---|
| 纯评测/仅训练环境镜像 | 不安装平台生成插件，保留原生控制器 |
| 支持合成的镜像 | 只安装已验证的公共生成包和任务插件 |
| 共享源码 | core、任务插件、后端适配分包；不在镜像目录复制后独立修改 |
| 版本 | 配方固定generator_release_id；运行时声明包、wheel、入口和锁文件 |
| 检查 | 构建、准入和启动均校验；错版缺包不补装、不创建作业 |
| 接口范围 | HTTP路径、外部请求与两套RPC方法/字段号不变 |

详见docs/generator_packaging_spec.md和docs/migration_0_6_to_0_6_1.md。旧版本附件与历史记录保留。

## 00 阅读与执行顺序

工程负责人先分配第 02 章的工作包负责人。各组阅读自己的 `docs/work_packages/*.md`，然后运行 `make test`。前端和控制面依据 OpenAPI 开发；训练平台与引擎服务依据 Protobuf 开发；引擎内模块依据 Python Protocol 开发；数据链路依据 manifest Schema 和标准分片格式开发。

| 需要做的事 | 文件／入口 |
|---|---|
| 开发分工、流程、语义、非功能约束 | 本文；`docs/work_packages/` |
| HTTP 路由、请求/响应、字段必填、类型、枚举 | `contracts/control-plane.openapi.yaml` |
| HTTP 与 manifest 的生成源 | `src/embodied_contracts/models.py` |
| 训练 RPC 与字段号 | `contracts/simulation.proto`（四个 RPC 不变） |
| 评测策略 RPC、分离与迁移 | `contracts/policy.proto`；`docs/policy_separation_spec.md`；`docs/migration_0_5_to_0_6.md` |
| 引擎内模块边界 | `src/embodied_contracts/runtime_interfaces.py` |
| 可移植任务详细规则与迁移 | `docs/portability_spec.md`、`docs/migration_0_4_to_0_5.md` |
| 数据与发布对象 Schema | `contracts/schemas/`（含验证/导入作业与报告） |
| 数据库结构与事务 | `db/001_initial.sql` 至 `db/004_artifact_jobs.sql`、`db/transactions.md`；本地 SQLite 由本地服务维护 |
| 状态转移与错误映射 | `contracts/state_machines.yaml`、`docs/error_codes.md` |
| 本地平台 | 项目根目录 `README.md`、`docs/local-development.md`；`scripts/setup_local.sh`、`scripts/run_local.sh` |
| 历史合同 Mock／训练联调 | 本开发包中的 `make mock`；HTTP 8080、gRPC 50051，不能与本地平台占用同一端口 |
| 自动化验收证据 | `tests/`、`validation/` |

**规则优先级：** 机器契约决定字段和编码；本文决定事务、时序、权限和业务语义；示例只演示合法用法。发现二者冲突时提交契约变更，不允许各组自行采用不同解释。生成文件不可手工修改：先改源，再 `make generate`，并评审生成差异。

### 00.1 本地开发阶段决定（2026-10-22）

本地阶段先交付可启动、可持久化、可观察真实运行的单机平台。React 工作台与 FastAPI 管理服务使用项目根 `.venv`，记录保存在 `.local-data/` 下的 SQLite、日志与结果文件。仿真器在单独解释器/进程中运行；控制面不能 import Isaac Sim、LIBERO 等原生环境。本地通过受控 subprocess 选择已登记的启动器、任务与参数，运行请求禁止接受任意 shell、可执行文件、Python import 路径或工作目录。本机管理员可在设置页绑定已登记runtime的Python绝对路径，服务检查路径并只运行平台固定Worker；这是受信本机配置，不是外部用户提交可执行代码的入口。Kubernetes、PostgreSQL、镜像仓库和生产身份不作为本地开工前置。

本地工作台使用独立的 `/api/*` 管理接口和 `0.7.0-local` 实现标识，先覆盖目录、运行、日志、取消和设置。它不声称完整实现旧 `/v1/projects/{project_id}` 控制面，也不使0.6.1客户端自动兼容；原OpenAPI/RPC合同和Mock继续独立用于完整V1工程。新增本地接口由FastAPI生成OpenAPI，前端据其实现，不在旧合同中添加同名而不同义的字段。

本地调度器持久化请求快照、运行状态和输出路径；启动、取消和超时处理整个进程组，重启后对未完成运行作中断处理，不能凭旧 PID 认定工作仍存活。日志和结果只从该运行的受控目录读取。API 默认只监听 `127.0.0.1:8080`。本地 SQLite 不能作为 PostgreSQL 并发事务、项目隔离或集群故障恢复的验收替代。

本地运行区分两类证据：随机动作或内置脚本策略用于环境启动、reset/step、终止和资源清理验收，结果显式标为环境检查；正式模型评测仍要求固定检查点、PolicyIO golden、案例协议和独立策略进程，不能把随机/脚本策略的轨迹展示成正式模型成绩。本地替换的是部署方式；正式评测不引入进程内模型 fallback。

| 本地设计项 | 固定规则 |
|---|---|
| 多 benchmark | 目录可同时登记 LIBERO、ManiSkill、Isaac Lab 等原生基准；每个原生基准绑定其已验证运行时，不把基准名当作任意引擎适配开关 |
| 可移植任务 | 仅显示同一 TaskRelease 下已验证的运行时/物理后端组合；新建运行时单选，已有运行和故障重试不切换 |
| Isaac Sim | 新增接入目标固定 6.2.0；已有 6.1 或更旧环境保留独立，不冒充 6.2 验证结果 |
| 物理后端 | `runtime` 标识运行环境及版本，`physics_backend` 标识实际物理解算后端；Isaac Sim 6.2 的 PhysX/Newton 分别登记和验收，不能由显示名称或 Python 包存在推断可用 |
| 能力状态 | 已登记、依赖可发现、启动通过、任务验证通过分开记录；缺依赖或版本不符禁止提交；新适配器可先执行明确标记的环境检查取得证据，未验证组合不可作为正式评测/生成能力发布 |
| 批处理 | 首版本地 Worker 用单环境 TaskRuntime 池，按固定 env_ids 组装 batch；向量化原生后端另走 ADR 和 conformance 后接入 |

NVIDIA 的 6.2 发布说明列出 PhysX 与 Newton 后端，Newton 版本为 1.6.1。[S19] 若接入 Isaac Lab，当前可复现候选为 `release/3.0.0` 上的 commit `4b081ff69eee56bb65137b762f2d265eb92ec36e`；旧 `v3.0.0-EA` 面向 Isaac Sim 6.1，不能用来证明 6.2 兼容。[S20] 上游支持只证明存在接入路线，每个任务、传感器、控制器和物理后端仍须本机实际运行验收。安装指令应匹配本机架构，不照搬上游示例的 aarch64 路径。

历史 `validation/` 和 `SHA256SUMS.txt` 保留原始交付证据。此次源码/文档修订后，旧摘要不再覆盖当前工作树；新改动的测试和运行证据另行记录，不能修改旧报告中的 198 项通过记录来表示本次验证。

## 01 范围与不可变的架构决定

平台面向外部用户，但用户只能选择内部已经发布的任务、基准套件、兼容配置和生成配方；用户仅上传平台已支持算法的检查点，不上传可执行任务代码。集群版训练和仿真在同一 Kubernetes 集群；本地开发按 00.1 使用隔离子进程。训练时前向推理与参数更新均在独立训练平台。正式评测的注册算法与模型只在独立策略运行时加载，环境端通过 gRPC 获取动作。完整 V1 必须实际接通 MuJoCo、SAPIEN、Isaac Sim 三个运行时族；本地阶段按有证据的组合逐项开放，不以未安装的目录项宣称三者全部可运行。

数据合成包含两条独立能力：脚本／运动规划生成操作示范；对人工示范进行轨迹扩增。每条能力按任务、机器人、控制器和后端组合验证，不能把“环境能够 step”当作“能够生成高质量示范”。

| 决策 ID | 本次固定的实现边界 |
|---|---|
| D01 | 一个模块化控制面＋协调器；原生引擎不导入控制面进程 |
| D02 | HTTP 管理资源；训练通过 gRPC 直连有状态 shard；大产物走对象存储 |
| D03 | NATIVE_TASK 使用 NATIVE_WRAPPER；PORTABLE_TASK 使用 MANAGED_TASK，选择一个后端绑定 |
| D04 | 镜像按兼容运行时组合发布，不按单个任务发布 |
| D05 | 外部只提交目录 ID；服务端解析 RuntimeBundleRelease，固定 image digest |
| D06 | 一个 shard 一个在途变更命令；Reset/Step 共享序列；显式 reset |
| D07 | 一个 Step 一个控制周期；动作 chunk 在策略侧调度，物理子步只由一个 owner 推进 |
| D08 | 存活 epoch 内去重；崩溃不承诺恢复原物理状态，换 epoch 后重新 reset |
| D09 | 接受的成绩以逻辑 case/repeat 唯一，重试不能产生第二份分数 |
| D10 | 数据集通过全部校验后原子发布 manifest；源示范家族先划分再扩增 |
| D11 | 同一可移植 TaskRelease 保持同一目标、角色与成功语义；各后端分别适配资产、状态和控制 |
| D12 | 一个生成作业／训练会话只绑定一个 profile/runtime/backend，全部分片一致；无自动引擎 fallback |
| D13 | 支持范围按任务×机器人×生成方法／训练模式×后端验证，不宣称一次代码自动适配全部引擎 |
| D14 | 正式模型评测强制 REMOTE_GRPC；环境与策略进程分离，集群版进一步分镜像，无本地推理 fallback；本地环境检查不产生正式模型成绩 |
| D15 | PolicyServer 独占历史、隐藏状态、模型归一化和动作 chunk；Runner 独占物理推进与评分 |
| D16 | 每个正式评测分片的环境与策略使用同一个 attempt；集群版为环境 Job＋策略 Pod，本地为两个进程；任一侧丢失均停止配对并重建 |
| D17 | 评测结果校验固定模型、策略运行时、适配器、配对和 policy_epoch；与环境提交租约共同防陈旧写入 |

不属于 V1：外部任意代码执行、浏览器遥操作、跨集群低时延优化、自动把原生基准移植到所有引擎、跨节点 GPU 零拷贝、任意物理状态的崩溃续接、同一作业多引擎联合运行、热切换与强制混合训练。它们不能作为当前开发的隐含依赖。

## 02 工作包与责任边界

下表中的“负责人”表示需要分配的角色，不是假定你们已有相应人员。一个人可承担多个角色，但每个公共接口必须有唯一负责人。

| 工作包 | 负责产物与边界 | 依赖与独立验收 |
|---|---|---|
| WP-FE 前端 | 任务/模型/运行/数据/会话工作台；配置联动；错误与覆盖率展示 | 只依赖 OpenAPI 和 Mock；不得自行维护后端兼容矩阵 |
| WP-BE 控制面 | OIDC/RBAC、目录、准入、模型/数据注册、状态库、幂等与结果聚合 | 使用 Mock 替身；实现 PostgreSQL 事务后替换内存 Store |
| WP-SCH 调度 | outbox 协调、双角色资源预留、Job/Pod 配对、实例租约、取消、回收 | 用伪 Scheduler 单测；通过 G01/G03/G09 后接真实 K8s |
| WP-ENG 引擎 | 三条原生评测链；可移植运行时；PolicyClient 与环境镜像；不加载被评测算法 | 分别通过统一 conformance 和原生参考 runner 对照 |
| WP-POL 策略 | 策略镜像与 PolicyServer、受限加载、PolicyAdapter、PolicyIO、动作 chunk | 对固定输入输出提供 golden 样例；不改环境动作语义 |
| WP-DATA 数据 | 导入、规划/扩增生成器、质量检查、记录、分片、血缘 | 可先用 toy env 测文件合同；真实示范质量另验收 |
| WP-SDK 训练接入 | gRPC 客户端、序列、重试恢复、观测历史、训练平台适配 | 先对真实 gRPC Mock；不把模型权重传入训练环境 RPC |
| WP-QA/SRE | 契约 CI、安全、驱动/图形/网络、监控、压测、故障注入 | 管理发布门；不能用 CPU Mock 成功代替 GPU 或原生基准证据 |

建议仓库目录为 `web/`、`control/`、`scheduler/`、`worker/`、`adapters/`、`policies/`、`generators/`、`sdk/`、`contracts/`、`tests/`、`deploy/`。本包的 `src/embodied_mock/` 是联调替身，不应直接重命名成生产服务交付。

各组的完成定义统一为：接口无自定义分叉；单测与契约测试通过；调用输入输出和错误有示例；日志含关联 ID；没有把未验证组合发布为可运行。详见对应工作包文件。

## 03 架构、进程与技术栈

本节保留集群版目标拓扑；本地开发先采用00.1的SQLite和受控进程。HTTP/数据语义与可观察状态逐步对齐，不能把单机子进程称为已经部署的K8s Job/Pod。

控制面按模块组织，部署粒度先保持 API 与协调器两类常驻进程。数据记录、评测和生成运行在按需启动的 Worker 中。训练平台直接连接相应 shard 的 gRPC 端点，不经过前端，也不把图像张量写进管理数据库。

```text
前端 / 训练平台 → HTTPS 控制面 → PostgreSQL / outbox
                                  ↓ Reconciler / K8s
评测 attempt
  ├─ 环境 Job：EvaluationRunner / PolicyClient / TaskRuntime / 引擎
  │                    ↕ gRPC（观测 / 当前动作）
  └─ 策略 Pod：PolicyServer / PolicyAdapter / PolicyIO / 固定模型

合成 Job：Generator / TaskRuntime / 选定引擎 / Recorder
训练 Pod：SessionServer / 选定引擎 ←gRPC→ 独立训练平台
大产物：角色受限的 S3 授权；权重只向策略端或验证作业开放
```

| 层 | 本次选定的实现方式 | 可配置边界 |
|---|---|---|
| 前端 | React＋TypeScript＋Vite；组件库可使用团队现有标准 | 不影响 OpenAPI；依赖在前端项目单独锁定 |
| 管理 API | FastAPI＋Pydantic；JSON Schema/OpenAPI 从模型生成 | 本包列出已测试版本，不代表原生引擎也用同一 Python |
| 持久层 | PostgreSQL、SQLAlchemy/Alembic 或等价事务封装 | 数据表、唯一性和事务约束必须保持 |
| 调度 | Kubernetes 原生 Job/Pod；数据库 outbox＋Reconciler | V1 不要求引入新 CRD、Kafka、Ray、Temporal |
| 数据通路 | gRPC＋Protobuf；小端连续字节 | V1 原始张量，不传 Python 对象或设备指针 |
| 大文件 | 现有 S3 兼容存储；SHA256＋不可变 manifest | 桶地址与身份提供者作为部署绑定项 |
| 观测性 | 结构化日志；Prometheus/Grafana 或现有系统；统一 trace ID | 不把 episode_id 作为指标 label |

FastAPI 和 Pydantic 提供生成 OpenAPI/JSON Schema 的机制；本方案利用它们减少“文档字段与服务代码各写一套”的漂移。[S08][S09] 本包 CPU 测试的精确依赖见 `requirements.tested.txt`。真实引擎的 Python、CUDA、原生依赖由各 RuntimeBundle 独立锁定。

## 04 对象模型与版本规则

内部目录是全局发布对象，项目通过 entitlement 获得可见范围。用户模型、数据集、作业、会话及结果属于项目。资源 ID 是不透明字符串，不能从其中推导权限或版本先后。

| 对象 | 唯一职责 |
|---|---|
| TaskRelease | task_kind=NATIVE_TASK 或 PORTABLE_TASK；后者定义共用语义，不填写虚假 native_suite |
| TaskBackendBinding | 将同一任务语义绑定到一个 runtime/backend、资产、状态映射、控制器与已验证模式 |
| RuntimeBundleRelease | 环境镜像、模式、精确generator_installations与dependency_lock_ref；不含评测策略 |
| GeneratorBuildManifest | 镜像内构建事实；无image digest自引用或构建后证据 |
| PolicyRuntimeRelease | 策略镜像 digest、算法依赖、策略 RPC 版本、允许的适配器 |
| EvaluationExecutionProfile | 唯一环境 profile＋策略适配器配对；策略 runtime、IO、资源、放置和时限 |
| RemotePolicyBinding | 环境规格中的固定模型身份和远端配对；没有模型 artifact 引用 |
| PolicyWorkerSpec | 策略端规格、模型文件引用、环境规格摘要；仅策略身份可读取 |
| IOProfile | 每环境张量、形状、单位、坐标系、动作上下界、控制周期与图像方向 |
| CompatibilityProfile | 绑定任务＋运行时＋IO＋机器人＋控制器＋资源＋用途；可移植任务必须引用 task_backend_binding_id |
| EvaluationProtocol | 案例 manifest、horizon、warmup、成功规则、基础设施重试预算 |
| BenchmarkRelease | 固定套件成员和权重；单任务评测也发布为单成员套件 |
| TrainingPreset | 训练专用案例授权、采样器、reward、episode horizon、终止规则 |
| PolicyAdapterRelease | 算法、检查点格式、IO、历史长度、预测和执行长度、配置 Schema |
| GenerationRecipe | generator_id＋generator_release_id、方法、兼容profile、采样与质量规则 |
| ModelCreate / ModelRecord | 用户权重、配置、归一化与训练来源；VALIDATING/READY/REJECTED |
| CaseManifest / Case | 固定 case/repeat、初始化类型、状态引用和索引、环境/策略种子 |
| DatasetManifest | 可读分片、数量、来源家族、split 与发布状态 |
| RunSpec | 控制面解析全部引用后交给单个执行分片的冻结快照 |

发布目录不可原地修改内容。改相机、动作缩放、horizon、成功标准、上游 commit、物理后端或依赖，都需要新的相应 release_id。PUBLISHED 只能保持或转 RETIRED；RETIRED 不能恢复为 PUBLISHED，也不能退回 DRAFT 后修改内容。contract_version、is_mock 与内容摘要同属冻结身份。Retire 只影响新准入，不改变历史运行。模型权重变化产生新 model_id，不修改旧版本。

每份运行同时保存“用户请求”和“冻结 RunSpec 原始 JSON bytes＋摘要”。摘要由控制面生成；Worker 校验收到的原始字节，不重新 JSON 序列化后猜测同一个摘要。瞬态签名 URL、租约 token、客户端 trace ID 不进入可持久审计的模型/数据 manifest。

### 4.1 镜像与任务的关系

一个 `libero-runtime` 能服务多个 LIBERO suite/task。一个基准仍可能需要多个引擎依赖版本，但不再因被评测算法改变而制造环境镜像变体。算法依赖由独立 PolicyRuntimeRelease 发布。不同基准只有在依赖、许可、图形能力和验证证据都兼容时才合并镜像。原生评测默认独立发布 LIBERO、ManiSkill、Isaac Lab 三个运行时族。可移植合成/训练可复用已验证镜像，或按 MuJoCo、SAPIEN、Isaac Sim 分别发布便携任务运行时；不预先硬性规定总数必须为六类。只需运行的后端会被启动。

新增任务若需要修改 Python 任务代码、适配器或安装新依赖，就必须重新构建镜像；只有在现有可执行能力范围内添加声明式任务、已支持资产或案例，才可能只注册新配置。不承诺“新增任何任务都不用构建”。

### 4.2 RunSpec 的准入不变量

RunSpec 中 task/runtime/io/resources 必须与 CompatibilityProfile 的引用完全一致。模式必须同时被 profile 与 runtime 支持。EVALUATION 必须包含 RemotePolicyBinding、协议与案例，禁止旧 model 字段和本地模式；GENERATION 必须有 recipe 与预算且禁止 policy；SESSION 必须有 TrainingPreset、session_id、worker_epoch，且禁止 policy 或评测计划。PORTABLE_TASK 还必须嵌入与 profile 引用一致的 TaskBackendBinding；task/runtime/io/robot/controller/backend/mode 全部交叉校验。单请求不接受 backend 数组、profile 数组、用户镜像或 fallback 引擎。

策略规格单独引用权重、配置、归一化文件和模型 manifest 摘要，并绑定环境 RunSpec 原始 JSON 字节摘要。环境／策略规格不一致、配对缺失或不唯一、镜像未发布时，创建失败；不可静默选择 latest。

所有嵌入 schema 都 `extra=forbid`。新增字段按契约升级处理，不能通过任意 `kwargs` 偷渡。注册算法配置、基准专用参数和指标字典可扩展，但必须由各自注册 Schema/白名单先行约束。

### 4.3 任务语义与后端绑定

同一 `TaskRelease(task_kind=PORTABLE_TASK)` 在三个后端下保持不变。其 portable_definition 固定对象／关节角色、SI 单位与坐标约定、语义状态 Schema、初始化 Schema、任务逻辑、成功／失败 evaluator 和阈值。后端 binding 只描述如何实现这些语义，不允许覆盖成功阈值以获得更好分数。

`TaskBackendBinding` 固定资产 manifest、引擎版本（经 runtime）、原生对象和关节映射、坐标变换、控制器／传感器／物理配置、可读状态字段、目标类型、生成器白名单、reset 能力和模式验证证据。任务能 step，不意味着自动支持规划、示范扩增或训练。

以 close_box 为例：接近盒盖→建立接触→推动→检查闭合是共享任务阶段；盒盖关节路径、轴向符号、驱动参数和相机实现由绑定处理。样例阈值仅用于接口演示，真实发布前由任务负责人固定并验收。

MetaSim 的 ScenarioCfg、Task 与 Handler 分层可复用于 MANAGED_TASK 底座；平台自己的发布／准入契约不直接暴露其内部对象。官方文档将状态提取、初始化和推进放在 Handler 层，也明确提示各后端功能不完全相同。[S13][S14]

前端可显示一个任务对应多个后端；选择用途和配方后，只显示该组合有证据的后端。声明支持多个后端必须有至少两个真实绑定；三后端需求的验收以同一任务的三个绑定为准，不能用三个不同任务替代。

## 05 HTTP 合同与前端流程

公共前缀固定 `/v1/projects/{project_id}`。认证使用 Bearer token；生产由 OIDC/JWT 或现有网关验证 issuer、audience、expiry、签名及项目成员关系。Mock 的 `dev:project_a:developer` 只是本机联调凭据，不能用于生产。

| 路由（省略公共前缀） | 用途与返回 |
|---|---|
| GET `/catalog/{kind}`、`/catalog/{kind}/{release_id}` | 已授权目录、游标列表、单个完整发布对象 |
| POST `/artifacts:prepare-upload` | 201；对象 ID、短期 PUT 授权、必须附带的 headers |
| POST `/artifacts/{id}:complete`；GET `/artifacts/{id}` | 202；进入摘要/大小校验；轮询到 READY 或 REJECTED |
| POST `/artifacts/{id}:authorize-download` | 200；只授权单个已准入对象 |
| POST `/models`；GET `/models`、`/models/{id}` | 202 注册模型；等待 READY 后才能用于评测 |
| POST `/evaluations` | 202；传 benchmark_release_id 与 model_id |
| POST `/generations` | 202；配方、唯一 compatibility_profile_id、源数据、目标数量与预算；无多后端计划 |
| POST `/datasets:import` | 202；已上传示范 artifact＋注册格式＋任务/IO |
| GET `/jobs`、`/jobs/{id}`、`/jobs/{id}/report` | 状态、计数、覆盖率、分成员指标和结果身份 |
| POST `/jobs/{id}:cancel` | 202；只表示请求取消，不表示资源已经退出 |
| GET `/datasets`、`/datasets/{id}/manifest` | 数据版本列表与精确分片/来源信息 |
| POST `/sessions`；GET `/sessions`、`/sessions/{id}` | 202 分配环境；每 shard 返回 num_envs 和 epoch |
| POST `/sessions/{id}:connection` | 短期 shard 连接凭据；不进入日志和数据集 |
| POST `/sessions/{id}:renew`、`:close` | 有界续租或释放；过期不可复活 |

具体 body、返回结构、类型、required、枚举和默认值以 OpenAPI 为准。`docs/http_fields.md` 给出生成的字段索引，不再另写一套维护。

### 5.1 公共行为

所有创建资源、取消、续租、上传完成的 POST 要求 `Idempotency-Key`；键长度 1..128，去重域是项目＋method＋具体 path＋key。缺少 required header 为 422，空键为 400，同键不同规范化 body 为 409。服务端计算请求摘要，保留幂等记录 24 小时；客户端轮询结果，不能因 202 未马上完成而换键重复创建。

下载/连接授权不改变业务对象，不要求该幂等键。每次鉴权都在读取幂等响应之前完成，防止把缓存当作权限绕过。跨项目不可见资源返回 404；角色不足返回 403；未认证为 401。

列表使用 `limit` 1..100 和返回的 `next_cursor`。游标应按返回值原样续传，不能拼接 offset；生产端使用签名不透明游标，Mock 用 release_id/job_id 做可读游标。前端只依赖 next_cursor 是否存在，不解析其结构。

### 5.2 前端任务拆分

任务目录从 profile 关系联动过滤任务、运行时、模式与 IO；生成／训练的后端选择为单选，不新设多引擎编排页面；模型选择只展示匹配 IO、PolicyAdapter 及已发布 EvaluationExecutionProfile 的 READY 模型。创建成功立即跳转详情，用 GET 轮询；默认 2 秒一次，终态停止，429/503 按服务端退避信息。

报告必须把“成功数／有效评测数”和“有效评测数／计划数”同时展示；partial 不能展示成完整基准分。作业 SUCCEEDED 表示执行完成，不表示策略 100% 成功。取消按钮在 CANCEL_REQUESTED/DRAINING 显示清理中，而不是已停止。

模型中心流程：上传权重/配置/归一化 → complete → 等 artifact READY → 注册模型 → 等模型 READY。大文件直接上传签名 URL，不通过管理 API JSON/base64 转发。

## 06 控制面状态与事务

`contracts/state_machines.yaml` 是合法状态边的机器定义。生产必须通过统一状态转移函数，不允许不同 handler 各自赋状态。Mock 可在一个调用内快速经过中间状态，不能作为生产协调实现。

| 对象 | 主要正常路径 | 异常与结束 |
|---|---|---|
| Job | QUEUED→PROVISIONING→RUNNING→FINALIZING→SUCCEEDED | PARTIALLY_SUCCEEDED、FAILED；取消经过 CANCEL_REQUESTED→CANCELLED |
| Session | ALLOCATING→READY→RUNNING | RECOVERING 后新 epoch；DRAINING→CLOSED；EXPIRED/FAILED |
| Artifact | UPLOADING→VALIDATING→READY | REJECTED；READY 内容不可覆盖 |
| Model | VALIDATING→READY | REJECTED；报告失败字段 |
| Dataset | BUILDING→READY | 预算未达目标但有有效分片为 PARTIAL；不可解析或无数据为 REJECTED |

BE 的事务分工见 `db/transactions.md`。核心事务包括：创建业务对象＋幂等响应＋outbox 一起提交；短租约领取调度意图；实例 claim；带 fencing 的结果提交；取消竞争；数据集 manifest 发布；会话预算分发。

数据库和 K8s 不能组成一个跨系统原子事务。采用稳定资源名称、至少一次事件、重复检查和 Reconciler 修复。PostgreSQL 的 `FOR UPDATE SKIP LOCKED` 可用于并发队列消费者，但不应作为一般业务查询的一致性方式；领取后立即释放锁，不能锁住记录等 GPU 运行结束。[S07]

### 6.1 幂等结果主键

成绩主键固定为 `(project_id, run_id, member_id, compatibility_profile_id, case_id, repeat_id)`。attempt_id、shard_id、Pod UID 都不进入成绩主键。基础设施重试、重新分片和 Pod 重启不能创造新的计划测试次数。

环境进程每次启动 claim 一个租约，拿到 instance_id、lease_generation、fence_token 和 pending_cases。已有合法实例占用时拒绝第二实例；租约过期后可接管，但旧 fence 失效。摘要正确、产物 READY、案例在分配范围内且未越过取消屏障，才允许提交。

正式成绩还必须携带 PolicyResultIdentity，并与冻结的模型 manifest、策略 runtime、适配器、配对和 policy_epoch 完全一致。策略 Pod 不提交成绩。

同键同内容提交返回原收据；不同内容拒绝并告警。上传存在不等于已经计分。提交响应丢失时，查询 `/internal/v1/attempts/{id}/results/{case_id}/{repeat_id}`，而不是重新运行直到得到成功。

## 07 Worker 与引擎镜像开发

Worker 是容器入口创建的进程；BenchmarkAdapter 是工厂；TaskRuntime 持有一个具体环境的状态；引擎是原生物理/渲染实现。这些是逻辑边界，不要求拆成四个网络服务。

```text
sim-worker evaluate / generate / serve
  ├─ Bootstrap: RunSpec / 环境资产 / engine runtime
  ├─ claim → 实例租约；评测再取策略连接授权并 Describe
  ├─ BenchmarkAdapter → TaskRuntime → 原生或可移植环境
  ├─ 动作来源：远端 PolicyClient / Generator / 训练 SessionServer
  └─ Recorder / 结果提交 / 心跳 / 清理

policy-worker serve --work-spec <path>
  ├─ 校验策略规格与固定模型；受限加载、预热
  ├─ PolicyServer：OpenEpisode / Act / 查询 / CloseEpisode
  └─ PolicyIO、历史、RNG、隐藏状态、chunk、缓存和关闭
```

`runtime_interfaces.py` 定义引擎内准确签名。单环境 TaskRuntime 的 `step(action)` 返回 NativeTransition，包含 Frame、reward、native_done、success_now、task_failure 和注册指标。Worker 批处理、做协议映射、计 horizon；不能再次推进物理。原生 `info` 不能整体泄露给策略；策略输入只有 IOProfile 白名单字段及语言上下文。

首版 Worker 中一个 TaskRuntime 对应一个环境槽位，shard 维护固定顺序的 TaskRuntime 池。收到 batch 时先校验全部槽位，再按 ACTIVE mask 推进各自环境并组装输出；任一槽位已经产生副作用后发生未决失败，整个 shard 按既有协议 poison，不能把部分成功拼成完整成功。此实现不承诺 GPU 向量化吞吐。后续若复用 Isaac Lab/ManiSkill 的原生向量环境，先提交 BatchTaskRuntime ADR，固定单/多场景推进 owner、DONE 缓存、subset reset 与部分失败语义，通过同一 RPC conformance 后替换内部适配；不能让单环境 TaskRuntime.step 暗中推进同一 batch 多次。

启动时按 RunSpec 模式选择执行器。所有环境模式均不加载被评测模型、不执行 PolicyAdapter；EVALUATION 通过 PolicyClient，GENERATION 使用注册 Generator，SESSION 由训练侧提供动作。Generator、GoalController 和引擎自带的张量库不是被评测策略，本次不强制拆出；禁止用“工具算法”名义重新内嵌评测模型。

### 7.1 镜像内容与外置内容

环境镜像固定系统库、Python、原生引擎/基准、Worker、adapter、PolicyClient、原生控制器、记录器与依赖锁。仅声明GENERATION的运行时按需安装生成插件，纯评测/仅训练运行时不安装平台生成插件；不安装被评测算法。策略镜像固定算法依赖、PolicyAdapter、PolicyIO、RPC 服务和独立依赖锁，不加载仿真世界。两边可使用不同 Python/torch/JAX 版本，通过线协议互通。引擎自身需要 torch 时可以保留，不能以“无 torch”作为分离验收标准。

模型权重、配置和归一化只注入策略 Pod／模型验证作业；环境端没有下载这些文件的权限。固定案例、BDDL、初态和场景资产只给环境端。两份配置、两侧缓存分别挂载；不能共享整个模型目录来省授权实现。结果仍由环境端统一写入。小型资产可随环境镜像，大资产可外置并锁摘要。

生产入口固定 `sim-worker`，接受 `evaluate`、`generate`、`serve`、`describe`、`verify` 子命令；模板见 `deploy/Dockerfile.runtime`。构建阶段安装依赖，启动后禁止 `pip install`、`git pull` 或 arbitrary imports。用户不能覆盖 image、entrypoint 或节点挂载。Node 内核驱动和镜像用户态图形库的匹配由 SRE 验证，不盲目复制宿主 CUDA。[S10]

每个运行时必须声明支持的 Python/ABI。控制契约工具的 Python 版本不强加给 LIBERO 等原生框架；若旧版本依赖不能与 Worker 共存，ENG 应发布经验证的依赖升级或新的进程隔离运行时变体，不能临时安装冲突依赖后仍沿用旧 release_id。

### 7.1.1 生成源码与镜像构建

DATA维护公共generation_core和任务插件，ENG维护后端适配。相同业务逻辑只维护一份源码，以不可变包版本引用；不同Python/ABI允许不同wheel，但source/API身份必须一致。入口组embodied_platform.generators，factory create()返回原Generator/SemanticGenerator，随后调用initialize。入口仅由内部发布清单登记，用户不提供import路径。

### 7.1.2 精确库存与准入

RuntimeBundleRelease增加generator_installations和dependency_lock_ref；generator_ids必须与实际声明的唯一插件集合一致。条目固定release、distribution、精确version、source commit、wheel摘要/大小、入口、API、方法/command_mode和验证证据。GenerationRecipe增加必填generator_release_id。缺失、错版或方法不兼容在创建Job之前返回409；原任务/profile/binding白名单仍校验。

纯评测或仅训练运行时插件库存为空；引擎所需机器人控制器不删除。多用途镜像可以复用，但非生成模式不能加载生成插件。公共core/规划库版本纳入完整lock，而不是伪造为可执行插件。

### 7.1.3 构建与启动校验

Dockerfile.runtime分evaluation-runtime和generation-runtime两个target。稳定引擎层与生成层分开；full lock必须保留core lock原有版本/哈希，不能静默替换。使用离线、binary-only、require-hashes构建，随后pip check、wheel和入口校验以及目标后端回归。

GeneratorBuildManifest在镜像内，但不含最终image digest或构建后证据，避免循环引用。构建后把digest和证据关联到外部发布对象。启动校验清单与已安装metadata后，仅GENERATION加载所选factory；缺包不运行时安装。metadata不能证明原始wheel哈希，原始字节需在构建阶段验证。

### 7.1.4 版本升级与责任

参数在注册允许范围内变化只生成新RunSpec；修改任务条件/质量阈值发布新任务或配方；改生成器代码/依赖需要新release及所选镜像重建，不强制所有镜像同步升级。generator_impact.py列直接引用；公共依赖变化另用lock/SBOM计算传递影响。回滚选择完整旧profile/recipe组合，不修改运行中的规格。数据v2不变，沿runtime/recipe/RunSpec摘要追踪包版本。

详细错误、包模板、CI与分工见generator_packaging_spec.md。CPU校验器不替代真实镜像、生成质量和生产发布验证。

### 7.2 健康与退出

Worker 提供 HTTP 9000：`/healthz/live` 只报告监督循环存活；`/healthz/ready` 要求配置验证、租约和环境握手完成。原生初始化/Reset 卡死需要监督进程强制超时，不仅依赖 HTTP 健康检查。退出码 0=已经提交最终状态，10=配置/资产错误，20=基础设施中断，30=租约失效，40=确认取消；进程退出码不代替数据库成绩。

SIGTERM 后停止接受新变更，在 60 秒宽限内完成或标记中断、关闭 native env、提交已有完整 episode、释放租约。取消屏障已经建立时不可绕过 commit 拒绝。训练中断不伪造最后一帧或成功标志。

### 7.3 验证和导入的独立作业合同

模型验证与示范导入是 CPU/推理隔离作业，不伪装成物理环境 RunSpec。使用 `ArtifactJobSpec` 与 `ArtifactJobReport` 两个附带 JSON Schema。由 BE/SCH 创建作业、预留本次 attempt 的不可覆盖结果对象，并把固定输入摘要、IO、模型配置或 ImportCreate 注入。命令为 `sim-worker validate-model --work-spec <path>` 或 `sim-worker import --work-spec <path>`；这两个入口属于独立验证运行时，不要求装在每个原生引擎镜像中。

POL/DATA Worker 读取有限范围授权的输入，执行受限验证或导入，将结构化 report 写入预留的对象。Controller 在 Pod 结束后读取该确切 key，校验 work/project/attempt/instance、lease_generation、input_spec_sha256、各 checks、对象摘要和 manifest，然后 CAS 发布 Model READY/REJECTED 或 Dataset READY/REJECTED。不允许 Worker 直写数据库，也不因 exit code=0 就认定检查点有效；report 缺失属于基础设施失败。迟到或失效 generation 的 report 只归档，不改变正式状态。

生成作业仍使用 `RunSpec.mode=GENERATION`，通过 `FinishRequest.dataset_manifest` 提交候选清单；BE 负责验证与 CAS 发布。评测 attempt 不允许带 dataset_manifest；生成达到硬预算时按第11章登记 PARTIAL，而非伪装为全部成功。当前 Mock 未运行这些作业，因此生成/导入接口只返回准入结果，不能据此判定生产数据链路已通。

### 7.4 可移植执行器与唯一物理推进

`PortableTaskRuntime` 继承现有 TaskRuntime，补充 `read_semantic_state()` 与 `realized_initialization()`。内部 BackendAdapter 提供 initialize、apply_initial_state、read_semantic_state、read_frame、apply_environment_command、advance_control_period、close。每个 TaskRuntime.step 仅调用一次 advance_control_period；该方法内部执行所选引擎的物理子步。

合成配方的 command_mode 可为原有 NATIVE_ACTION 或新增 SEMANTIC_GOAL。语义目标生成器调用 next_goal，GoalController 将目标转换为已注册 IOProfile 的环境命令，二者都不得推进物理。TaskRuntime.step 接收的始终是环境命令；训练会话也使用这一入口，不调用 Generator、GoalController 的生成侧流程或策略推理。

默认共享 SI 单位、右手 Z-up 世界坐标和 wxyz 四元数。关节映射满足 q_canonical = scale × q_native + offset，速度只乘 scale；世界坐标变换和实体参考系偏置须声明。配置只做一次映射，禁止上层与底层重复缩放。Planner 需要额外机器人模型/碰撞状态时由注册规划适配器提供，不能从跨引擎公共代码直接取 qpos、USD prim 等原生对象。

成功保持时间只由任务逻辑按仿真时间计算一次；质量 gate 读取结果而非再次保持。SemanticState 的特权状态不自动进入策略或训练观测。数据记录可以显式选择 `state__` 字段，但训练 IO 仍由白名单控制。

后端切换在新建作业／会话时完成，禁止在现有 episode 中切换；重试、恢复和所有 shard 必须保持最初绑定。一个引擎不可用时排队或失败，不自动用另一引擎冒充同一运行。资产转换与证据验证属于发布过程，不在每次 Job 启动时临时完成。

### 7.5 独立策略运行时入口

策略生产模板为 `deploy/Dockerfile.policy`，需要 POL/SRE 提供受验证的基础镜像、算法 wheelhouse、锁文件与 `policy-worker` 实现；不是可直接构建的成品镜像。策略健康端口 9001，gRPC 50052。ready 必须完成模型加载、计算图编译和独立输入预热；不得读取保留测试案例预热。模型权重不 bake 到镜像，更新权重无需重建镜像，更新推理实现则发布新策略镜像。

PolicyServer 与环境 Worker 均由平台管理，不在训练平台运行评测。新增算法先验证自己的服务与 golden IO，再注册与目标环境的配对；不改环境源码也不能省略 IO 兼容性验证。详见 `docs/policy_separation_spec.md`。

## 08 LIBERO 接入规范

首条真实链路采用 LIBERO 的一个固定 suite，建议 LIBERO-10；这是接入顺序，不是本包已经跑通的基准。ENG-L 在内部注册器中枚举固定源码的任务，登记稳定 task.name、suite、task_order_index、BDDL、指令和初态文件。整数索引只是特定顺序下的定位信息，不是任务永久身份。

LIBERO 官方使用 `OffScreenRenderEnv`、`get_task_init_states()`、`set_init_state()` 和 `env.step()` 组织任务执行。[S01] 平台原生链路固定为：LiberoTaskRuntime→LIBERO→robosuite→MuJoCo，不为了统一形式再绕过一层独立 MetaSim 世界。

### 8.1 固定案例执行步骤

先校验源版本与所有 artifact 摘要，再加载可信初态。准备 LIBERO 的配置目录后再导入相关模块，避免导入时读错路径或进入交互配置。构造环境显式传入相机、控制器和频率，不依赖库的可移动默认值。

```python
# Native adapter 内部；verified_states 是内部可信、已校验的初态。
env.seed(case.environment_seed)
env.reset()
obs = env.set_init_state(verified_states[case.initial_state_index])
# 然后按被冻结协议执行 warmup；没有 warmup 就直接开始计分。
```

`set_init_state` 会更新状态、forward 和观测；不能以“刷新图像”为由额外走一步。当前 wrapper 中 reset 会反复处理随机初始化失败，须提供进程级 reset 超时保护。[S02] 本基线固定 warmup 不计入 `max_control_steps`：先执行 `warmup_steps` 次注册的 warmup 动作，逐项记录为预热阶段，再以预热后的观测作为计分 episode 的 obs[0]，计分控制步从 0 开始，最多执行 `max_control_steps` 次策略动作。预热阶段不累计评测 reward、不触发成功计分或成功保持计数；不得把预热 transition 混入评分轨迹的 T/T+1 数组。预热出现不可恢复终止或环境错误则中断该案例并按错误类别处理，不能靠隐式 reset 进入评分。零动作对夹爪并不自动等价于无动作，warmup 动作及阶段边界必须与原生参考 runner 对照；需要不同计分规则时发布新协议，不能由 Worker 自选。

### 8.2 成功与控制语义

此前基线核对的 LIBERO 源码在 step 中将 done 设为 `_check_success()`，因此该验证版本可以登记 done 为成功信号；这不是所有基准的通用规则。[S03] 平台仍单独执行 horizon，输出 terminated/truncated/success_now；ANY_STEP、FINAL_STEP、HOLD_STEPS 或 UPSTREAM_DEFINED 由 EvaluationProtocol 决定。

注册动作必须声明 OSC_POSE 等控制器、位置/旋转增量表示、参考系、夹爪方向、上下界和缩放顺序。环境原生归一化与模型训练归一化是两件事：PolicyIO 逆变换模型归一化一次；原生控制器执行自己的缩放一次。相机垂直翻转、RGB/BGR、裁切、关节顺序由 golden 测试固定，不能凭图像“看起来差不多”验收。

ENG-L 交付至少两个任务的同镜像运行证据，并与原生参考 runner 对照固定初态、相机图像、步数、成功信号。ManiSkill 和 Isaac Lab 采用同一外部合同，但分别保留自己的 control/observation mode、渲染和应用启动机制。[S04][S05]

## 09 训练 gRPC：时序合同

服务名固定 `embodiedsim.v1.SimulationDataPlane`，方法只有 DescribeShard、Reset、Step、GetCommandResult。训练使用 HTTP 创建会话并获取短期连接信息后，直连单一 shard。数据服务认证绑定 project/session/shard/epoch，不能把有状态 Step 随机负载均衡到多个 Worker。

### 9.1 张量与环境槽位

Tensor 固定 name、dtype、shape、data；小端、C 连续、无压缩。支持 BOOL、UINT8、INT32、INT64、FLOAT32、FLOAT64；BOOL 每元素一个 0/1 字节。原始图像使用 UINT8。请求/响应最大 32 MiB，包含整个 Protobuf message，不仅图像数据；单张量 rank≤8。当前发布 profile 的动作统一 FLOAT32，环境归一化范围由 IOProfile 明确。

每个 shard 的 N 与 env_ids 顺序在 epoch 内固定。动作第一维、action_mask、expected_episode_ids 均为 N；mask 必须等于所有 ACTIVE 槽位。不能只推进其中一个活跃环境而假装其余环境保持静止。DONE 槽位不产生有效 transition，其终态观测缓存至 Reset；共享物理场景可继续内部推进，但不得改变对外缓存或污染仍活跃环境。

FULL_SHARD_ONLY 后端提前拒绝部分 reset；SUBSET_AT_CONTROL_BOUNDARY 才可重置子集。原生 backend 存在 autoreset 时，adapter 必须提取真实终态观测并保持显式 reset 外部语义；不能直接把 autoreset 后第一帧当成旧 episode 的 obs[T]。

### 9.2 请求与响应语义

| 操作 | 关键输入 | 关键输出/要求 |
|---|---|---|
| DescribeShard | scope＋epoch＋request_id | contract_version、IO shapes、env_ids、状态、周期、限额、next_command_seq |
| Reset | CommandHeader；有序 targets；预期旧 episode；可选 seed 或授权 case | 全批 StateBatch、reset_applied、previous_episode_ids、是否中断 ACTIVE episode |
| Step | 同一 CommandHeader；全批动作、mask、预期 episode、behavior_policy_version | 全批新状态、rewards、terminated/truncated、valid_transition、success_valid |
| GetCommandResult | scope＋epoch＋seq | NOT_SEEN、IN_PROGRESS、COMPLETED、EXPIRED；绝不执行环境 |

语言上下文包含 instruction_id、instruction_text、locale、context_version，与每个槽位对应。Describe 中 ReleaseBinding 新增 task_backend_binding_id(10)、backend(11)，旧字段号不改；SDK 与申请时绑定比对，发现不一致立即停止。首次 Reset 清空策略历史；中途指令变化必须更新 context_version，并按已注册 PolicyIO 决定历史边界。评测器真值和 hidden goal 不进入策略可见字段。

### 9.3 序列和超时

Reset/Step 共享从 1 开始的 command_seq。服务端在接受前校验整个批次、episode、范围、预算和缓存容量。校验失败不消耗序号、不会推进物理。接受后记录指纹与 IN_PROGRESS；相同 seq 和相同语义 body 返回正在执行或已缓存结果，不执行第二次；不同 body 为 SEQUENCE_CONFLICT。request_id 仅追踪，不参与指纹。

一个在途变更；第二个不同命令立即返回 SHARD_BUSY，不排队。客户端只在收到确定的已完成结果后使用 next_command_seq。至少保留最后一个完成结果至下一命令被接受或租约失效；旧序号摘要保留至 epoch 结束，上限 1,000,000 条。

RPC deadline 是等待时间，不是物理回滚。命令一旦被应用接受，即使客户端超时也应完成并缓存，或报告不确定副作用并将 shard 标记 POISONED。gRPC deadline 与重试的官方机制不能替代上述业务序列协议。[S06][S11]

| 场景 | SDK 必须做什么 |
|---|---|
| 响应超时 | 保留原请求 bytes 和 seq，查询该 seq；不发 seq+1 |
| IN_PROGRESS | 每 100ms 起退避到 1s 查询，受会话租约约束 |
| COMPLETED | 消费缓存，按结果更新 episode/历史/next_seq |
| NOT_SEEN 且确认同 epoch | 可重发完全相同原命令 |
| EXPIRED | 原观察无法重建；停止接续该轨迹，重置或换会话 |
| epoch 变化 | 标记轨迹中断、丢弃旧策略历史、重新 Describe＋Reset |
| 已有部分物理副作用的执行错误 | 不返回编造的半批 transition；POISONED，换 epoch |

网络错误通过 gRPC status 表示；已进入业务处理的错误通过 BusinessError 表示。command_accepted 是三态：true 已接受、false 确认未接受、缺省无法确认；不能把缺省当 false。proto 中定义 physics_effect 与 recovery_action，SDK 必须据此处理。

## 10 模型、评测与统计口径

模型接入只允许注册算法。权重、网络配置与归一化分别以 ArtifactRef 表达；只有 READY 产物可注册。模型验证在隔离执行环境中检查格式、key/shape、输入输出及一次 forward，不从 checkpoint 反序列化任意用户类，不在加载失败后自动退回不受限 pickle。

PolicyIO 在训练平台和评测策略 Pod 复用同一版本，环境端不执行模型预处理或反归一化。历史不足时重复 reset 第一帧；动作 chunk 初始为空，预测 `[N,H,Da]` 后执行前 K 步，`1≤K≤H`；每个实际控制步仍独立进入 env.step。任务结束、episode 替换或协议规定的语言边界清空对应槽位历史和剩余 chunk。采样种子以及模型推理 dtype 属于固定模型/运行配置。

### 10.1 评测工作流

用户选择 BenchmarkRelease＋READY 模型→BE 对全套成员解析唯一执行配对→冻结环境 RunSpec 与策略 PolicyWorkerSpec→按同质任务/profile 拆分→SCH 预留两侧资源、创建策略 Pod／Service→ready 后环境 Job claim 并握手→reset／OpenEpisode→每步 Act／原生 step／记录→CloseEpisode／结果 commit→核对覆盖率→清理两侧资源。

所有成员准入在同一创建事务完成；不能先跑前几个任务，再发现后面的模型 IO 不兼容。一个模型不能覆盖某成员时创建请求失败，用户应另注册匹配套件/模型，而不是静默丢弃成员。

### 10.2 固定计分规则

SUCCESS、TASK_FAILURE、POLICY_ERROR 都是一次有效测试结果；策略输出非法、经可信计算看门狗确认超出冻结模型计算预算或确定的策略失败按 POLICY_ERROR 计 0，不用基础设施重试把它变成功。传输 deadline 不直接等于模型超时。节点中断、租约丢失、策略 Pod 丢失、明确的引擎运行故障不伪装成策略成绩，按同 case 最多协议规定的 attempts 重试。

成员成功率 `s_i = success_i / valid_i`，没有 valid 时为 null。覆盖率 `coverage_i = valid_i / planned_i`。套件 preliminary_score 对当前有结果的成员按冻结权重平均，明确标注未完整；complete_score 仅在全部 planned case/repeat 有有效结果时返回。无完整覆盖时不能作为可比较整套成绩。

正式比较还要求非 Mock、协议和运行时证据已发布，且位于相同 comparison_class/protocol 分组。Mock 即使全覆盖也返回 eligible_for_comparison=false。移植任务与原生任务分别注册，不合并为官方基准成绩。

Job 的 SUCCEEDED 表示所有计划工作正常完成；0% 成功率的模型评测也可为 SUCCEEDED。已经接受的正常失败不自动重跑。基础设施未恢复导致剩余 case 缺失时，已有结果保留并报告 PARTIALLY_SUCCEEDED；全部无法完成为 FAILED。

### 10.3 策略 RPC 与状态归属

服务 `embodiedpolicy.v1.PolicyInference` 固定以下方法，完整字段号见 `contracts/policy.proto`，语义见 `docs/policy_separation_spec.md`。训练四个 RPC 不变。

| RPC | 契约摘要 |
|---|---|
| Describe | 核对模型、manifest 摘要、策略 runtime／adapter、IO、配对与 policy_epoch |
| OpenEpisode | 固定 env_id、episode_id 和 policy_seed；重复打开不重置已有历史 |
| Act | 一个控制周期的白名单观测与语言上下文；返回一个环境命令 |
| GetActionResult | 查询同一 inference_seq 的 pending／completed／expired 状态，不再推理 |
| CloseEpisode | 有界清理历史和 chunk；重复关闭幂等，不复活已关闭 episode |

Act 从 inference_seq=1、control_step=0 开始，一个 context 一个在途请求。相同序号同内容重放返回原动作，不再次改变历史、RNG 或动作队列；同序号不同内容冲突；过期缓存不重新抽样。Scope 含 project/run/attempt/shard/policy_epoch。模型输出最终为 ENVIRONMENT_COMMAND；Runner 只校验、执行、记录，不再反归一化。

每个控制周期都上传当前帧，PolicyServer 独占历史堆叠与 chunk 复用，即使本步只消费上次预测也不能漏帧。语言版本变化按固定规则清历史和 chunk。动作响应丢失后暂停物理并查询原请求；获取重放响应不能让环境 step 两次。策略端不接收 reward、成功标志或隐藏状态。

默认 lockstep：等待策略时仿真时间不推进，不用旧动作或零动作兜底。RPC 等待期限、模型计算预算、未知结果恢复期限分别冻结。任一进程丢失，当前未完成 episode 中断；换 attempt 与 policy_epoch、从固定 case reset，已提交成绩保留。首版不恢复隐藏状态，不热更新模型，也不切回本地算法。

### 10.4 两侧执行职责

| 责任 | 唯一执行方 |
|---|---|
| 观测字段／原生相机到公开 IO 布局的规范化 | 环境 Adapter；禁止夹带特权字段 |
| 图像裁剪、模型归一化、历史、语言编码 | 策略 Pod 的 PolicyIO |
| 模型前向、随机采样、chunk 队列 | 策略 Pod 的 PolicyAdapter／服务 |
| 当前动作合法性检查、物理推进、终止与评分 | 环境 EvaluationRunner／TaskRuntime |
| 计划、镜像与模型版本、身份、配额和双方清理 | 控制面与调度器 |

## 11 数据合成、导入与文件合同

### 11.1 生成器接口

生成前先比对配方与镜像安装的generator release/method/command_mode；缺包错版拒绝，不新建Job。

Generator 由内部 recipe 选择，输入包含 task/profile、采样 preset、质量 gate、目标数量、max_candidates、max_wall_seconds；DEMO_AUGMENT 还必须引用 READY、任务匹配且非 TEST split 的源数据。SCRIPT_PLANNER 不要求人工示范，也不接受多余 source_dataset_id。

`propose(candidate_id, seed)` 使用已注册的共用采样器生成合法语义初态；NATIVE_ACTION 配方用 `next_action`，SEMANTIC_GOAL 配方用 `next_goal` 经 GoalController 输出环境命令；`on_transition()` 更新阶段；`finish_candidate()` 输出结构化质量结果。特权状态仅供内部生成器/评测器，不进入模型输入或对外训练观测。

脚本/规划需同步机器人、物体、附着关系和允许接触；接触操作阶段需要任务反馈，不能仅提供自由空间无碰撞路径。扩增要明确源片段、参考对象坐标系、阶段边界、轨迹变换和重规划范围，再在目标后端执行验证。对铰链/推压等约束动作，不直接整体平移关节轨迹宣称可行。

### 11.2 预算和候选唯一性

生成候选 ID 为运行计划中的稳定索引；candidate seed 由 master_seed 与候选索引经注册确定性派生，记录实际值。基础设施 attempt 和 candidate attempt 分开计数。只有完整记录并通过质量 gate 的候选计入 accepted；失败原因、阶段和采样条件保留统计。

达到目标停止生成。达到硬预算但已有合格数据时 Job 为 PARTIALLY_SUCCEEDED、Dataset 为 PARTIAL；无合格数据为 FAILED/REJECTED。不得为了显示完成而把目标数量改小。重跑只接续未完成候选或生成新的编号，不重复发布同一 candidate。

### 11.3 标准分片

0.5 新生成数据输出 `internal.episode_shard.v2`：仍为一个 ZIP，含 index.json 和每 episode 数值 NPZ；v2 元数据强制保存执行来源，避免严格的旧 reader 静默忽略字段。v1 reader/writer 路线保留用于旧数据和导入，不对历史数据补造后端记录。示例 reader/writer 在 `dataset.py`，Schema 为 EpisodeShardIndex。图像也可存 uint8 NPZ；先保证无损原始数据，MP4 回放独立保存，不把有损回放当默认训练图像。

```text
shard.zip
  index.json
  episodes/000000.npz
  episodes/000001.npz
```

`obs__<registered_name>` 第一维 T+1；v2 中选记的 `state__<semantic_name>` 也为 T+1，但属于特权记录；`action__command`、rewards、terminated、truncated 第一维 T；`sim_time_ns` 为 INT64 的 T+1 单调序列，从 0 起。动作是 PolicyIO 逆变换后交给环境的命令，不是实际运动；可用时另记执行器命令和测量状态，名称不混用。

transition[t] 对齐为 obs[t]、action[t]、reward[t]、obs[t+1]。最后一帧必须是旧 episode 的终态，不能被 reset 后的新第一帧覆盖。数组不含 object dtype，不启用 pickle；浮点数据必须有限，声明过的缺失传感器需显式 mask，而不是随意 NaN。

EpisodeMetadata 固定任务/IO、source_family_id、split、T、数组路径与摘要；v2 还记录 ExecutionProvenance（唯一 backend、runtime、binding、controller、recipe、RunSpec 摘要），可移植 episode 必须记录采样初态和实际恢复状态的 artifact 引用及初始化映射 ID；扩增另有 parent_episode_id、candidate_id、object_poses_array_name、stage_ranges。阶段范围采用 `[start_step, end_step_exclusive)`，不得越过 T；源数据缺少所需对象轨迹或阶段信息时拒绝扩增，不伪造标签。

### 11.4 文件安全与来源

导入与校验均在 CPU/内存/时长受限进程中。限制 ZIP 路径、条目数、总解压量、嵌套 NPZ 解压量、NPY shape/dtype 与实际字节数；校验 SHA256 后读取。示例分片上限 256 MiB，最多 4096 条目；大数据拆分，不扩大单个 Python 进程无限读入。

生产源家族由导入器基于源内容指纹分配，重复导入应复用同一家族；不信任上传者通过改 episode_id 绕开重复检测。同家族所有随机化、跨后端、跨数据集派生物保持同一 split。正式 TEST 案例与扩增输入隔离；项目用户不能通过训练 Reset 获取保留测试初态。

### 11.5 跨后端选择不是动作回放与数据混合

一个生成作业只产出一个绑定的数据集，主键和来源家族继续沿用既有规则。相同采样 seed 本身不代表各引擎得到相同初态；需要对照时，先输出 CANONICAL_SCENE artifact，然后各后端分别映射、记录 actual state，并检查允许误差。

人工示范扩增默认 source_transfer_policy=SAME_BINDING；源数据没有匹配的绑定来源时拒绝。只有发布了 VALIDATED_RETARGET 配方、retarget_adapter_id 并完成源数据资格检查时，才能读取源阶段／物体参考系／末端目标，在所选目标后端重新规划和执行。不能把原始动作数组直接跨引擎复制；源 TEST 数据仍禁止用于扩增。

本需求不要求把不同后端数据混合。用户按不同作业获得独立版本；训练前只有机器人、IO、动作单位/参考系、控制周期满足兼容性或存在已验证转换器，才能显式组合。来源、配方和 source_family_id 必须保留，不能因换后端就重新分配 TRAIN/TEST。

## 12 Kubernetes、网络与 SRE 绑定

本节属于后续集群部署，不是本地阶段的启动依赖。本地进程按相同的版本固定、取消屏障和结果身份原则实现，但不宣称具备生产租户隔离或K8s故障恢复。

评测分片使用一个环境 Job＋一个专用策略 Pod 和 Service，不为每 episode 重建模型。生成 Job 仍只有选定引擎，持续训练每 shard 一个环境 Pod且不创建策略 Pod。服务发现精确绑定 instance/epoch。一个 SESSION 的全部 shard 使用同一冻结 runtime、profile、binding；恢复只换实例/epoch，不换引擎。K8s Job 可能重复启动程序，`backoffLimit:0` 和 `restartPolicy:Never` 只能减少双层重试，不能保证 exactly-once。[S12]

`deploy/render_worker.py` 在 EVALUATION 模式必须同时接收 `--policy-spec` 并调用 `render_pair.py`，生成两份配置、环境 Job、策略 Pod、专属 Service 和 NetworkPolicy；生成／训练仍渲染单引擎工作负载。实例名由 run/shard/attempt 的哈希稳定生成。image 必须 digest 固定；Mock 镜像默认拒绝生产渲染，需要显式 `--allow-mock` 才能输出演示清单。大 RunSpec 超出 ConfigMap 预算时，发布为不可变 artifact，挂载最小可信索引再下载。

| 配置项 | 本次初始配置 | 负责验证 |
|---|---|---|
| 控制 API | HTTPS；管理服务 8080 内部端口 | BE/SRE |
| 训练数据 RPC | TLS；50051；短期 project/session/shard/epoch token | SDK/SRE |
| 评测策略 RPC | TLS；50052；project/run/attempt/shard/policy_epoch＋有效环境租约 | POL/ENG/SRE |
| 策略 health | 9001；模型加载／预热后 ready | POL/SRE |
| Worker health | 9000；startup 最长 600s 的模板预算 | ENG/SRE |
| 单消息上限 | 32 MiB 请求/响应；同一 shard 1 个在途、0 排队 | SDK/ENG |
| Worker 租约 | 心跳 30s，TTL 90s | SCH；不得把此值混成训练会话 TTL |
| 训练会话租约 | 默认 120s，60..600s；硬截止默认 3600s，最大 86400s | BE/SCH |
| HTTP 幂等记录 | 24h；原请求同键重放 | BE |
| 结果与缓存 | 原始产物不可变；孤立上传默认 24h 后可清理；已引用数据不按孤立规则删 | DATA/SRE |
| 容器清理 | SIGTERM 宽限 60s；Job 结束资源 TTL 模板 24h | SCH/SRE |

策略执行 profile 还冻结 rpc_wait_timeout_ms（默认5000）、max_prediction_compute_ms（默认30000）、recovery_deadline_ms（默认60000）与 startup_timeout_seconds（默认600）。前两个不是同一个超时；模型计算看门狗及真实资源预留在当前 CPU Mock 中未实现。

默认两 Pod 独立分配资源，优先同节点只是软亲和性。环境1 GPU＋策略1 GPU在普通独占分配下就是2 GPU预算，不能因为属于同一个评测作业就申请一次再透传全设备。[S15] GPU time-slicing 不提供显存和故障隔离，只有经过实测的新资源 profile 才可启用。[S16] 普通 K8s 不原子调度两 Pod，Controller 必须处理部分调度、启动超时与孤立策略 Pod；Job TTL 不会替 Controller 清理独立 Pod。资源预留只是配额账本，不是 GPU 可用性的保证。

这些数值是明确的工程默认值，不是测得的 SLA。资源 profile 的 CPU、GPU、内存、并行数经目标任务压测后发布，接口字段不随测量改名。集群升级不得偷偷改变已发布引擎依赖。

节点通过 device plugin 分配 GPU，不写死宿主 GPU0，不设置全设备可见绕过调度。LIBERO 验证 EGL；ManiSkill 验证 Vulkan；Isaac Lab 按 AppLauncher 顺序启动、确认 headless 相机已启用。[S02][S04][S05][S10] 只检查 `nvidia-smi` 不能作为渲染成功证据。

生产容器运行非 root、只读根目录、独立可写 work/tmp/cache/shm，默认禁止提权和 hostPath。Reconciler 有管理目标 namespace Job/Pod/Service 的最小 RBAC；Worker 默认无 K8s API 权限。TLS、对象存储短期授权和 workload identity 的实际配置由 SRE 绑定，禁止把用户 access token 放到 RunSpec。

## 13 联调顺序与责任交接

本地阶段先执行项目根 `docs/local-development.md` 的 L0–L4：启动平台、持久化目录与运行、真实环境检查、多个 benchmark、再接正式模型评测。下列 M0–M5 继续作为完整集群 V1 路线；其中 M2 的 PostgreSQL/K8s 是后续集群验收，不阻塞本地 SQLite/进程实现。

**M0 契约自检：** 全组安装工具环境并执行 `make generate && make test`。前端加载 OpenAPI，SDK 加载 proto，DATA 读取示例分片。任何一组发现字段缺口先提交合同变更，不在自己模块中补私有字段。

**M1 无 GPU 联调：** 先运行 `make policy-demo` 验证独立策略进程与真实本机 gRPC。 `make mock` 启动真实 HTTP/gRPC；前端完成目录→模型→评测请求→状态页；SDK 执行 Describe→Reset→Step→超时查询/同命令重放；DATA 完成 zip/npz roundtrip。Mock 状态库在内存中、鉴权是开发替身，不能当作生产安全与持久化通过。

**M2 持久化与调度：** BE 实现同签名业务服务和 SQL 事务，SCH 接 fake Scheduler 后替换为真实 K8s。验证重复 outbox、取消竞争、旧租约提交、跨项目引用和资源回收。前端和 SDK 请求合同不变。

**M3 单条原生链路：** ENG-L 发布候选 LIBERO runtime；POL 发布独立策略镜像、真实检查点和 golden IO。用两个工作负载沿同一评测合同执行固定案例并对照原生 runner。合格后再标记已发布，而不是把示例 digest 替成某个镜像名就视为完成。

**M4 同任务可移植验收：** 保留三个原生基准链路回归；选一个共同可移植任务，按 MuJoCo→SAPIEN→Isaac Sim 分别执行脚本/规划生成和训练环境协议验证。两种生成方法按声明的后端组合分别产出可消费数据；标为全后端支持的方法必须逐一验收。不同引擎不必同时启动，也不要求轨迹/成功率逐帧相同。

**M5 训练与故障验收：** 每次会话固定一个后端，按已发布组合分别完成独立训练平台的真实推理、采样和一次模型更新；仿真侧不加载训练模型。故障注入覆盖 Deadline、断连、Pod/节点丢失、过期 fence、重复提交；产出性能和稳定性报告。

| 交接 | 生产者必须给出 | 消费者确认 |
|---|---|---|
| ENG→BE | RuntimeBundle、Task/IO/Profile、证据与 artifact 摘要 | Schema 与准入引用全部可解析 |
| POL→ENG/SDK | PolicyRuntime、AdapterRelease、策略 RPC、golden IO、chunk规则 | 不安装算法也能完成远端握手、推理与重放 |
| DATA→TRAIN | READY/PARTIAL manifest、分片、来源和 split | 官方 reader 校验后可训练消费 |
| SCH→SDK | shard端点、epoch、TLS身份、短期凭据 | Describe 返回合同版本和实际形状一致 |
| QA→发布负责人 | 当前版本全部 CPU 契约测试＋真实 G01..G10 证据 | 分清 Mock、原生、集群、性能四类证据 |

## 14 发布门与本交付的验证范围

以 `validation/VALIDATION_REPORT.md` 和原始 junit／网络日志为本轮执行事实。CPU 测试覆盖原有任务可移植合同、HTTP 与训练 gRPC，以及新增远程策略的身份核对、历史/chunk、随机重放、过期结果、模型权限分离、规格配对和双工作负载渲染。另有两个独立 OS 进程之间的真实本机 gRPC 演示；不是两个已构建容器，也不是真实模型或机器人。

`make mock` 是内存控制服务与 toy 训练环境；`make policy-demo` 单独启动 toy 策略子进程。它们不实现生产协调器、GPU 推理 watchdog、工作负载身份、TLS、模型预热或原生引擎。Mock 生成／导入接口仍只做准入，不能视为生成器已完成。

本轮未执行官方protoc／grpcio-tools编译。两份 proto 使用受限离线 parser 生成 descriptor，由官方 Protobuf runtime 与真实 gRPC 测试；未把它等同官方编译和跨语言通过。`make proto-official` 是发布必经门。SQL 未执行到 PostgreSQL，K8s 未送目标 API server，原生镜像未构建、真实模型未加载。完整验收需 G01..G10、可移植任务 P01..P08 以及策略分离 SP01..SP10 三组证据。

## 15 版本变更与旧稿迁移

本轮为0.6.1打包修订：旧0.6运行/目录保留，新运行发布新的精确版本组合，不猜测历史包版本。HTTP路径和两套RPC不变，严格JSON新增字段同步升级。详见migration_0_6_to_0_6_1.md。

0.6.1 为当前开发基线；此前 0.4、0.5 目录与历史原件不修改。外部 HTTP 仍使用 `/v1/projects/{project_id}`，评测请求仍是 BenchmarkRelease＋model_id。沿用0.6已有的策略规格、授权和访问接口；本轮不新增路径。模型形状源、Schema、OpenAPI、示例、Mock 与测试在同一版本同步。

环境 `RuntimeBundleRelease.policy_adapter_ids` 删除，兼容算法改由 PolicyRuntimeRelease 和 EvaluationExecutionProfile 绑定。环境 RunSpec 删除内联 model，改成 remote policy 身份；新增 PolicyWorkerSpec 只交给策略端。EpisodeResult 必须带固定 PolicyResultIdentity。严格 JSON 不是无条件向后兼容，旧发布物原样归档，不拿 0.6 解析器强读历史快照。

训练 simulation.proto 四方法及字段号保持；Describe合同版本为0.6.1；policy.proto独立服务版本仍为1.0.0。保留端点版本分流，旧会话按旧配置完成或有界停止，不在正在执行的 episode 中换实现。回滚只影响新准入，不把已拆分 attempt 降级为进程内推理。

迁移责任见 `docs/migration_0_5_to_0_6.md`：BE 注册策略目录、双规格与权限；SCH 实现双资源与生命周期；POL 交付镜像／五方法服务；ENG 删除被评测模型加载并接入 PolicyClient；QA 审核镜像权限与真实双端证据。不得只更新文档而保留旧同容器执行路径。

### 15.1 部署绑定项

| 输入 | 提供者 | 缺失时的行为 |
|---|---|---|
| 节点、GPU、TLS、namespace、工作负载身份 | SRE | 不发布真实资源或公网服务；CPU Mock 可独立开发 |
| 环境及策略镜像仓库、产物存储与授权 | BE＋SRE | 不使用示例地址、摘要或静态令牌补位 |
| 原生任务 commit、资产和参考轨迹 | ENG | 环境运行时保持 DRAFT |
| 独立算法镜像、检查点、预处理 golden | POL／训练团队 | 模型／执行配对不发布；不回退本地策略 |
| 源示范与阶段／物体语义 | DATA | 缺字段只提供允许的导入用途，不伪造扩增能力 |
| 两侧启动预算、GPU容量、吞吐测量 | SCH＋POL＋ENG＋SRE | 未测组合不承诺性能或完整资源隔离 |

## 16 参考依据

以下资料用于核对原生接口和工具行为；架构、模块分工、预算和字段设计属于本方案决定。原有 [S01]–[S12] 沿用 0.4 基线于 2026-10-20 核对的来源；[S13]–[S14] 沿用0.5核对资料；本次新核对 [S15]–[S18]，日期2026-10-22。生产采用的源码 commit 仍须由 ENG 固定并实测，不能把可移动的 master/main 当发布版本。

[S01] LIBERO 官方项目与最小执行示例：https://github.com/Lifelong-Robot-Learning/LIBERO

[S02] LIBERO ControlEnv/OffScreenRenderEnv、reset 与初态恢复：https://raw.githubusercontent.com/Lifelong-Robot-Learning/LIBERO/master/libero/libero/envs/env_wrapper.py

[S03] LIBERO 原生目标判定与 step：https://raw.githubusercontent.com/Lifelong-Robot-Learning/LIBERO/master/libero/libero/envs/bddl_base_domain.py

[S04] ManiSkill 安装与渲染依赖：https://maniskill.readthedocs.io/en/latest/user_guide/getting_started/installation.html

[S05] Isaac Lab AppLauncher：https://isaac-sim.github.io/IsaacLab/main/source/tutorials/00_sim/launch_app.html

[S06] gRPC Deadlines：https://grpc.io/docs/guides/deadlines/

[S07] PostgreSQL SELECT / SKIP LOCKED：https://www.postgresql.org/docs/current/sql-select.html

[S08] FastAPI OpenAPI 与类型功能：https://fastapi.tiangolo.com/features/

[S09] Pydantic JSON Schema：https://docs.pydantic.dev/latest/concepts/json_schema/

[S10] NVIDIA Container Toolkit 图形能力：https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/docker-specialized.html

[S11] gRPC Retry：https://grpc.io/docs/guides/retry/

[S12] Kubernetes Jobs：https://kubernetes.io/docs/concepts/workloads/controllers/job/

[S13] MetaSim 任务语义与后端分层：https://roboverse.wiki/metasim/concept/task

[S14] MetaSim Handler 生命周期与状态接口：https://roboverse.wiki/metasim/concept/handler

[S15] Kubernetes GPU 调度：https://kubernetes.io/docs/tasks/manage-gpus/scheduling-gpus/

[S16] NVIDIA GPU time-slicing：https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-sharing.html

[S17] OpenPI LIBERO 独立 runtime/server 示例：https://raw.githubusercontent.com/Physical-Intelligence/openpi/main/examples/libero/compose.yml

[S18] OpenPI 远程推理：https://raw.githubusercontent.com/Physical-Intelligence/openpi/main/docs/remote_inference.md

[S19] NVIDIA Isaac Sim 6.2.0 发布说明与 PhysX/Newton 更新（2026-10-22 核对）：https://docs.isaacsim.omniverse.nvidia.com/latest/overview/release_notes.html

[S20] NVIDIA Isaac Sim 6.2 / Isaac Lab 固定版本安装指引（2026-10-22 核对）：https://build.nvidia.com/playbooks/isaac/instructions

OpenPI 官方示例展示独立策略服务和环境客户端的部署方式。[S17][S18] 本平台未采用其特权／设备透传设置，且自定义 gRPC 与其 websocket 不直接互通；需要注册策略适配器和 IO 对照。架构、字段和默认预算是本设计决定，不是上游项目对本平台的兼容承诺。
