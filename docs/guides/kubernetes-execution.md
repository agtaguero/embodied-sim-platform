# Kubernetes 执行资源池

对象存储部署由多个 API 副本共用 PostgreSQL 和版本化 S3。独立编排器通过数据库租约选主，
主实例调用 Kubernetes HTTPS API 创建、观察和回收 Job/Pod。每个 attempt 使用一个 Pod，
模拟器、策略进程和子进程监管留在该 Pod。部署步骤见[独立 API 与编排器](#独立-api-与编排器)
和[固定能力镜像与 profile v2](#固定能力镜像与-profile-v2)。

## 既有 SQLite 与 PVC 部署

- 控制面保留独占本地/RWO 数据根，包括领域 SQLite 和 `cluster-attempts.sqlite3`。
  所有 Pod worker 均不打开控制面数据库；不要将 SQLite WAL 放入 RWX/NFS。
  部署固定为一个副本、一个 uvicorn worker，并使用 Recreate 更新；同一数据根的独占
  owner lock 阻止第二个控制面。不能将多个独立数据根作为同一业务控制面的扩容方案。
- 输入和输出使用跨节点可挂载的 RWX PVC。控制面分别挂载为 `controller_input_root`、
  `controller_output_root`；worker 用 `input_root`、`output_root`。模型/官方源另用只读挂载，
  或放入经过资格验证的 runtime 镜像。
- 所有 profile 指定不可变镜像 digest、允许的固定 handler、CPU、RAM、最低 VRAM、临时空间、
  时间预算。资源数值由管理员按真实执行验证制定；示例中的数字只展示格式，不授予模型资格。
- worker 镜像必须已安装该 handler 的锁定依赖和独立原生运行环境。
  [Dockerfile.worker](../../config/kubernetes/Dockerfile.worker) 只向已安装环境的基础镜像复制源码，
  不安装权重、不复制主机虚拟环境，也不把普通 Python 镜像视为可运行所有模拟器的镜像。
  profile 的 `command` 仅可指定镜像内 Python 路径，后续参数固定为
  `-m local_platform.cluster_pod`（Pod 入口包，持有固定 handler 注册表），所有原生任务经过
  `cluster_execution/worker.py` 的启动 fencing。

按部署实际修改 [RBAC](../../config/kubernetes/rbac.yaml)、
[PVC](../../config/kubernetes/storage.example.yaml)、
[profile 配置](../../config/kubernetes/cluster.example.json) 和
[单副本控制面](../../config/kubernetes/controller.example.yaml)。示例含明确占位符，不能原样发布。

```bash
docker build -f config/kubernetes/Dockerfile.worker \
  --build-arg RUNTIME_IMAGE=<已安装运行环境的镜像@sha256:摘要> -t <工作镜像标签> .
kubectl apply -f config/kubernetes/rbac.yaml
kubectl apply -f <已配置的PVC清单>
kubectl -n sim-platform create configmap sim-platform-cluster-config \
  --from-file=cluster.json=<已配置的cluster.json>
kubectl apply -f <已配置的controller清单>
```

构建并推送镜像后，将仓库返回的 digest 写入 profile。生产 callback 使用 HTTPS；私有 CA
需要放入运行镜像的信任库。隔离开发集群可显式设置 `allow_http_callback: true`。
Kubernetes API 始终校验 TLS；默认使用自动轮换的 ServiceAccount token 文件和 CA 文件，
外部控制面也可配置 `client_certificate`、`client_key`。不在配置 JSON 或任务中传递 token 内容。

`SIM_PLATFORM_EXECUTION_BACKEND=kubernetes` 和 `SIM_PLATFORM_CLUSTER_CONFIG` 选择集群后端；
`SIM_PLATFORM_ALLOWED_HOSTS` 明确列出 callback/工作台主机名。工作台与 API 的访问令牌由
`sim-platform-access` Secret 注入 `SIM_PLATFORM_AUTH_TOKEN`；worker 回调只用各 attempt 的 token，不需要它。
profile 的 `routes` 为可信业务
入口选择资源池；同一 handler 有多个 profile 时必须明确路由，不由客户端调低预算。

示例完整列出各入口，镜像摘要、GPU 产品/容量、环境路径和资源数值均须按目标部署替换。
`cpu-data` 处理普通数据任务。`cpu-export` 独立安装官方 LeRobot 读写器，统一处理 HDF5 和 LeRobot v3 导出。
能力检查与导出必须使用同一 profile 和镜像摘要。`cpu-inspection` 需要其检查器依赖。渲染、模拟器、
模型和托管外部策略分别配置运行镜像。JSON 中的资源数值仅是示例，实际预算按集群验证。
`dispatch_workers` 配置控制面的并发协调线程。生成批次省略 `max_inflight` 时沿用这项预算。
显式设置的批次上限仍然生效，Pod 的实际资源准入由 Kubernetes 完成。

| 业务入口/route | 固定 handler | 示例 profile 与选择规则 |
| --- | --- | --- |
| `official_acquisition`、`composition_preview`、`dataset_composition` | `cli.data_acquisition`、`cli.data_composition` | `cpu-data` |
| `rollout_check`、`rollout_delivery`、`dataset_inspection`、`dataset_preview` | `cli.rollout_check`、`cli.rollout_delivery`、`dataset.inspect`、`dataset.preview` | `cpu-data` |
| `dataset_export` 和导出能力检查 | `cli.dataset_export`、`cli.lerobot_export`、`dataset.export_capabilities` | `cpu-export`，使用 `worker-lerobot-export` |
| `dataset_import`、`dataset_download`、`dataset_publication` | `cli.dataset_transfer`、`generation.publish` | `cpu-data` |
| `asset_inspection`、`scene_inspection`、`runtime_inspection`、`resource_evaluation_inspection` | `cli.resource_inspection`、`cli.scene_composition`、`runtime.probe`、`runtime.resource_evaluation` | `cpu-inspection` |
| `resource_trial`、`composed_task_inspection` | `cli.resource_execution`、`cli.composed_tasks` | `mujoco-resource-rendering`，预算包含原生渲染 |
| `model_validation.<algorithm>` | `service.model_qualification` | `libero-groot17`、`libero-pi05`、`libero-oft`；缺少算法 override 时才查 `model_validation` |
| `robotwin_model_validation`、`robocasa_model_validation` | `service.model_qualification` | `robotwin-pi05`、`robocasa-pi05`，完整资格流水线同 Pod |
| 已注册模型的 native、`generic_run`、`qualified_composed_instances` | `service.native[_preflight]`、`service.evaluation[_preflight]`、`service.resource_evaluation[_preflight]` | 自动使用该模型已冻结的 `cluster_profile_id`，重新核对 profile/image/证明及 handler 授权 |
| `external_model_validation[.<deployment_id>]` | `service.external_validation` | `managed-external-model`；不同托管配置使用 deployment override，后续模型评测自动沿用对应验证 profile |
| 无注册模型的 `generic_run`、`qualified_composed_instances` | 对应 evaluation/preflight handler | 使用业务 route；不会通过请求参数选择更低资源 profile |
| `maniskill_native`、`simpler_native`、`robodojo_native` | `service.native`、`service.native_preflight` | 各自使用对应的 `native-*` 镜像，执行时重新预检 |
| `native_catalog.<source>` | `service.native_catalog` | ManiSkill 和 Simpler 的展示目录。单 worker 可复用授权该 handler 的执行 profile。ManiSkill 配对执行需明确配置同一仿真镜像的 CPU 目录。每次读取最多等待 `startup_seconds` + 60 秒，超时取消 Job。结果及失败按 profile 与镜像摘要缓存至多 60 秒 |
| `generation.<provider>` | `generation.freeze`、`generation.catalog`、`cli.generation` | 示例列出当前所有 provider；同一任务的 freeze 与执行使用相同 profile |
| 可选 `generation_catalog.<provider>` | `generation.catalog` | 仅展示扫描可单独配同 image 的 CPU profile；不授权实际生成 |
| `capture.portable`、`capture.maniskill`、`capture.robotwin` | `capture.catalog`、`capture.freeze`、`capture` | 按 recipe 选择 MuJoCo、ManiSkill、RoboTwin profile，整段交互会话保留同一个 Pod |
| `capture_publication` | `capture.publish` | `cpu-data`，读回完整录制并形成发布产物 |

单独构建的环境镜像可在 `routes` 配置 `generic_run.<benchmark>`，例如将
`generic_run.maniskill` 指向通过本站验证的 ManiSkill 环境 profile。可选基准为
`maniskill`、`libero`、`robocasa`、`robotwin` 和 `simpler`。该 profile 必须
分配 GPU，同时声明 `runtime.probe`、`service.evaluation_preflight` 和
`service.evaluation`，不能带策略容器或外部模型宿主。使用 CPU 物理仍需满足
原生执行的设备要求。示例映射不提供可直接发布的镜像或显存验收证明。

对象存储模式下，环境镜像可以复用同一基准已登记的 `source_artifact`。
例如 LIBERO 的 `libero-native/libero-vla-default.v1` 可提供资源、BDDL 和初始状态。
为 `generic_run.libero` 指向的 profile 配置 `evaluation_input_replicas` 的 `claim` 和
`source` 后，检查、预检和运行共享已封存的只读目录。该 profile 只能包含上述三个入口，
不能绑定模型。缺少封存配置时，按原有流程逐任务准备已绑定的输入。无需外部输入的镜像
可以不绑定 source。登记回放轨迹不保证场景资源齐全，仍需实际运行检查。

一旦配置其中一条，只有明确列出的基准才能发起环境检查和通用运行。未列出的
基准仍可浏览，不会回退到唯一候选或通用镜像。未启用分基准路由的站点保留
原有 `runtime_inspection` 和 `generic_run` 行为。模型评测仍使用已登记的
模型资格和冻结 profile。

工作台主动刷新时，每个已配置基准独立检查。对象存储模式下，重复请求共享
各自的检查任务。系统页硬件信息属于控制端，基准检查只采纳目标镜像中
清单一致的同名结果。展示缓存不能放行执行。单项和整套任务均在实际镜像预检，
整套预检全部通过才一次性创建运行。预检后若路由、profile 或镜像摘要变化，
需重新冻结。

离线试点从所有 profile 的 `handlers` 和路由表同时移除 `cli.data_acquisition`，也移除 `official_acquisition` 路由。仅删路由仍可能选中唯一声明该处理器的 profile。未配置时，新获取、重新获取和可能触发下载的复核在入队前返回原因，已有操作仍可查询或取消。配合网络策略限制任务出站，启用官方获取前复核来源和传输预算。只有数据处理镜像时也不声明导出处理器，工作台保留已有导出文件的下载入口。

同一次目录读取只索引当前文件修订，连续成员共用一份已验清单。再次读取时重新解析，逐个文件仍核对长度和摘要。
托管检查和提交前复验都会对照发布行。冷读校验指定版本的完整内容，已有同摘要副本时向对象服务确认原版本和长度。
缺少发布行、内容或版本时不能靠副本获得资格，存储暂时不可达也不视为检验通过。普通列表不增加这项远程检查。

普通数据集 ZIP 下载和 HDF5、LeRobot 训练导出在对象存储模式下从已登记的文件修订和对象版本读取。准备输入时只暂存索引，
按清单逐件把数组流入工作节点的冻结输入。发布行变化、对象缺失或末块校验失败时终止，不读取最新版本或本机旧副本。
命中已封存的输入时跳过重复上传，仍读完源版本，防止原件缺失被缓存掩盖。只在实际下载或导出时准备这些输入。
训练导出按独立导出节点预算检查输入，在复制结果和写入索引前复核发布记录。原生验收另有数据检查、官方读回和登记前复验。
直接流式读取对象时，末块（最多 1 MiB）等到确认文件结束且摘要一致后才发出，避免损坏的 ZIP 被客户端按长度判为完整。
创建分片会话时，若对象端明确返回 403 或 429 且 SDK 未重试，当前请求仍报错。下次可用同一上传记录再试。
连接中断或结果不明时只接管唯一匹配的远端会话，不自动重复创建。
普通下载节点须能同时容纳输入和未压缩 ZIP，单文件上限与文件数限制仍然生效。准备时检查大小下界，
最终上传按实际文件和作业剩余空间核对。原生文件格式和成功标记保持不变。

模型的资格、预检和执行不能通过不同 profile 复用证明；模型路由来自已登记的资格记录，
客户端无权指定 profile。管理员修改 profile/image 后，需要重新资格验证并冻结新任务。
多个 VLA 算法不必修改同一全局 route 来切换。算法专用 override 在注册时选择并保存。

控制器从已校验的计划和可信配对配置检查任务范围，再决定是否创建远程预检。
Simpler Bridge 使用计划内的检查点，Visual Matching 必须选模型。
LIBERO 的 GR00T 和 OpenVLA-OFT 配对仅接收 LIBERO-10 任务，π0.5 保留四个默认套件。
检查逐条读取冻结的任务 ID，即使同一计划只有一条流越界，也会在排队前拒绝。
此步骤不读取权重或重扫资产，worker 仍要验证模型、原生协议和实际挂载的输入。

固定实例工作台向 `POST /api/resource-evaluation/plans` 发送 `Prefer: respond-async`。
在 PostgreSQL 集群部署中，新请求返回 HTTP 202 和校验编号。可从响应的 `Location` 重读进度，
或按实例版本查询 `GET /api/resource-evaluation/plan-checks?version_id=...`。编排器接管时沿用原请求与已受理的子任务。
同一幂等键重发保留原结果，同键异参返回 409。同步创建继续返回 HTTP 201。
执行前和恢复时重新核对当前模型资格、目标镜像、profile、资源版本及封存产物。身份相符可读回已有预检，
模型资格或检查输入改变时按新身份验证。

原生评测工作台在分离 API、PostgreSQL 和版本化 S3 的部署中，使用
`POST /api/{协议入口}-executions/preview` 及 `Prefer: respond-async`。
目标镜像及输入均可固定时，HTTP 202 携带 Task ID、修订号和可刷新的 `Location`。
原 Task 支持带修订号的取消。通过后，冻结请求用 `check_id` 指定该次校验。
服务逐次核对方案、模型资格、镜像摘要、profile、固定输入和当前 attempt 的封存结果。
输入或镜像变化后重新校验，旧编号用于新输入时返回 409。同步客户端仍可使用原预检与冻结接口。
运行或重试时，工作台显示目标 profile 的墙钟上限，显式超限的请求在入队前返回 422。
协议规定的 episode、预热、步数上限和计分沿用已冻结的方案。

在 PostgreSQL 集群上，工作台冻结数据生成配方时也向 `POST /api/generation-plans` 发送
`Prefer: respond-async`。HTTP 202 携带校验编号，刷新页面后可按 `Location` 查询进度和最终计划编号。
同步调用沿用 HTTP 201。控制器恢复后继续原校验，同键异参返回 409。只有目标镜像、
配方和固定输入绑定相符，且原 Worker 的封存结果通过读回校验时，才复用原生预检。
每次冻结都重新核对当前配方资格及请求预算，使用可变挂载的任务重新运行原生预检。

示例的 `generation-maniskill` 等家族 profile 是部署分组示例。只有同一镜像实际包含该组
每个 provider 所需的独立运行环境、源码与资产，才能保留这种分组；否则按 provider 拆分
profile，并将对应 `generation.<provider>` route 指向其真实镜像。资源预算需覆盖组内最大
已验证需求。不同算法的模型资格仍各自登记，不能以共享 GPU 型号代替模型或镜像资格。

配置还列出固定 CLI 的内部阶段入口，例如 `cli.vla_validate`、原生 probe 和 qualification
capture；这些单阶段 handler 便于同镜像调用，不产生完整模型资格。只有
`service.model_qualification` 完成全部阶段并被控制面登记后，模型才获得执行授权。

模型验证 POST 入口接受可选的 `Idempotency-Key`。工作站按项目、模型家族与提交参数保存回执，
重发可读回原登记，包括已取消的结果。同键异参或资格轮次改变返回 HTTP 409。工作站重放只比对
登记参数与轮次，执行时核验当前安装。集群回执还绑定执行 profile 和镜像摘要，
已受理回执的参数、执行配置或资格证明不再匹配时，原键重发返回 HTTP 409 和
`Idempotency-Status: terminal`。新请求遇到已恢复登记冲突时也返回 HTTP 409，响应省略该标头，
数据库不写入新回执。核对重复登记、进行中的资格或恢复后的证明，再重试提交。

集群资格 Worker 成功停机后，封存对象暂时不可读或控制器副本无法安全读取缓存时，
登记保持 `VALIDATING`，阶段为 `publishing`。控制器按退避间隔重试原 attempt 的发布，仍可调度其他登记。
同一次发布连续六次因副本缓存失败时，发布结束并保留原 attempt。工作台显示失败原因，
VLA 登记为 `REJECTED`，RoboTwin 和 RoboCasa 登记为 `BLOCKED`。运维可按登记的发布 attempt
查询编排器日志，检查对应副本的缓存目录和索引。

拆分部署使用与控制面同一提交的[业务迁移序列](../../local_platform/persistence/migrations/)，其中包含模型资格登记、共享比较报告，以及能读取含 NUL 的运行与批次投影。升级顺序见本页“副本缓存和观测”前的数据库迁移说明。

## 独立 API 与编排器

独立入口共用已完成迁移的 PostgreSQL 权威库。API 提供任务提交、状态、取消、Run 历史与日志查询，以及内部 worker 回调。切换入口前排空旧控制器。数据库兼容锁防止旧调度进程与新协议同时领取任务。

管理员使用迁移身份为预置的 API 数据库角色授予所需权限。API 只挂该角色的连接文件、所有 API 副本共用的平台认证 Secret、TLS 证书和公开的 profile 配置。API ServiceAccount 关闭自动挂载。编排器单独挂运行库连接文件、attempt 签发密钥及自己的 ServiceAccount；业务 Pod 只获得当前 attempt 的令牌。

```bash
python -m local_platform.persistence.access --credential-file "$MIGRATION_DSN_FILE" --api-role sim_platform_api
python -m uvicorn local_platform.app.split_api:create_api --factory --host 0.0.0.0 --port 8443 \
  --ssl-certfile /etc/sim-platform/tls/tls.crt --ssl-keyfile /etc/sim-platform/tls/tls.key
```

API 的配置使用 `SIM_PLATFORM_DATABASE_CREDENTIAL_FILE`、`SIM_PLATFORM_AUTH_TOKEN`、`SIM_PLATFORM_CLUSTER_CONFIG`、`SIM_PLATFORM_DATA`。`/livez` 检查进程，`/readyz` 检查数据库及其接单状态。编排器另外需要 `SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE`。对象模式通过 `SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE` 访问版本化 S3，并为每个副本配置可写缓存。PVC 模式需要预先挂载输入及输出卷。

对象端点使用私有 CA 时，在控制和任务命名空间分别预置同名、同内容、带版本号的只读
[ConfigMap](https://kubernetes.io/docs/concepts/configuration/configmap/)。`ca.crt` 保存 PEM 信任链，
不含私钥。Chart 的 `objectCAConfigMap` 填该名称，`allowHttpObjectStore` 保持关闭。
API、编排器和独立迁移进程的 [Boto3](https://docs.aws.amazon.com/boto3/latest/guide/configuration.html)
使用 `AWS_CA_BUNDLE`。通过 Python 标准库传输的进程由
[OpenSSL](https://docs.openssl.org/3.0/man3/SSL_CTX_load_verify_locations/) 读取 `SSL_CERT_FILE`。
Chart 给控制服务设置两项，独立迁移时两项均须指向迁移环境中的受信文件。该设置影响进程的默认
信任链，若进程还访问其他受信 HTTPS 服务，需提供完整的合并证书包。

编排器通过 `SIM_PLATFORM_WORKER_OBJECT_CA_CONFIG_MAP` 将任务命名空间的公开证书挂给暂存容器
和主 worker，回调的 `callback_ca_config_map` 单独配置。分别核对
[管理、浏览器和 worker 端点](local-development.md#隔离环境的版本化对象存储)的名称、证书和端口。
先试读桶版本状态，再用最小任务验证签名 GET、PUT 和错误证书拒绝。轮换时新旧 CA 需有重叠期。
发布包含两套证书的新名称，滚动重建控制进程并验证新 Job。现有进程可能缓存 TLS 上下文，
不要仅替换原文件。待使用旧配置的 Job 全部回收后再移除旧 ConfigMap。

```bash
python -m local_platform.app.orchestrator
```

schema 10 为编排器提供数据库时钟驱动的租约。同库可启动多个独立编排器，主实例按
`SIM_PLATFORM_CONTROLLER_LEASE_SECONDS` 续租（默认 15 秒），备实例等待上一任租期结束。
换主后先对账已有的创建、停止、清理和发布意图，再领取新任务。数据库对旧 epoch 的写入返回
`P0410`，失去租约的进程退出，由 Deployment 重启。worker 仍使用原 attempt、fence 和 Pod UID 续租。
设置 `SIM_PLATFORM_ORCHESTRATOR_PROBE_PORT` 后可读取编排器的 `/livez` 与 `/readyz`。
使用 PostgreSQL 业务库时，每个编排器在选主前取得共享文件锁，校验数据库状态及文件根的
来源、快照与实例绑定。主实例恢复在途任务并完成第一次常规对账后才就绪。队列维护、
到期处理或领取失败时暂停报告就绪，单个任务重试不会阻止其他任务接单。健康的备实例
可在等待租约时就绪。检查发布效果还需确认有一个就绪的主实例，并提交独立的 CPU 探针任务。

原生资产检查把写者所有权登记在 PostgreSQL。副本更替后，编排器确认原写者退出、
关联的远端任务终止且 attempt 已回收，才把遗留报告标为中断并释放版本引用。
`staging_cleanup.status=detached` 表示原暂存卷的处置尚未核实。若该卷再次上线，
持有原目录标识的副本可核对文件清单并清理。早期报告缺少数据库写者标识时沿用原目录所有权核验。
每个资源版本保留最近十份完整检查及仍受保护的报告。较早的异步检查仍可按请求编号或原幂等键
读回原结果摘要和几何摘要，`archived=true` 表示工作台已收回该次几何预览。

主备均报告角色与 epoch，主实例另外报告 Job、Pod 的重列、断流及当前观察数。watch 从分页
list 的 resourceVersion 开始，过期、断线和事件缓冲溢出会重新对账。传输和限流重试保留原意图。

将 `callback_url` 配为 API Service 的 HTTPS 地址并以 `/internal/v1` 结尾。私有签发机构可通过 `callback_ca_config_map` 指定含 `ca.crt` 的 ConfigMap。外部入口仅转发公开的 `/api` 路径。worker 在 `/internal/v1/attempts/{attempt_id}/grant` 提交启动证据，获得授权后才执行冻结的调用；心跳和候选结果分别提交给同一前缀的 `/heartbeat`、`/complete`。API 只有在编排器登记了通过所有权、Pod 规格、资源和 profile 检查的有效观察后才发放执行租约。等待首次观察时返回 HTTP 425 和 `POD_NOT_VERIFIED`。

## 资源与隔离

CPU、memory、ephemeral-storage 的 requests 与 limits 相等。CPU/RAM 在 worker 启动前
重新测量实际 cgroup 边界。临时 `emptyDir` 设置 sizeLimit；PVC 输出仍受该存储系统自身配额
及任务文件预算约束，不能把 PVC 空闲字节检查称为容器临时存储隔离。

使用 S3 固定版本输入时，管理员可在集群配置的 `input_storage_classes` 中为指定 profile
选择输入卷存储类。执行器为每个 Pod 申请独立的临时 PVC，容量采用任务的临时存储预算。
初始化容器写入并校验输入，业务容器只读挂载。未指定存储类的 profile 继续使用 `emptyDir`。
若输入对象与控制面共享磁盘，可在 `input_staging_mib_per_second` 中按 profile 设置正整数
MiB/s。此限速作用于初始化容器下载对象，卷回收取决于所用存储的回收策略。

新提交的 Job 使用 `sim-platform-portable-payload.v2`。控制面将输入放在同一批次目录的 `files/`，
将逐文件清单写入 `input-manifest.json`。Job 信封携带清单的大小和 SHA-256。清单上限为
128 MiB，最多 100,000 个文件。worker 校验清单及输入内容后才调用业务入口。部署时应先准备
支持 v2 的 worker 镜像并更新 profile。新版 worker 也能读回已提交的 v1 内联清单。

worker 只挂载输入清单指定的子目录。输出 PVC 由固定初始化容器创建 `attempts/<attempt_id>`，
业务 worker 只获得该目录的可写挂载。初始化容器与 worker 使用相同镜像身份和 CPU/RAM/
临时空间预算，初始化不申请 GPU。基础镜像的用户身份必须对输出卷有创建权限，初始化和
worker 使用相同身份；目录权限为 `0700`。实际产物继续位于该目录下的
`<scope>/<run_id>/<attempt_id>/<pod_uid>`，重复 Pod 不共享结果文件。
若 `output_root` 是 PVC mount_path 的子目录，该子目录仍计入 PVC subPath；业务容器只在
`output_root` 挂载自己的 attempt 目录。`controller_output_root` 必须指向同一逻辑数据根。
通过 profile 的 `run_as_user`、`run_as_group`、`fs_group` 明确配置卷所属身份；这些字段作用于
整个 Pod，初始化与业务容器继承相同设置。不能用 `0777` 代替正确的存储权限。

独占池内每个使用 GPU 的容器申请一份 `nvidia.com/gpu`。整卡配置示例如下。

```json
{
  "name": "qualified-a100-40gb",
  "product": "NVIDIA-A100-SXM4-40GB",
  "memory_mib": 40536,
  "sharing": "exclusive",
  "homogeneous": true,
  "node_selector": {
    "nvidia.com/gpu.product": "NVIDIA-A100-SXM4-40GB",
    "execution.sim-platform.io/gpu-sharing": "exclusive"
  }
}
```

示例型号和容量须替换为实际节点信息。独占池只接收同型号、同容量的整卡。
控制面核对 GFD 的 `gpu.count`、`gpu.memory`、产品、副本、MIG、共享策略和整卡数量。
该池拒绝分时、MPS、MIG 及容量不匹配的节点。每个 GPU 容器仅接受完整物理 UUID，CUDA 可见设备须与它一致。
实际总显存须达到冻结类别下限，空闲量须覆盖任务预算且不得超过总量。
若同一 Pod 需要两张整卡，两个容器须看到不同的物理 UUID。增加型号时新增经验证的配置，避免写死卡号。

控制面在首次授权事务中按完整 GPU UUID 核对主容器和同伴容器的占用，十六进制位忽略大小写。
旧任务仍占用设备且编号不完整时，保留原记录，暂停该账本的新 GPU 授权，直到旧任务回收。
PostgreSQL 采用 READ COMMITTED 和按固定顺序取得的事务锁，SQLite 复用写事务。
同一账本中的其他任务即使已取消、超时或提交候选结果，仍须等到 Pod 退出并完成回收才会释放显卡。
双容器成功候选还要核对获准执行的 Pod UID、成功终态及两侧零退出码。控制器在移除 Pod 终结器前
写入失败结论，保留原始候选摘要。重启时仍按该 UID 的记录判定，其他 Pod 的异常退出不能否决正常候选，
但同一任务的所有 Pod 都须回收。单有 Job 终态、候选回执或部分退出记录都不能发布。
若启动后附加了临时调试容器，控制器按同一 UID 的 Pod 声明逐名核对退出状态。缺失、重复、仍在运行或终态未知时继续等待。
该判断依赖 API 返回完整的临时容器声明。PostgreSQL 的退出证据另记其名称、退出码和原因，不复制调试消息。
同一 Pod 的相同授权可幂等重试，GPU 结果必须带回相同的启动证据。独立账本及平台外任务
仍须由集群设备分配策略隔离。更换控制面版本前，先排空未执行该检查的旧写入端。

### 同一任务的两个容器共用一张 GPU

默认使用独占池。只有 v2 的主容器和同伴都申请 GPU 时，才可单独配置 `paired-time-slicing`。
在[专用单卡节点上验收](../design/local-workstation-k3s.md#单卡双容器分时预检)后，为目标组合建立新配置。
下例仅展示 `gpu_class`，用 20,480 MiB 作为配置预算，给站点留 4,096 MiB，两侧合计最多 16,384 MiB。
型号、预算与余量须用本站观测确定。

```json
{
  "name": "paired-workstation",
  "product": "NVIDIA-GeForce-RTX-4090",
  "memory_mib": 20480,
  "sharing": "paired-time-slicing",
  "resource_name": "nvidia.com/gpu.shared",
  "reserve_mib": 4096
}
```

- `resources.gpu_memory_mib` 已含同伴预算。两侧分别请求和限制一份 `nvidia.com/gpu.shared`，初始化容器不领设备。
  设备插件总量和可分配量都要达到两份。主容器与同伴共占一个物理卡名额，执行期间禁止其他任务使用这张卡。
- 解析配置时补齐型号、专用池、物理卡数 1、副本数 2 和 `time-slicing` 策略选择器。
  删除旧配置的独占选择器，保留必要的站点约束。分配后再查实际 Node、Pod 和两侧启动证据。
  两侧必须各看到一张卡，完整物理 UUID 相同，报告的总显存一致且达到类别预算。
  取两次空闲显存的较小值，须覆盖合计预算和一次站点预留。余量不足时阻止启动。
- 修改模式、资源名或预留量会改变配置摘要。先重算池，核对模型登记和发布选择，按新身份完成资格和预检。
  单侧用 GPU 的组合仍走独占池。分时模式不强制隔离显存。宿主用户、其他命名空间及独立账本的互斥须在站点另验。
- 控制面按 Pod 中冻结的身份检查实际容器。允许重复相同的用户和组，拒绝覆盖指定身份、共享进程命名空间、
  特权容器、额外能力和块设备挂载。该核验发生在工作进程请求执行权时，站点仍须控制谁可以创建或改动 Pod。

### 发布数据合成配方和固定输入

在项目的 S3 执行配置中，用 `generation_publication` 指定专用 PVC 和要发布的配方版本。
下例发布一项 ManiSkill 专家配方。其 `generation.<provider>` 路由须指向同一个支持
`generation.freeze` 和 `cli.generation` 的固定镜像与 profile。

```json
{
  "generation_publication": {
    "claim": "generation-inputs",
    "recipes": {"maniskill.PickCube-v1.script.v1": "r1"}
  }
}
```

对于共用 provider 但需要不同来源的配方，在 `generation_publication.routes` 中按配方 ID 指定已存在的执行路由。
例如把这两段映射并入同一份 S3 配置，两个 profile 可使用同一镜像，各自登记对应的固定 `source_artifact`。

```json
{
  "routes": {
    "generation.stove": "replay-stove",
    "generation.drawer": "replay-drawer"
  },
  "generation_publication": {
    "claim": "generation-inputs",
    "recipes": {
      "libero.libero_goal.turn_on_the_stove.source_replay.v1": "r1",
      "libero.libero_90.KITCHEN_SCENE5_close_the_top_drawer_of_the_cabinet.source_replay.v1": "r1"
    },
    "routes": {
      "libero.libero_goal.turn_on_the_stove.source_replay.v1": "generation.stove",
      "libero.libero_90.KITCHEN_SCENE5_close_the_top_drawer_of_the_cabinet.source_replay.v1": "generation.drawer"
    }
  }
}
```

上述示例的布局分别是 `libero-suite/libero-suite-goal-stove` 和 `libero-suite/libero-suite-90-close-top-drawer`。
发布前核对 LIBERO 的 provider、基准、任务和登记来源。已显式指定的路由缺失或来源不符时停止，
没有单独指定的配方仍使用 `generation.<provider>`。修改或撤下映射后重新核对发布目标，旧目标不能授权新路由。
若仅路由名改变，固定输入与配置不变，已封存的输入可以复用。缓存回收按同一规则检查每份现行发布及在途任务。

自定义数据或权重先发布到本项目的对象库，再把带修订号的引用和清单摘要登记到 profile 的
`source_artifact` 或 `model_artifact`。源包须符合所选原生配方的布局与内容合同。发布新配置后，
编排器在后台用作业镜像下载、逐文件校验、解包并检查原生依赖。目录显示准备状态和失败原因。
网页选中就绪配方时携带发布目标摘要，生成计划和执行均核对当前目标。发布身份包含配方声明、
版本、输入、镜像、执行资源和挂载配置。数据集用途还要求该版本的原生轨迹与官方导出验收。数据集清单与验收记录持续校对，
已验收导出包按登记的 SHA-256、data2 原对象版本和大小确认。各发布版本使用各自的验收回执，
切回已验版本时可从该版本的已完成作业和原导出恢复资格。

发布失败、被取消或租约过期后，编排器从账本终态续建下一次准备任务。同一回执再次读取可以查到终态和错误原因。
发布器写入者和消费者须使用相同 UID 或共享 PVC 的 fsGroup；新版本目录和封存元数据允许该组读取。
修复时按冻结对象版本重建和核对逻辑封存，再更新本机目录的物理校验值。

PVC 由部署方配置。单机可用 data3 上的本地卷，业务对象与产物仍写 data2。API 和编排器只读挂载
该卷。控制服务与作业位于不同命名空间时，Helm 的 `generationPublicationReadClaim` 应指向
同一底层目录的只读声明。固定输入在专用卷暂存，完成后原子改名。同时准备同一输入的发布器共用
文件锁。运行容器只读挂载已验版本，以独立目录保存自己的计划和输出。每次执行检查封存摘要、
目录与文件元数据。原生任务继续检查自己的参数、动作、成功条件与结果。发布回执及运行的
`localization.json` 分别记录固定输入和作业小文件的实际下载量。

准入发现目录内容损坏后，其他 API 副本的目录也会显示失败。恢复原封存目录后再完整核对元数据。
缓存遗失或损坏时，从相同的 data2 固定引用重新准备。使用相同缓存键的现行配方仍可核对逻辑封存。历史 v1 封存可读时，修复还保留其摘要供已有计划核对。配方本身换版本后，应为新版本重新创建计划。下线一个版本后，
可在具有专用卷写权限的维护容器内运行以下命令，使用当前项目的执行配置与账本。
工具检查现行发布和未结束的作业，再尝试独占目录锁。持有共享锁的原生作业会阻止回收。

```sh
python -m local_platform.migration.artifacts --credential-file "$SIM_PLATFORM_DATABASE_CREDENTIAL_FILE" \
  retire-generation-input "$RETIRED_INPUT_KEY"
```

### 评测输入与暂存

按 profile 在 `input_staging_images` 登记有摘要的暂存镜像，镜像的 PATH 须提供带对象存储驱动的
`python`。`model_input_claims` 将已封存的固定模型对象绑定到只读 PVC；卷名 `published-model`
由执行器使用。`evaluation_input_replicas` 将 profile 对应的 source/model 封存值和源 PVC 绑定到初始化及执行容器。
在可写挂载的发布环境按实际引用的每个区域运行下面的命令，登记输出的 seal。跨盘恢复后从固定对象重做核验。

```sh
python -m local_platform.migration.evaluation_inputs \
  --config "$CLUSTER_CONFIG" --credential-file "$SIM_PLATFORM_DATABASE_CREDENTIAL_FILE" \
  --profile "$PROFILE" --area model --claim-root "$MODEL_PVC"
```

源输入使用 `--area source` 并指向源 PVC。首次发布预留源 ZIP 与展开目录同时存在的空间。
模型副本从私有临时目录原子发布，发布者和运行者宜使用同一 UID。切成只读挂载后，
用实际运行身份执行同一命令并追加 `--verify-only`。该模式要求已登记 seal，
根据固定对象版本、运行根和卷上文件内容完整重算，既不取回对象载荷，也不签发或覆盖 seal。
核对 `verified_existing=true`。缺件、错版或读不到目录时，先检查绑定和挂载，保留原副本。
此检查适合发布、恢复和变更后复核，不能当作列表查询，也不能替代任务入口的验证。

已登记只读副本时，临时存储预算覆盖作业小文件及输出。
上传时只有经过账本校验的冻结 Job 同时证明任务、请求和固定卷匹配，才从临时盘计量中扣除已挂载的固定输入。
这适用于完整的评测副本和独立的生成缓存。仅声明权重 PVC、旧 Job 无卷标记或副本不完整时仍按全量计费。

**RoboDojo 的外置 Kit 扩展和相机材料。** 给 `pi05-robodojo` 登记完整的场景和模型副本，以及对应的
`model_input_claims`。在源 PVC 的根下单独准备 `robodojo-kit/<lock_sha256>/3`，
与场景对象目录平级。`lock_sha256` 取自[构件库读回回执](release-images.md#离线还原评测源码)中的
[扩展锁](../../config/runtime-specs/robodojo/image-inputs/kit-extensions.lock.json)原文摘要。
先确认有复制权，用 `scripts.dev.robodojo_kit_store --output` 还原到全新目录并以
`--verify` 复核。确保仿真进程的运行 UID 能逐级访问，保留清单内原有权限。无需按任务、
种子或镜像版本另存一份。更新锁时保留旧目录，直到所有引用和回退点解除。

同一源 PVC 还要提供 `robodojo-kit/<camera_sha256>/camera`，摘要单独取自
[相机材料锁](../../config/runtime-specs/robodojo/image-inputs/camera-materials.lock.json)原文。
使用同一工具的 `--camera-materials` 模式还原并核对九个原件，包括三份材质和六份纹理。
目录与扩展目录分开，不能共用锁摘要。具备复制权时可按以下方式核对两个目录。

```sh
python -B -m scripts.dev.robodojo_kit_store --store "$MATERIALS" \
  --verify "$SOURCE_PVC/robodojo-kit/$KIT_LOCK_SHA256/3"
python -B -m scripts.dev.robodojo_kit_store --store "$MATERIALS" --camera-materials \
  --verify "$SOURCE_PVC/robodojo-kit/$CAMERA_LOCK_SHA256/camera"
```

有完整副本时，编排器只在仿真容器挂载这两个只读目录。初始化容器和策略容器都不挂载这两组材料。
其他布局须在各自的运行位置提供相同的只读内容。
[相机检查](../../local_platform/robodojo/camera_materials.py)会核对材料锁、相机目录的只读状态和每个文件的大小及摘要。
[运行时检查](../../local_platform/robodojo/kit.py)在模型检查前核对两组扩展的实际文件、模式和摘要，
在新 Pod 执行前再核一次，防止换卷或扩展发生变化。它不在列表查询时读盘，也不需要解压原包。
通过只读检查后仍需单独核对许可证、原生启动和三个检查点的实际表现。

控制器和导出 worker 的执行摘要有联动，切换前排空旧任务并配套验证，不能追改旧 Job 的计量依据。
使用 `input_storage_classes` 时选择回收策略为 `Delete` 的存储类。执行器为暂存卷预留文件系统空间，
等 Pod、PVC 及关联 PV 回收后才释放该尝试的容量。采用外部 `clusterConfigMap` 时先安装包含
`cluster.json` 的配置，并把共享发布 PVC 的本命名空间名称填入 `generationPublicationReadClaim`。

RoboCasa 评测包可用标准库生成。输出目录须已创建，目标文件须不存在。

```bash
python3 -m local_platform.generation.robocasa_source_package \
  --runtime-root "$RUNTIME" --layout robocasa-native/pretrain-v4 --output "$OUT/runtime-data.zip"
```

异根重装时可追加 `--assets-manifest "$REGISTERED_MANIFEST"`，指定已登记的原始清单。
打包器核对固定 SHA-256，只读当前根内的 RoboCasa 和 robosuite 两棵资产树，逐件比对大小和摘要。
保留原清单中的登记路径，不按它们访问原机器，也不修改当前清单。清单及含清单的归档应留在受控存储。
此选项仅适用于评测。
MimicGen 生成任务继续按已登记的任务名使用 `--task`。控制器和打包器核对同一份任务及来源登记。
PickPlace 保留来源目录本身或已登记的子目录。四项柜门和冰箱门任务分别核对开启与关闭的四个阶段。
水槽保留 bootstrap-v2 示范，两个抽屉分别绑定原登记。两者共用提供程序，一条固定来源路由一次只对应一个抽屉任务。
可选公开源池使用独立配方与执行身份，不能继承十条固定示范的验收。

### RoboTwin 独立镜像的场景包

新站点从已核验的官方安装根制作场景包。Easy 使用 `robotwin-native/serial-easy-v4-bundle`，
包含 Hard 的任务使用 `robotwin-native/serial-easy-hard-v4-bundle`。两者都执行原来的
`robotwin-serial-native.v4` 协议。准备阶段核对安装回执和版本标记，再按固定清单读取资产。
Easy 原样保留安装回执和机器人、物体两份标记，即使来源已装背景也不打包背景。
完整包另含背景和对应标记。只打包登记的子树，不复制官方 ZIP、本机缓存、下载脚本或模型。

```bash
python3 -m scripts.dev.prepare_robotwin_source \
  --runtime-root "$SIM_RUNTIME_ROOT" --layout robotwin-native/serial-easy-v4-bundle \
  --output "$SIM_SOURCE_PACKAGE_DIR/runtime-data.zip"
```

输出目录须已存在且位于安装根外，已有文件不覆盖。保存输出摘要、`layout`、`file_count`
与 `expanded_bytes`。通过站点的对象发布与读回后，把新对象版本、摘要及展开预算登记到
`source_artifact`。仿真容器将 `source/assets` 整体只读挂到
`.runtimes/sources/robotwin-source/assets`，策略容器不挂场景。
解包时用目标运行根生成两侧 cuRobo 路径。可用
[场景核对脚本](../../scripts/validation/verify_evaluation_scene_coverage.py)
核对展开目录，异地验证时传 `--runtime-root` 指定解包使用的运行根。
它只复核清单、长度、场景依赖和两组配置，不重复读取全部网格。
正式验收还需目标镜像探针、真实前向与回合。

原有 `serial-easy-v4` 与 `serial-easy-hard-v4` 仍按原目录解包，依赖原站点单独提供的
安装回执与标记。保留旧对象和旧 profile 的绑定。切换使用新版本，失败时按整组引用回退。

## 目标镜像的模型资格

VLA、RoboTwin、RoboCasa 的注册和完整资格流水线在同一 Pod 中执行；包括安装身份检查、
原生输入捕获、真实 checkpoint forward、结束身份复核和子进程回收。原资格代码使用 Pod
内存中的模型仓储，不打开控制面 SQLite。控制面只保存经过封存读回的新证明。

在 RoboTwin 的独立策略镜像中，用[安装入口](../../scripts/setup/setup_robotwin_pi05_binding.py)
准备绑定。模型、源码和分词器只读挂到运行时使用的位置。输出路径须为输入目录外的新文件。
先从已安装的官方检查点核实资产 ID，不能根据目录顺序推断。

```bash
python -B /app/scripts/setup/setup_robotwin_pi05_binding.py --policy-only \
  --model-root "$MODEL_ROOT" --source-root "$OPENPI_SOURCE" --model-python "$MODEL_PYTHON" \
  --tokenizer-path "$TOKENIZER" --asset-id "$ASSET_ID" --binding-path "$NEW_BINDING"
```

核对 `status=binding_prepared` 和实际输出文件，再按模型布局封存。仅导入
`local_platform.robotwin_execution.installation` 不会执行入口。生成绑定不授予模型资格。

双容器 RoboTwin 的 `topology.transport_sha256` 同时绑定控制通道脚本和预热脚本。
在本次控制器源码目录执行以下命令，将输出值登记到新 profile，再验证所选模型。
已有任务从不可变 ConfigMap 按其冻结摘要恢复。

```bash
.venv/bin/python -c 'from local_platform.cluster_execution.paired_peer_source import transport_sha256; print(transport_sha256())'
```

下面给出双容器 `pi05-robotwin` 的 `qualification` 片段，profile 同时声明 `service.model_qualification`。

```json
{
  "qualification": {
    "robotwin": {
      "binding_path": "$model/binding.json",
      "model_python": ".runtimes/envs/policy-pi05/bin/python",
      "native_python": ".runtimes/envs/robotwin/bin/python",
      "native_source": ".runtimes/sources/robotwin-source",
      "validation_timeout": 1800
    }
  }
}
```

模型包根目录内放 `binding.json`，检查点和 tokenizer 各在自己的路径下。
绑定中的解释器和官方源码相对镜像根解析，模型文件位于冻结的只读模型挂载内。
RoboCasa 使用独立的 `robocasa` 设置和专用解释器。VLA 在另一个 profile 配置
`{"vla":{"algorithms":["pi05-libero"]}}`。客户端不能覆盖这些设置。
用于资格、preflight 和执行的 profile/image 必须一致；资源预算也包含同时存在的模拟器与
策略。新证明采用 `cluster-model-qualification.v1`，绑定 image/profile、输入内容摘要及完整
真实前向结果。inode/stat 只在资格 Pod 内检测读取竞争，不作为其他节点的资格身份。
控制面将成功且已回收的资格 attempt 登记为唯一证明；原生 worker 使用前向控制面核验登记
并重新核对输入字节，客户端自造 `real_model_forward: true` 不会获得资格。

同 Pod 托管的外部模型使用 profile 的 `external_host` 指定 image 内固定配置和可选 Python
路径，例如 `{"config_path":"config/deployment/model-host.json","python":".runtimes/envs/policy/bin/python"}`。
外部模型任务仍须为 host、策略子进程和消费者合计声明资源。客户端不能提供任意启动命令，
外部模型托管配置也不能替代观测/动作协议检查与原生评测资格。
外部模型重新验证明确失败后撤销既有云端执行证明；旧 projection 即使仍在磁盘上也不能
再次获得 worker 授权。取消验证保留已有证明，新的成功验证重新登记。

## 所有权、故障和可观察状态

`GET /api/cluster-execution` 提供 profile、节点容量/可分配上限、attempt 状态及 Pending 原因。
这些节点容量不是实时空闲量，实际调度与资源竞争由 Kubernetes scheduler 处理。

确定性 Job 名与持久 UID 绑定处理重复提交；worker 在导入原生库前以 Secret 中的随机 token、
fencing token 和 Pod UID 领取执行权。即使 Job 控制器创建重复/替代 Pod，也只有一个 Pod 可
执行该 attempt。Secret 不进入公开 attempt 响应，worker 不挂载 Kubernetes ServiceAccount token。

控制器先检查放置条件，冻结清单，然后准备同一 attempt 的 Secret 和 ConfigMap。
[业务迁移 035](../../local_platform/persistence/migrations/035_input_writes.sql)为输入写入增加一个可空标记。
每次创建输入之前先持久化其种类，返回后核对归属、内容与不可变性。已确认拒绝或连接未建立时可以重试。
创建结果未知时保留标记，不能凭一次或多次 404 清账或重复发送。恢复后如果对象出现，
正常任务核对后继续，已取消任务按原始归属和观测到的 UID 清理。迟到的同名异主对象会阻止清账。
一直没有决定性证据时，`pending_reason` 保留待核的输入种类。管理员可[核对站点审计并核销写入](#核销已回收-attempt-的未决输入写入)。
升级前应排空旧控制器并备份账本，旧版本没有该标记，不能据此追认历史上的输入写入。

两个输入都确认后才记录 Job 提交授权。PostgreSQL 在授权事务中复查任务归属、取消状态与启动期限，
不同控制器按 attempt 互斥处理输入，不在等待 Kubernetes 回复期间保持数据库事务。
若仍可证明 Job 从未发出，取消或超时可以释放并发名额，输入回收独立重试。
若 Job 创建结果未知，名额仍保留，缺失 Job 不能证明从未执行。未经授权的同名 Job 不能获得首次绑定。

GPU 首次授权前，核对实际 Job 的并行度、完成数、重试次数和截止时间。挂起、收尾或执行策略变化
均阻止首次授权。按同一 attempt 的 Pod UID 汇总当前清单与账本，存在多个尚未证明退出的 Pod 时，
暂停授权并撤销可用于首次授权的旧观察。即使其中一个从列表消失，也继续等待它的退出证据。
控制面仍处理取消和回收。该检查覆盖同一 Job 的重复 Pod。其他任务是否占用显卡须结合物理卡登记和站点隔离另行核验。
参见 [Kubernetes 对替代 Pod 的说明](https://kubernetes.io/docs/concepts/workloads/controllers/job/#delayed-creation-of-replacement-pods)。

结果只在当前 attempt 下发布一次。取消先禁止发布，再请求删除；自定义 Pod finalizer 保留
终止证据，观察到容器真实退出后才确认回收。Job/Pod 消失、心跳超时、节点失联和 DELETE 成功
均不单独证明进程已退出；不确定状态保留为未回收，阻止自动重试和迟到结果发布。
双容器任务按提交时的 Job 和实际 Pod 核对容器名称。每侧都需要唯一、明确的退出状态。
按 Pod UID 独立记录是否必须取得退出证据。领取过执行权、曾运行或出现业务容器启动迹象的 Pod，
即使后来只报告初始化失败或准入拒绝，也必须等待退出。未领取执行权的重复 Pod 同样受保护。
重复观察和控制器重启不清除该要求。

升级前先排空旧任务并备份账本。PostgreSQL 业务迁移 029 增加退出证据字段，单机 SQLite
账本在打开时升级。旧账本中仍未回收的 Pod 缺少完整历史，升级后须补齐实际退出证据。
回退到要求旧数据库版本的控制面时，配套恢复同一停写点的数据库和文件根。
不要手工移除 finalizer 或强制删 Pod 来伪造回收完成。节点丢失时先完成基础设施隔离和
真实进程停止处置，再恢复控制面可核验的证据。

控制面退出保留远程 attempt；重新启动继续 reconcile。worker 丢失控制面心跳时回收自身
子进程。默认不重放仿真，不自动重试采集 step，不把已发布结果当作远程资源已释放。

### 核销已回收 attempt 的未决输入写入

先取消未结束的任务或等待其到期，确认 attempt 已回收。使用原集群配置，维护身份需要读取原 Namespace
及指定 Secret 或 ConfigMap。SQLite 须停止占用账本的控制器。PostgreSQL 须先按正常升级流程应用
[业务迁移 039](../../local_platform/persistence/migrations/039_input_write_audit.sql)，使用业务库的维护连接文件。
先读取待审对象。下面的 Bash 示例适用于 SQLite，PostgreSQL 将第一行改为
`ledger=(--credential-file "$DB_CREDENTIAL")`。

```bash
ledger=(--sqlite-root "$DATA_ROOT")
check=(.venv/bin/python -m local_platform.migration reconcile-input-write
       "${ledger[@]}" --cluster-config "$CLUSTER_CONFIG" --attempt-id "$ATTEMPT_ID" --kind "$KIND")
"${check[@]}"
```

`KIND` 取 `Secret` 或 `ConfigMap`。输出的 `target` 含命名空间 UID、对象名、请求摘要、fencing token
及 attempt 创建和回收时间。站点管理员须先从原请求记录确认集群及当时的命名空间 UID 与 `target` 一致，
再核对该时段全部创建与转发，确认每项均已结束、没有延迟写入，且对象确实不存在。保留能支持结论的脱敏记录。
可按 API 审计的请求 ID 追踪到最终结果；请求未到
API 时，须有入口侧已终止且未转发的证据。单次 5xx、反复 404、日志无匹配或早先一次拒绝均不足以核销。
审计配置和可用记录由站点管理。[Kubernetes 审计事件](https://kubernetes.io/docs/reference/config-api/apiserver-audit.v1/#audit-k8s-io-v1-Event)

将复核结果保存为 JSON（最长 16 KiB），由站点独立留存其文件字节的 SHA-256。字段如下。

| 字段 | 内容 |
| --- | --- |
| `schema`、`decision` | 分别为 `sim-platform-input-write-audit.v1`、`all-creates-settled-and-object-absent` |
| `target` | 上述完整对象，经复核人与原站点的证据逐项核对 |
| `reviewer`、`reviewed_at` | 复核人和带时区的 ISO 8601 复核时间，须覆盖到已确认回收之后 |
| `evidence_refs`、`evidence_sha256` | 脱敏证据中可追溯的记录编号列表、该证据文件的 SHA-256；保留原始机密审计材料于站点 |

```bash
"${check[@]}" --apply-audit "$REVIEW_JSON" "$APPROVED_SHA256" "$REDACTED_EVIDENCE"
```

命令验证两份文件的摘要，在 attempt 输入锁内重新读取现场，并在同一账本事务中记录 `input_audit_sha256`、
核销这一种输入的未决写入。站点复核人负责审计结论和记录完整性。发现同名对象时交由控制器按归属和
UID 清理。恢复控制器后，再查询该 attempt 的 `objects_cleaned`（PostgreSQL 同时核对 `GC_OBJECTS`
已完成），然后执行正常冻结。相同回执可以重读；原任务结果、资源回收和反向迁移的历史可表达性仍由各自流程核验。

## 验证边界

软件回归覆盖真实 HTTP 客户端、UID/权限 fencing、重复 Pod、取消、对象丢失、资源篡改和
显存不足；真实 Kubernetes 验证另记录实际 Pod、节点、cgroup、取消及重启恢复证据。
CPU 容器闭环不授予 GPU、模型、生成或导出资格。路径、镜像、协议或 runtime 身份改变后，
原本机资格保持历史记录，必须在目标镜像重新资格验证并创建新计划。

[2026-11-16 真实 kind 验收](../validation/validation-cluster-resource-pool-20261116.json)
覆盖三节点中的双 worker 调度、CPU 饱和排队、运行前后取消、真实控制面进程重启及节点暂停。
节点失联时未提前回收，恢复后才确认回收；重启后相同 attempt 和 Pod 成功完成。kind 节点
共用一台物理主机，该证据不覆盖物理多机故障、生产共享存储或目标 GPU/runtime 镜像资格。

2026-11-23 在单物理机 kind 上实测了编排器换主、双命名空间部署、滚动回退及 PostgreSQL
与版本化 S3 的联合恢复。同日的 GPU 验证在工作站容器中运行。各环境的命令、计数与尚需在
目标部署验证的条件见 [E08 主备记录](../validation/validation-kubernetes-e08-20261123.json)
和 [E10 验证记录](../validation/validation-kubernetes-e10-20261123.json)。

Kubernetes 允许 Job 程序重复启动，且 GPU requests/limits 有独立约束；设计依据见
[Job 文档](https://kubernetes.io/docs/concepts/workloads/controllers/job/) 和
[GPU 调度文档](https://kubernetes.io/docs/tasks/manage-gpus/scheduling-gpus/)。

## 固定能力镜像与 profile v2

角色名、构建标签、逐角色 Dockerfile、工作站现役清单和唯一回退版本统一见[镜像发布与退役](release-images.md)。

从已提交源码构建镜像。构建器从指定 Git 提交提取源码、配置和依赖锁，写出包含源提交、基础镜像及 OCI manifest digest 的本地回执。Web 使用锁定的 npm 依赖。控制面和 CPU 任务使用 Python 3.10，仅 `cpu-export` 另装 Python 3.11 与官方 LeRobot 0.4.4 导出环境。以下命令需要将环境变量设为部署方实际读回的固定镜像引用。

```bash
python3 scripts/dev/build_capability_image.py control --commit HEAD \
  --python-image "$SIM_PYTHON_BASE" --receipt /tmp/control-image-receipt.json
python3 scripts/dev/build_capability_image.py cpu-resource --commit HEAD \
  --python-image "$SIM_PYTHON_BASE" --receipt /tmp/resource-image-receipt.json
python3 scripts/dev/build_capability_image.py cpu-data --commit HEAD \
  --python-image "$SIM_PYTHON_BASE" --receipt /tmp/data-image-receipt.json
python3 scripts/dev/build_capability_image.py cpu-export --commit HEAD \
  --python-image "$SIM_PYTHON_BASE" --export-python-image "$SIM_EXPORT_BASE" --receipt /tmp/export-image-receipt.json
python3 scripts/dev/build_capability_image.py web --commit HEAD \
  --node-image "$SIM_NODE_BASE" --web-image "$SIM_NGINX_BASE" --receipt /tmp/web-image-receipt.json
```

标准角色 `control`、`cpu-resource`、`cpu-data` 和 `cpu-export` 可传 `--wheelhouse "$SIM_WHEEL_DIR"`。
升级已有集群时先准备两个独立摘要，按示例为导出分配独立 profile，再一起切换三个 handler 和 `dataset_export` 路由。
普通数据镜像验收导入、预览、传输和发布。导出镜像验收能力探针、HDF5 读回及官方 LeRobot 全帧读回。回退时同时恢复原路由与原镜像。
[分组清单](../../config/requirements/platform-roles.json)将 `local.lock.txt` 中每个规范包名分到一组。
控制面和这三个 CPU 角色共享公共组。只有资源检查追加仿真依赖，开发工具留在本地。
控制面追加 PostgreSQL 和对象存储依赖，共用包必须与公共组的版本、散列一致。
导出读取器使用独立解释器和锁。原生镜像与资源检查共享相同的 CPython 3.10 公共锁和仿真锁，开发工具不进入这两组。
构建先按依赖清单安装独立环境，再复制完整清单和稀疏源码。只变更上游提交时仍校验源码和发布回执，依赖未变即可复用安装层。
变更本地锁时同步调整分组。构建前会拒绝遗漏、重复或冲突，回执的 `platform_lock_sha256` 记录各安装组的实际锁摘要。
构建器按源提交中的锁文件筛选宿主 wheel，在回执的 `local_wheels` 中记录文件名和 SHA-256。
镜像里的目标 Python 从只读材料和 BuildKit 缓存选取兼容发行包，缺项依次查询清华 PyPI 镜像和 PyPI。
LeRobot 导出解释器按 CPython 3.11 和官方 CPU PyTorch 渠道选择 wheel。安装只读取已核对散列的本地包。
Web 构建可传 `--npm-cache "$SIM_NPM_CACHE"`。构建器只带入与该提交的 package-lock SHA-512 相符的 tarball。
`npm ci` 优先使用这些字节和 BuildKit npm 缓存。缺包时使用 `--npm-mirror` 指定的 HTTPS 源，
该源不可达时再查 npm 官方源，完整性错误会终止构建。整个过程使用原提交的 package-lock。
原生 Worker 和 CPU 资源 Worker 的图形库可传 `--deb-cache "$SIM_DEB_ARCHIVES"`。构建按登记的大小和 SHA-256 核对每个 Debian 包，
依次使用宿主归档、BuildKit 缓存、`--debian-mirror` 指定的镜像和锁中的 Debian 官方 URL。
原生 Worker 的平台 Python 环境和各个能力环境分别按目标解释器选择固定 wheel。
传入的归档可同时包含平台依赖和这些能力的依赖。选择过程沿用标准角色的缓存和来源顺序，
登记的 PyTorch 变体使用其专用渠道。安装阶段只从通过校验的 wheel 目录读取。
回执的 `local_releases` 列出实际带入的摘要，`build_mirrors` 记录构建使用的源。

### 从已封存的构件离线构建

构建机可用 `--material-catalog` 选择不可变批次，并用 `--catalog-sha256` 传入
独立验收回执中的摘要。目录为 `manifests/<批次>/catalog.json`，格式是
`sim-local.materials-catalog.v1`。对应的对象位于同一库的 `blobs/sha256/<前两位>/<摘要>`。
只选 `cached` 状态。项目的依赖锁、Git 提交和配方仍以本次 `--commit` 为准。

若已取得一批经确认的原件，用独立的扁平目录暂放本次要补的文件。选择对应角色，以同一提交的依赖锁和已有构件目录核对，再将原件追加到同一构件库。该步骤无需 Docker、安装器或网络。示例只处理首批三个角色。

```bash
python3 scripts/dev/ingest_image_materials.py --commit "$COMMIT" \
  --role web --role control --role worker-data \
  --material-catalog "$SIM_MATERIAL_CATALOG" --catalog-sha256 "$SIM_CATALOG_SHA256" \
  --incoming "$BATCH_DIR" --min-free-bytes "$RESERVED_BYTES"
```

- 仅接受锁中允许的 Linux amd64 wheel、已登记的构建后端 wheel、源码 `.tar.gz`、npm `.tgz` 和 Debian `.deb`。保留原 wheel 和 Python 源包文件名，按实际文件名保留 `+` 等字符。npm 使用锁中的 SHA-512，建议以其 128 个十六进制字符加 `.tgz` 命名，避免不同包共用同一文件名。Debian 同时核对长度。基础镜像和 uv 等工具另行准备。Git 源码按下节单独入库。禁止用软件安装目录代替归档。
- 允许分批补齐，不接收子目录、软链接、无关文件和同批重复内容。先在构件库盘预留整批暂存空间及现场要求的剩余字节数，使用支持同卷硬链接的私有目录。空间检查无法阻止其他写入者并发消耗空间。
- 保存命令输出的批次和摘要。新目录 `manifests/<批次>/catalog.json` 只继承可用于构建的登记项，保留父目录摘要。完整材料清单、缺件估算及其 SQLite 索引仍归原批次，不随入库更新。只有核对整批后才发布新目录，底层已存在的对象须按内容复用，失败可能留下未被引用的对象。
- 同名 wheel 或源码包变更摘要时默认停止。确认新提交允许新原件，并复核其他角色仍需的版本后，按需追加 `--supersede-sha256 旧原件的64位摘要`。新目录只改变该文件名的引用，旧批次和原件仍可用。传入未发生对应变更的旧摘要会停止。
- 后续显式选择新目录和独立保存的 SHA-256 重算缺件，仍按下面的方法完成构建前检查。退回原目录只需选回原路径及摘要。入库不启动构建、授予使用资格或变更已部署版本。

若原始 wheel 已存在同一库的历史批次中，且只缺可信锁，先核对两个批次各自的独立摘要。以下预览要求历史记录为 `candidate`，按提交中的包名、版本、摘要和目标 Linux amd64 ABI 筛选，再核对原件及包内标签。锁用于确认具体归档，不继承该锁原来所属的运行环境。

```bash
python3 scripts/dev/recover_catalog_wheels.py --commit "$COMMIT" \
  --material-catalog "$SIM_MATERIAL_CATALOG" --catalog-sha256 "$SIM_CATALOG_SHA256" \
  --historical-catalog "$OLDER_CATALOG" --historical-sha256 "$OLDER_CATALOG_SHA256" \
  --lock "$PINNED_LOCK" --python 3.10 --wheel-sha256 "$WHEEL_SHA256" --min-free-bytes "$RESERVED_BYTES"
```

`PINNED_LOCK` 使用仓库内以 `.lock.txt` 结尾的哈希锁相对路径。复核后追加 `--record`，只新增索引，沿用原对象并保留父索引全部条目。该索引不绑定镜像角色。构建仍须有目标自己的材料清单和完整环境锁。

本地已有上游 Git 仓库时，另用 `--source-directory` 指向它们的父目录。以下示例同时选取共享 ManiSkill 源码的两个角色。只需要准备原始提交和选中的代码对象，不能用解压出的三个文件替代提交。

```bash
python3 scripts/dev/ingest_image_materials.py --commit "$COMMIT" \
  --role bench-maniskill --role policy-maniskill-torch \
  --material-catalog "$SIM_MATERIAL_CATALOG" --catalog-sha256 "$SIM_CATALOG_SHA256" \
  --source-directory "$SIM_NATIVE_SOURCE_DIR" --min-free-bytes "$RESERVED_BYTES"
```

- 只选有 Git 来源的独立原生配方，目录名与配方中的 `checkout` 一致。已有的固定提交从父索引读回，缺少的才从指定目录取。Git 入库不能同时接收归档或替换归档摘要。
- 使用构建器的同一套提交、子模块和文件选择校验。保留提交、目录树和选中内容，不带历史提交、工作区改动或未选中的数据。不会执行下载、LFS 补件或依赖安装。缺提交、源码对象、错误的子模块绑定和未解析的 LFS 指针都阻止发布。
- 在构件库盘预留临时 Git 仓库、索引和工作树容量。完成后按回执选回目录，指向空的上游父目录重做源码检查可验证离线读回。已有索引与配方所需路径冲突时停止，保留父索引，从包含完整材料的批次重新核对。

归档或源码补齐后，仍需按实际角色执行构建前检查。下面以数据处理为例。

```bash
python3 scripts/dev/build_capability_image.py cpu-data --commit HEAD \
  --material-catalog "$SIM_MATERIAL_CATALOG" --catalog-sha256 "$SIM_CATALOG_SHA256" \
  --python-image "$SIM_PYTHON_IMAGE" --check-materials --receipt "$SIM_NEW_RECEIPT"
```

临时空间紧张时可追加 `--scratch-directory`，指向已做容量预留的绝对目录，路径不能含符号链接。
构建端在该目录创建私有子目录并在完成后清除。Docker 的镜像及层缓存需要单独预算。
提供构件库时自动启用离线模式。先按锁定位库内包，缺件可由显式指定的包目录补充。
被选中的库内对象损坏时直接停止。暂存 wheel 或系统包时同步核对 SHA-256，npm 还核对
package-lock 中的 SHA-512。只向镜像构建目录写入所需的文件，不复制整库。
离线 Python 构建在目标解释器内直接核对并读取只读挂载的 wheel，pip 仍按完整哈希锁安装。
不再把这些包另存一份到每组 BuildKit 缓存挂载。Docker 的构建上下文、镜像层和解包开销仍需计入预算。
原生配方默认使用该批次的稀疏 Git 包，在私有临时目录中核对包、提交和根树，
再仅展开配方选择的源码。只有目录未收录的提交才从显式指定的 `--source-directory` 补充。
回执的 `material_catalog` 记录索引、实际使用的对象摘要及源码取得方式，不含宿主路径。

**从材料批次核对基础镜像。** 有站点 `manifests/<批次>/inputs.json` 时，先从独立回执取得该文件的 SHA-256。
该文件的 `platform` 为 `linux/amd64`，`material_catalog` 与 `catalog_sha256` 指向同一构件库内的包索引。
`known_bases` 按上游完整 `仓库@sha256:摘要` 登记归档批次 `batch`、该批次内的 OCI 目录 `location` 和平台摘要 `manifest`。
原始索引或单平台清单存于构件库的内容地址。标准目标显式提供基础镜像，原生目标直接读取所选提交中的约束。

```bash
python3 scripts/dev/check_offline_build.py --commit HEAD \
  --inputs "$SIM_MATERIAL_INPUTS" --inputs-sha256 "$SIM_INPUTS_SHA256" \
  --role control --role web --role worker-data \
  --python-image "$SIM_PYTHON_IMAGE" --node-image "$SIM_NODE_IMAGE" --web-image "$SIM_WEB_IMAGE" \
  --verify-layers
```

若只追加包和源码，保留原来的 `inputs.json` 与基础镜像记录。对每个后续批次按入库顺序追加
`--extend-catalog "$NEXT_CATALOG" "$NEXT_CATALOG_SHA256"`，两项分别是同一构件库内的 `catalog.json` 和从独立回执取得的 SHA-256。
每次检查直接上级摘要、既有条目和对象记录。替换、删除、跨库或跳过批次都要重新核对输入基线，不能按追加处理。
未传参数时只用原目录。报告的 `catalog_chain` 按顺序列出原目录至最终目录的摘要，暂存回执只绑定最终目录和实际选中的对象。
追加候选原件不会改变源码锁，也不会放行尚无独立配方的角色。

多次使用同一批次序列时，可先用[目录链工具](../../scripts/dev/catalog_chain.py)核对并保存。以下示例追加两代，
输出选在 `manifests/` 和 `blobs/` 之外的新文件，另行保存命令打印的 `sha256`。

```bash
python3 -B -m scripts.dev.catalog_chain --inputs "$SIM_MATERIAL_INPUTS" "$SIM_INPUTS_SHA256" \
  --extend-catalog "$FIRST_CATALOG" "$FIRST_SHA256" \
  --extend-catalog "$SECOND_CATALOG" "$SECOND_SHA256" --output "$CATALOG_CHAIN"
```

预检时保留原 `--inputs` 和摘要，把全部追加参数换成一次 `--catalog-chain "$CATALOG_CHAIN" "$CHAIN_SHA256"`。
清单只记录输入摘要和按顺序排列的批次名、目录摘要。迁移构件库后，工具从新 `inputs.json` 所在库查找这些批次，
按原规则逐代复核，不扫描其他批次。生成清单不读取包和镜像载荷，暂存时仍须核对选中对象。

**在空盘复原所选角色的构建材料。** [构件转存工具](../../scripts/dev/transfer_build_inputs.py)按指定提交的锁选择构件和基础镜像。
首次只读索引、OCI 元数据和文件大小。以下 Bash 示例只选数据角色。没有追加批次时去掉 `--catalog-chain`。
全量转存省略 `--role`，补上 `--node-image`、`--web-image` 和 `--export-python-image` 的固定引用。

```bash
transfer=(python3 -B -m scripts.dev.transfer_build_inputs --commit "$COMMIT"
  --inputs "$SIM_MATERIAL_INPUTS" "$SIM_INPUTS_SHA256" --role worker-data
  --catalog-chain "$CATALOG_CHAIN" "$CHAIN_SHA256" --python-image "$SIM_PYTHON_IMAGE")
"${transfer[@]}"
# 核对范围和空间，把预览的 selection_sha256 单独记作 SELECTION_SHA256。
"${transfer[@]}" --selection-sha256 "$SELECTION_SHA256" --destination "$NEW_DIR" --min-free-bytes "$RESERVED_BYTES"
```

- 使用仓库和原库外的新绝对目录，文件系统须支持硬链接。`unique_bytes` 为去重后的文件字节数，
  另留清单、目录、文件系统和后续暂存余量。逐文件核对长度和摘要，重复内容仅在新库内硬链接。
  全部通过才生成 `$NEW_DIR/materials/`。失败时保留原库，另选新目录重试。
- 核对新库 `transfer.json` 的 SHA-256 和单独保存的选取摘要。按其中的 `inputs` 相对路径、原输入摘要、
  原提交和基础镜像重新运行 `check_offline_build.py`。有追加批次时使用新库的 `catalog-chain.json` 和
  `chain_file_sha256`。加入下文的逐层验证和暂存选项，比较每个角色的回执。
- 新库保留选定索引的原字节。索引里的其他对象可能未复制，不能用来做全库恢复或删除依据。
  Git 仓库、构建器、模型、资产、运行结果及站点凭据须另行准备。清单和索引留在私有存储。

需要在新构建机执行[断网回归](release-images.md#生成本地软件回归回执)时，在预览前把测试材料也加入同一次转存。
业务与测试共用一份原始 `inputs`，允许各自追加不同批次。以下命令沿用上面的 Bash 数组，预览后按新摘要执行复制。

```bash
transfer+=(--include-regression --test-catalog-chain "$TEST_CHAIN" "$TEST_CHAIN_SHA256"
  --include-tools --include-services all)
"${transfer[@]}"
```

- 测试与业务批次完全相同时可省略 `--test-catalog-chain`。只测软件可省略服务材料，
  只补测数据库和版本桶用 `--include-services persistence`，只补测临时镜像仓库用 `--include-services registry`。
  `--include-tools` 带入离线 Helm、Node 与 Nginx 测试材料。转存不启动程序或服务。
- 在新库读取 `transfer.json` 的 `regression` 部分。测试链有追加批次时，从新库取
  `test-catalog-chain.json`，使用 `regression.chain_file_sha256` 校验。将新库下的
  `regression.maniskill_wheel` 相对路径拼为绝对路径。业务构建仍用原业务链。
- 已[归档 Panda 测试子树](release-images.md#生成本地软件回归回执)时，给转存和回归命令都加 `--panda-from-catalog`。
  以 `regression.panda_materials` 的提交、根树及包摘要核对副本。此时不需要独立的 Menagerie Git 库。
- 按 `regression.required_git` 核对平台提交和未封入测试链的 Panda 固定子树。
  镜像仓库补测还要核对 `regression.archive_recipe` 的提交、路径、摘要和随包文件。
  不带该文件的旧批次仍需提供对应 Git 对象。离线时不能依赖缺件自动抓取。用新路径重新执行构件检查和回归。

不指定基线时按首次检查处理。省略角色则取工作站登记的现役自研角色。含导出时另传 `--export-python-image`。
初次引导本站时显式选择已具备配方的角色。日常检查在上述命令中按需选择一个基线。

- `--base <本地提交>` 预览两个提交之间受影响的角色和部署路径。纯文档变更可能没有任何构建目标。
- `--state "$ACCEPTED_RELEASES"` 读取已验的本站发布账本，按每个角色的来源提交计算。缺失、未知或非祖先来源、
  多份现役摘要以及待替换角色仍有变体时暂停相应角色。旧站 `r45` 没有本站可用的来源记录。
  需要首次完整构建时另选角色、不传基线，保留原账本。只读预检不会选用待发布的 `pending.json`。

报告中的 `action`、`reason`、`paths` 和 `base` 对应[变更分析](release-images.md)。
只对 `build` 角色核对材料。配置路径单列，不能证明集群绑定正确。
外部基础镜像和构建参数改变时也要显式首次检查。若所有角色都未变或暂缓，不探测 Docker。

默认只核对归档元数据、各层大小和包索引覆盖率。`--verify-layers` 复核压缩层摘要。
首次导入前及归档变动后，建议改用 `--verify-diff-ids 1073741824`。一次读取同时核对压缩摘要与配置中按顺序登记的解压层摘要，
不向磁盘展开文件。参数是**每个基础镜像**全部 tar 流的字节上限，示例为 1 GiB，应按实际镜像调整。
超过预算、压缩流损坏或任一摘要不符会阻断相应角色的预检。`uncompressed_layer_bytes` 是逐层 tar 流合计，
不能代替磁盘峰值、应用层、快照开销或实际解释器测试。
需核对当前 Docker 构建器时显式追加 `--check-docker`，只读查询运行中的 Docker 驱动和相同引用的架构、配置摘要。
退出码 0 表示所选检查通过，1 表示存在被阻塞角色，2 表示输入或命令错误。输出分列材料来源提交和目标提交。
已索引的包仍需暂存校验。未查的构建器、实际构建、节点拉取与运行资格均不能据此判定通过。

**按批暂存。** 在同一个检查命令中加 `--stage-directory "$NEW_RECEIPTS" --min-free-bytes "$RESERVE_BYTES"`。
指定父目录已存在的全新绝对路径，避开符号链接、构件库的封存目录及正式数据根。
每次只展开一个角色，在临时子目录内调用当前构建器的 `--check-materials`。
构建器及目录读取代码必须与所选提交相符。每项开始前检查剩余字节至少能覆盖该角色去重对象大小和站点余量。
该值只是下限，额外预留源码展开、重复包、工作树及文件系统开销。构建层和镜像在此之外另计。

包和源码均通过、回执与所选提交、配方、锁及构件身份一致后才留下 `<角色>.json`，可用于后续配对。
缺归档、未绑定或缺索引的角色先停。单项校验失败不妨碍其他独立角色。
可见性检查发现 Docker 缺镜像时仍会暂存包，`blocked` 和退出码仍反映构建阻塞。
核对逐项 `staging`、`staging_error` 及 `blockers`。`package_payloads_checked` 为真表示至少暂存了一项，
且所有需处理的角色均已通过包检查。没有变更时不创建目录。重新运行使用新目录，保留先前证据。

**经典 Docker 存储的本地导入。** 当构建驱动无法直接使用 OCI 目录、原始摘要引用在镜像库中也不可见时，
可逐个导入已封存的基础镜像。先确认本地 Unix 套接字和 Docker 数据盘余量，串行操作，避免其他进程同时改写标签。
以下命令仅在缺少镜像时加载本地标签，写新回执，不启动容器。示例的 1 GiB 是单镜像全部解压层上限。
暂存盘为归档和最大单层临时文件预留两倍上限加封装开销。Docker 数据盘为接收与解包另留相同预算。
若两者同盘，单层临时文件和引擎解包分阶段占用，按三倍上限和两份封装开销计。
`--min-free-bytes` 每盘另留一次。加载前按实际展开字节重查磁盘和可用空间。
这些估算针对本地经典 Docker 存储，不保证其他进程、文件系统元数据或独立快照盘的开销。

```bash
python3 scripts/dev/offline_docker.py --inputs "$SIM_MATERIAL_INPUTS" --inputs-sha256 "$SIM_INPUTS_SHA256" \
  --image "$SIM_PYTHON_IMAGE" --scratch-directory "$SCRATCH" --min-free-bytes "$RESERVE_BYTES" \
  --max-tar-bytes 1073741824 --receipt "$NEW_BASE_RECEIPT"
```

工具从原始摘要核对平台清单、配置及有序层。首次导入时逐层核对压缩和解压内容，不在宿主目录展开镜像内文件。
标签为 `127.0.0.1:0/sim-platform-base:<平台清单摘要十六进制>`，仅用于本地构建。同名异物阻断。
复用时核对 Docker 中的架构、配置及完整层序列，`archive_checked=false` 表示此次没有重读归档层。
按上游原名的可见性、节点拉取和发布资格仍须分别判断。
Linux 上的基础镜像导入、直接构建和批量构建共用同一网络命名空间中的互斥锁。
锁由构建子进程继承，重复执行时先判定标签是否可复用。其他 Docker 客户端仍可改变存储和标签。

使用该模式时，在 `check_offline_build.py` 命令中加 `--local-bases`，需要检测本地镜像时同时加
`--check-docker`。暂存和实际构建必须选取相同批次。在 `build_capability_image.py` 的构件库参数后追加
`--local-bases "$SIM_MATERIAL_INPUTS" "$SIM_INPUTS_SHA256"`。上游引用仍按原值传入。暂存和构建回执的
`base_images` 保留上游摘要，`local_bases` 另记输入清单摘要和各平台镜像的身份。
构建器通过 [BuildKit 命名上下文](https://docs.docker.com/reference/cli/docker/buildx/build/#build-context)
将每个 FROM 映射到本地别名，预期映射缺失时只指向本机回环端口 0。
构建前后均核对基础镜像，并检查结果的初始层与最终阶段的基础镜像一致。
此模式使用当前本地 Docker 上下文自带的构建器，拒绝已有结果标签。冷热验证共用缓存命名空间，
分别以 `-cold` 和 `-warm` 区分标签。重复实验另选未用名称。

检查材料时，在构建命令中追加 `--check-materials` 并选择全新的 `--receipt` 路径。该命令仅暂存并核对 linux/amd64 目标需要的本地包和源码，不调用 Docker。不用构件库时，Python 角色需提供 `--wheelhouse`，Web 需提供 `--npm-cache`，有系统包锁时需提供 `--deb-cache`。按解释器和平台标签初筛 wheel，同一个哈希集合中的 CPython 3.10 专用包不能满足 3.11。原生锁的暂存包单列在每个运行时的 `staged_wheels`。检查清单不授予发布资格，不能证明基础镜像已经导入或 wheel 与镜像内的 Python ABI 兼容。

正式离线构建时将该选项换成 `--offline`，另存构建回执。先将按摘要固定的基础镜像导入隔离的 Docker 主机，选用共享本地镜像库的 [Docker 驱动](https://docs.docker.com/build/builders/drivers/docker/)。构建器检查本地基础镜像、禁用 RUN 网络与包管理器的下载回退，并在目标解释器中复查 wheel 兼容性。Web 使用 [npm 离线模式](https://docs.npmjs.com/cli/v11/using-npm/config#offline)。[构建的网络参数](https://docs.docker.com/reference/cli/docker/buildx/build/#network)只限制 RUN 指令。验证完全断网时还需在宿主或网络层隔离构建器，防止解析 FROM 时访问上游。

冷热构建使用同一个提交和基础镜像。第一次选择未使用的 `--cache-check <名称> --cold`，第二次保留同名 `--cache-check`，两个 `--receipt` 分别指向新文件。构建器为此组创建独立本地镜像标签和缓存挂载命名空间。回执给出构建时间和产物摘要，BuildKit 的 plain 输出给出命中的层。节点首次按摘要拉取另行计时。[Dockerfile 构建参数](https://docs.docker.com/reference/dockerfile/#buildkit-built-in-build-args)

### 原生镜像构建

单人工作站的 22 个在用角色均有[登记配方](../../config/kubernetes/images/catalog.json)，用[普通批次](release-images.md#先核对整批构建)核对材料、构建及复用。
历史提交中缺独立配方的角色可用[原生候选流程](release-images.md#从构件库批量复建原生候选)复核。只写缓存的结果不签发镜像或站点资格。

原生镜像使用 `native --native-build <材料清单> --receipt <新文件>`。从仓库根目录给出
`config/runtime-specs/<系列>/<文件>.json`。构建器从 `--commit` 提取角色目录、Dockerfile、
材料清单和平台锁，系统包及运行时锁也须在该提交的 `config/runtime-specs/` 内。
可以引用相邻系列的锁。外部源码由构件库或 `--source-directory` 提供。构建回执记录原生清单的
路径和摘要，候选登记按同一源码提交复核角色、目标、基础镜像和锁。

清单的 `schema` 为
`sim-platform-runtime-build.v1`，`base_image` 固定系统图形库、CUDA 和各所需解释器。
`runtimes` 为每个模拟器或策略指定 `name`、镜像内的 `python`、主次版本 `version`、
相对于清单的依赖锁 `lock`、`lock_sha256` 和需实际导入的 `imports`。构建器在镜像内创建独立环境，
安装带 SHA-256 的固定 wheel，检查依赖和导入。`sources` 中的每项列出 `family`、
官方源的本地 Git `checkout`、安装目录 `name` 和固定提交内需归档的 `paths`。
来源提交取自仓库 `config/runtime-specs/<family>/source.json`；权重及完整数据版本由已封存的对象引用提供。

`component` 可选用注册的子模块或策略版本，`destination` 可指定父仓库内的
gitlink 路径。构建使用本地 Git 提交、目录树和选定源码的文件对象，保留完整路径索引。
未选中的资产只保留索引条目。缺少所选对象时构建失败，禁用 Git 的自动补取和 LFS 下载。
请将 HDF5 等数据文件单独入库。若源码路径含未解析的 LFS 指针，先核对来源和材料清单。

同一仓库的多个 Python 项目按 `editable_sources` 顺序登记。`directory` 始终是相对
`/app/.runtimes/sources` 的安装目录。仅在安装同一源码树内的子项目时，另给
`checkout`，值为已选仓库的 `destination`。例如客户端使用
`directory=openpi-source/packages/openpi-client` 和 `checkout=openpi-source`。
成员须来自该提交，默认选入其 `pyproject.toml` 及 `src/<包名>/__init__.py`。
采用平铺布局并含 setup 脚本的成员显式指定 `layout=flat`，同时选入 `pyproject.toml`、
`setup.py` 和 `<包名>/__init__.py`。核对实际文件与选定提交的对象一致，不能自动切换布局。
所属仓库本身是子模块时，按最近的已登记父仓库检查完整相对路径。例如 `third_party/IsaacLab`
是父仓库中的一个 gitlink。另核对父提交、已提交的 `.gitmodules` 和登记来源，禁止跨越另一个 checkout。
安装记录须指向成员实际目录。项目选择只影响源码层，已有 wheel 依赖层继续共用。

设置 `catalog_id` 后，worker 的配方查询和冻结会使用该镜像解释器。
手动 MuJoCo 采集镜像的输入已经固定。可执行以下命令产生本地 OCI 回执。

```bash
python3 scripts/dev/build_capability_image.py native --commit HEAD \
  --native-build config/runtime-specs/capture-mujoco/image-build.json \
  --receipt /tmp/capture-image-receipt.json
```

LIBERO 官方示范回放镜像使用 `config/runtime-specs/libero/generation-image-build.json`。
准备登记的四个源码 wheel 时给 `scripts/dev/prepare_mimicgen_sdists.py` 传 `--recipe libero-replay`，
再用 `scripts/dev/prepare_worker_wheels.py`、该配方的 CPython 3.10 锁和 `--pytorch-channel cpu` 补齐离线材料。
构建时将登记 Git checkout 的父目录作为 `--source-directory`，上游目录名为 `libero-source`。
`python -m local_platform.generation.libero_source_package --runtime-root "$SIM_RUNTIME_ROOT" --source-id "$SIM_LIBERO_SOURCE_ID" --output "$SIM_PACKAGE_DIR/runtime-data.zip"`
校验官方 HDF5 与回合索引、完整网格、BDDL 和初态树。将这个数据包登记成版本化对象后，按返回的
文件数和展开大小配置 profile 的 `source_artifact`，布局选 `libero-suite/<登记来源 ID>`。
Worker 读回固定版本并在私有输入卷校验各树摘要。原生回放使用来源动作及复位条件，软件渲染器须通过 llvmpipe 身份核验。

ManiSkill 公开回放的 `gen-maniskill` 镜像固定了 [PhysX 库](release-images.md#maniskill-仿真镜像的-physx-库)。
从 `config/generation/maniskill-public-replays.json` 选择来源 ID，在安装根外的空目录打包。

```bash
python -m local_platform.generation.maniskill_source_package \
  --runtime-root "$SIM_RUNTIME_ROOT" --source-id "$SIM_MANISKILL_SOURCE_ID" \
  --output "$SIM_PACKAGE_DIR/runtime-data.zip"
```

包内仅有 `demonstrations/trajectory.h5` 和 `demonstrations/trajectory.json`。
按命令返回的 `maniskill-public/<登记来源 ID>`、文件数和展开字节数，以及已入库对象的版本引用
和清单摘要配置 `source_artifact`。对象清单摘要与 ZIP 文件摘要用途不同。
同源的原始回放与模仿学习转换可共用同一个包和准备缓存，分别发布预设。
通过 `generation_publication.routes` 指定每个配方的执行路由，同一任务不同来源不能互换。
即使物理后端用 CPU，也需申请 GPU。按实测设置显存和临时存储，冻结时由提供方复核
控制器与回合。打包或准备成功不授予原生验收资格。

LIBERO 策略评测用 `python -m local_platform.libero_execution.source_package --runtime-root <已登记安装根> --output <新文件>`
生成 `libero-native/libero-vla-default.v1` 的数据包。它核对上游提交、协议源文件及任务定义，归档
模拟器资产、BDDL 和初态三棵树。将该包的固定版本、清单 SHA-256、成员数和展开字节数写入能力
`source_artifact`。同一 profile 的 `model_artifact` 使用原项目的已登记模型版本，按新镜像摘要重新验证模型资格。
工作台的单任务小样仍按所选协议的初态顺序、预热、seed 和时域运行，子集结果单列。

GR00T N1.7 使用 [policy-groot 配方](../../config/runtime-specs/policy-groot17/image-build.json)
和 `groot-policy` 目标。构建时指定 `native --native-build config/runtime-specs/policy-groot17/image-build.json`。
`--source-directory` 下提供已登记提交的 `groot17-source`，`--wheelhouse` 提供
[厂商原包](../../config/runtime-specs/policy-groot17/pinned-wheels.json)及其余锁定 wheel。
构建器在复制时检查厂商原件的长度与摘要，再比对包内分发名、版本和 ABI。
发布前按构建提交核对源码清单。镜像内还会对照官方源码的 `uv.lock` 检查三份厂商锁。
FlashAttention 发布文件名带 CUDA 和 Torch 变体，包内版本为 `2.8.3`。暂存时按内部版本
命名同一份字节，回执保留两个名字和原摘要。选用 [PyPI 的 filelock 4.2.4 原件](https://pypi.org/project/filelock/4.2.4/)。
旧环境中其他来源的同名文件不参与复用。镜像仅做离线导入和 CUDA 构建版本检查。
GR00T 权重与单独授权的 Cosmos 输入按版本挂载，须另验 BF16 前向、双容器通信和完整评测。

Simpler 仿真容器使用 [bench-simpler 配方](../../config/runtime-specs/simpler/image-build.json)和
`simpler-bench` 目标。保留独立的 Octo 策略容器。传入
`native --native-build config/runtime-specs/simpler/image-build.json`，构件库或
`--source-directory` 中须有 `simpler-source` 与 `simpler-source/ManiSkill2_real2sim`
的登记提交。父仓中的子模块引用须匹配。构建器只取选定源码与打包文件，场景数据与机器人
描述按作业挂载。系统包与 ManiSkill 共用一份锁。平台与仿真各自安装 Python 依赖。
仿真解释器取自固定的 Python 3.10.12 镜像，构建阶段离线安装两份可编辑源码并初始化本环境的
FFmpeg。镜像内检查实际补丁版本、可编辑导入路径、工具摘要与协议源码。新建镜像仍须在隔离
集群验证图形驱动、SAPIEN、双容器通信和原生回放，不能沿用已有工作台的执行资格。

ManiSkill 评测的仿真与策略容器共享锁定依赖层，分别构建 `maniskill-bench` 和
`maniskill-policy`。前者使用集群任务入口，后者使用双容器策略入口。PPO 和 RGB SAC
的策略容器使用 CPU，保留已锁定的 PyTorch 发行包身份。两个角色需要各自的镜像摘要和
验收记录。驱动与 Vulkan ICD 由运行节点提供，PhysX 库、检查点和场景资产按锁单独挂载。
首次启用前在目标节点验证设备注入、渲染、推理和容器间通信。

评测配方另含独立 CPython、CUDA PyTorch wheels、SAPIEN 图形库和视频编码器。
将已核对的官方 ManiSkill Git checkout 放在材料目录的 `ManiSkill/` 下。构建时从
`maniskill-ppo-readme-example.v1` 读取上游提交和三个 PPO 源文件的摘要。可用
`--wheelhouse` 指定完整的本地安装材料，每个 wheel 都需匹配锁定的 SHA-256。
准备材料时使用与目标镜像相同 Python 版本和平台的解释器。可多次指定
`--cache`，每个目录只需提供部分原始 wheel。缺项依次从国内 PyPI 镜像和
PyPI 获取。清单登记专用 PyTorch 渠道时传入相同的 `--pytorch-channel`。
每次执行都核对现有文件的摘要，输出逐包来源、大小和 SHA-256。

```bash
"$SIM_TARGET_PYTHON" scripts/dev/prepare_worker_wheels.py \
  --lock "$SIM_NATIVE_LOCK" --cache "$SIM_PACKAGE_CACHE" \
  --output "$SIM_NATIVE_WHEEL_DIR"
```

```bash
python3 scripts/dev/build_capability_image.py native --commit HEAD --role bench-maniskill \
  --native-build config/runtime-specs/maniskill/image-build.json \
  --source-directory "$SIM_NATIVE_SOURCE_DIR" \
  --wheelhouse "$SIM_NATIVE_WHEEL_DIR" --receipt /tmp/maniskill-bench-receipt.json
python3 scripts/dev/build_capability_image.py native --commit HEAD --role policy-maniskill-torch \
  --native-build config/runtime-specs/maniskill/image-build.json \
  --source-directory "$SIM_NATIVE_SOURCE_DIR" \
  --wheelhouse "$SIM_NATIVE_WHEEL_DIR" --receipt /tmp/maniskill-policy-receipt.json
```

专家合成与交互采集使用独立的 `generation-maniskill` 镜像。它保留登记的
PyTorch CUDA 构建，并按合成环境的锁安装 NumPy 1.26.4、SciPy 1.15.3 和
mplib 0.1.1。构建结束时以工作进程身份使用原版 Panda URDF 和 SRDF 构造
七关节规划器。将生成镜像的清单摘要填入合成与采集 profile。

```bash
python3 scripts/dev/build_capability_image.py native --commit HEAD \
  --native-build config/runtime-specs/maniskill/generation-image-build.json \
  --wheelhouse "$SIM_PLANNER_WHEEL_DIR" --receipt /tmp/maniskill-planner-receipt.json
```

LIBERO 回放和 RoboCasa 示范扩增都有从源码制备 wheel 的独立步骤。准备时在对应代码版本中执行。
可以先只读检查原件，无需启动 uv、目标解释器或构建后端。下例另可选用 `--recipe libero-replay`。

```bash
python3 scripts/dev/prepare_mimicgen_sdists.py --recipe robocasa-mimicgen --check-materials \
  --material-catalog "$SIM_MATERIAL_CATALOG" --catalog-sha256 "$SIM_CATALOG_SHA256"
```

若用普通目录，可传 `--cache` 指定源包目录，`--output` 指定已有 wheel 目录。
检查模式逐项列出已校验的 wheel、已校验的源包和缺失项。缺件返回 2。
只有源包时仍需准备指定 Python、编译器和构建依赖。产物须命中对应角色的 wheel 锁。
构件库模式从[共用构建锁](../../config/requirements/native-builder.lock.txt)选择
[packaging](https://pypi.org/project/packaging/26.3/)、[setuptools](https://pypi.org/project/setuptools/80.9.0/)
和 [wheel](https://pypi.org/project/wheel/0.45.1/)。也可用 `--build-wheelhouse` 提供对应的原包目录。
这两种路径都只向隔离构建提供已核实的三份文件，不使用共享 uv 缓存或在线索引。
`missing_build_wheels` 单列缺失的构建依赖。直接命中全部输出时无需这些依赖。
`builder_checked: false` 表示尚未执行解释器、编译器和构建后端。
构建时使用 `--offline`、`SIM_BUILD_OFFLINE=1` 或上述构件库时，缺件会中止，uv 不切换在线索引。
源码构建后端可以执行第三方代码，实际构建需在禁止出网的隔离环境运行。
普通目录模式未选离线时会尝试下载缺件，应先核对所需来源和流量。

RoboCasa 的 `OpenFridgeDrawer` 示范扩增使用独立 CPython 3.11.16 环境。先在
Linux amd64 用固定构建依赖编译 `gym` 和 `evdev`，再补齐登记的 157 个 wheel。
两个步骤都会核对 wheel 摘要。源码目录沿用任务清单中的四个 Git checkout。
该配方锁定 PyAV 18.1.1。重编 `evdev` 2.0.0 时，按[源码构建清单](../../config/runtime-specs/robocasa/mimicgen-build-sdists.json)
核对 GCC 11.4.0、汇编器、链接器、Linux 输入头文件、CPython 及其头文件和 uv 的摘要。
构建使用固定时间戳、`002` 权限掩码和编译路径映射，避免解释器安装位置改变产物。
工具链不匹配时停止编译。已有匹配的 wheel 时可直接离线复用，消费节点无需配备编译器。

```bash
python3 scripts/dev/prepare_mimicgen_sdists.py --offline \
  --uv "$SIM_UV" --python "$SIM_TARGET_PYTHON" --cache "$SIM_SDIST_CACHE" \
  --build-wheelhouse "$SIM_BUILD_WHEELS" --output "$SIM_MIMICGEN_WHEEL_DIR"
"$SIM_TARGET_PYTHON" scripts/dev/prepare_worker_wheels.py \
  --lock config/runtime-specs/robocasa/mimicgen-linux-amd64-cp311-cu126.lock.txt \
  --cache "$SIM_PACKAGE_CACHE" --output "$SIM_MIMICGEN_WHEEL_DIR"
python3 scripts/dev/build_capability_image.py native --commit HEAD \
  --native-build config/runtime-specs/robocasa/mimicgen-image-build.json \
  --source-directory "$SIM_NATIVE_SOURCE_DIR" --wheelhouse "$SIM_MIMICGEN_WHEEL_DIR" \
  --receipt /tmp/robocasa-mimicgen-image-receipt.json
```

构建记录保留 `pip check` 对 robomimic 0.3.0 的四项差异，涉及 diffusers、NumPy、
Torch 和 torchvision。构建器逐项比对登记版本、四个上游提交和实际导入位置。
诊断增加、减少或变更均会中止构建。该兼容记录仅用于这条固定配方，部署时仍须在
实际镜像上完成输入身份核对、原生资格和工作台运行验收。

在版本化 S3 部署中，RoboCasa 示范扩增的原始示范、已准备的 HDF5 和场景资产由管理员
按任务清单制作。以下命令要求输出目录已存在，输出文件名为 `runtime-data.zip`，每个
文件都通过登记的 SHA-256 校验。制作命令同时输出布局、文件数和解压后的总字节数。

```bash
python3 -m local_platform.generation.robocasa_source_package \
  --runtime-root "$SIM_REGISTERED_ROBOCASA_ROOT" --task OpenFridgeDrawer \
  --output "$SIM_SOURCE_PACKAGE_DIR/runtime-data.zip"
```

通过所属项目的正式导入入口封存该文件，将 revision 的 `ref`、清单 `sha256` 以及制作
结果的 `layout`、`file_count`、`expanded_bytes` 写入对应 profile 的 `source_artifact`。
在 Pod 临时盘直接准备时，预算须同时容纳压缩包、展开后的输入、其他冻结输入及候选产物。
使用完整的评测副本或固定生成卷时，另算卷容量。现有 profile 校验仍要求源包展开量小于临时盘声明值。
初始化容器通过当前 attempt 的授权下载并逐文件验散列。业务容器从只读子目录读取
这些数据，按登记的任务、示范索引、原始软件版本和场景依赖重新核对执行资格。

集群示例中，LIBERO 和 RoboCasa 的原始示范回放、RoboCasa MimicGen 生成均按登记的
`cpu_shared` 模式申请 8 核 CPU、32 GiB 内存和 32 GiB 临时空间，不预留 GPU。
ManiSkill、RoboTwin 的 GPU 生成和采集配置保持独立。评测与模型推理按各自的设备要求调度。
站点启用前须在目标镜像中验证无 GPU 的离屏渲染和轨迹读回。本机发布清单仍未启用
`replay-robocasa`，不能用 MimicGen 的验证替代原始示范回放。两条原始示范回放入口
通过[回放上下文](../../local_platform/generation/robocasa_shared/replay.py)将上游生成的临时 XML
写进各自任务的可写临时目录。原始对象目录继续只读，网格与纹理解析仍以原始 XML 为基准。
复验时分别用 `validate_robocasa_source_replay.py` 和 `validate_robocasa_registry_replay.py`
核对输出与原始命令、初始状态和本次运行的原生判定。

60 个固定示范扩增配方共用[对象临时目录](../../local_platform/generation/robocasa_shared/object_scratch.py)。
工作进程核对五个来源目录与运行路径指向相同的只读挂载后，才把任务布局传给原生子进程。
RoboCasa 构造对象时在任务临时空间生成 XML，网格和纹理仍从登记目录解析。
不要给资产卷加写权限，也不要单独设置布局变量代替挂载检查。验收须检查每个候选的
`reason`、步数、是否完整和原生成功判定。进程正常退出时仍可能出现 `native_execution_error`。

在对象模式中，将 profile 的 `model_artifact` 固定为包含 `checkpoints/maniskill-ppo/`
和 `assets/maniskill/` 的只读 revision。两个目录保留上游文件布局和摘要。视觉策略
使用同一 revision 的 `checkpoints/maniskill-visual.json`，注册的权重路径相对于
`checkpoints/`。预检、执行和停止后的证据读回仍按各自协议的粒度进行。部署侧须单独
完成该镜像、模型版本和 GPU 资源类的资格验证。

ManiSkill 双容器可同时声明 `maniskill_native.rgb-sac` 和
`maniskill_native.<完整 PPO checkpoint_id>`，无需指定单一默认执行角色。
使用 `native_catalog.maniskill_native` 指向同一仿真镜像的 CPU 目录。
视觉登记来自挂载的模型，目录须与 RGB 执行及默认单 worker 使用相同的 `model_artifact` 引用及摘要。
PPO 目录来自镜像里的登记表，可独立绑定模型版本。页面只列出已配置的配对模型，
清单缓存命中时也会按当前路由重新筛选。目录返回不授予模型执行资格。

配对角色同时授权预检和执行。选择时按冻结的协议核对适配器和检查点，
包括只配置了 `maniskill_native` 默认配对的场景。多检查点 PPO 计划如需使用旧的
单 worker，须明确配置该基准的默认单 worker 路由，或按检查点拆分计划。

在管理员集群配置的 `profiles` 中，v2 项使用 `schema: sim-platform-profile.v2`。
单容器任务声明 `topology: single-worker`，LIBERO 的双容器配置见下文。`budgets` 分别声明 `queue_wait_seconds`、`startup_seconds`、
`wall_seconds`、`termination_seconds` 和 `finalize_seconds`。全局与项目等待上限同样生效。
`identity` 声明工作进程的 `run_as_user`、`run_as_group` 和 `fs_group`。
`placement` 支持 Kubernetes 原名的 `nodeSelector`、`tolerations`、`affinity`、
`priorityClassName` 和 `runtimeClassName`。每个 v2 profile 必须指定已建立且启用 `preemptionPolicy: Never` 的 PriorityClass。
可用 `workerQuota.priorityClasses` 与 `workerQuota.hard` 限制批处理 Pod 数、CPU 与内存。
临时存储和设备扩展资源的总额度使用 `namespaceQuota`，作用于整个工作命名空间。

LIBERO 的 `image` 固定所选策略的推理镜像摘要。`topology` 是包含以下四项的对象。

| 字段 | 配置 |
| --- | --- |
| `kind` | `policy-simulator` |
| `adapter` | 按模型选择 `pi05-libero`、`oft-libero10` 或 `groot17-libero10` |
| `simulator_image` | LIBERO 镜像的完整 `仓库名@sha256:摘要` |
| `simulator_resources` | 仿真容器的 `cpu_slots`、`memory_mib`、`ephemeral_storage_mib`，以及值为 0 的 `gpu_memory_mib` |

profile 的 `resources` 是两侧之和。仿真容器使用声明的 CPU 预算和 Mesa 软件渲染，推理容器领取其余 CPU、内存、临时盘和一张整卡。初始化容器在两侧启动前使用总 CPU、内存和临时盘预算拉取固定版本，并校验数据。模型包只读挂在推理侧，仿真侧可以读选定的 LIBERO 资产。两侧用本 Pod 的 Unix 套接字交换观测和动作。编排器核对各自的资源证据和两侧退出状态后发布结果。

LIBERO 仿真与 OFT 推理分别使用[原生构建文件](../../config/kubernetes/images/Dockerfile.native)的 `libero-bench` 和 `oft-candidate` 目标。按[角色目录](../../config/kubernetes/images/catalog.json)选择材料锁。
π0.5 的两个推理角色使用[独立构建文件](../../config/kubernetes/images/Dockerfile.native)。LIBERO 选择 `openpi-candidate`，RoboCasa 选择 `openpi-robocasa-candidate`。两者按各自的锁构建，共用六个离线构建工具。阶段名沿用早期回执，发布资格仍须按新镜像摘要单独验收。

OFT 和 GR00T 各使用自己的推理环境和固定权重。伴随 LIBERO 仿真镜像必须支持所选适配器、对应 RPC 和冻结协议。登记前在该镜像内验证目标适配器；给既有 π0.5 profile 更换伴随摘要后也要重新做资格验证。评测任务限于 LIBERO-10。每个 profile 同时固定 `model_artifact` 和使用 `libero-native/libero-vla-default.v1` 布局的 `source_artifact`，登记 `service.model_qualification`、`service.native_preflight` 和 `service.native`。将 `qualification.vla.algorithms` 限定为当前适配器，并将相应的 `model_validation.<算法>` 指向该 profile。镜像、适配器、对象版本或资源预算变化后，重新运行模型真实前向和原生预检。

在 OFT 推理镜像中将 `HUGGINGFACE_HUB_CACHE` 指向 Pod 的可写临时卷，例如 `/tmp/hub`。模型验证和执行子进程继承该路径，固定权重从只读模型卷加载。

同一工作站保留历史 k3d 集群时，先核对各节点与物理 GPU 的对应关系。试点在工作站 K3s 中用独立命名空间和 `requests.nvidia.com/gpu` 配额运行。原冷测集群的 GPU 作业排空后，用节点选择器停止该集群的设备插件，再用 `ValidatingAdmissionPolicy` 和 `Deny` 绑定拒绝普通容器或初始化容器请求 GPU。分别在两个集群读回节点的 `allocatable`，用服务端 dry-run 验证冷测集群能接 CPU 作业、会拒绝 GPU 作业。检查卡回收时，记录取消任务和下一任务各自的 Pod UID、容器退出码与实际 CUDA 设备 UUID。

编排器读回所引用的类别，核对实际 Pod 的调度字段。worker 启动前验证冻结快照、handler、镜像摘要和资源向量。
GPU worker 由冻结资源需求传入已分配的整卡数量。CDI 运行时将旧 NVIDIA 注入标记设为 `void` 时，worker 核对驱动和 CUDA 可见的完整 UUID 集合与声明数量。CPU worker 和输入初始化容器保留禁用 GPU 的设置。
旧 attempt 的 v1 身份按原摘要核验。新镜像与 profile 的正式模型资格通过原预检和验收流程建立。

对象存储部署使用 [Helm chart](../../config/kubernetes/chart/Chart.yaml)。值文件须提供真实的 control/Web
镜像摘要、允许的 API Host，以及本环境的数据库、版本化对象存储和认证 Secret 名称。
API 使用受限数据库角色，编排器另外挂载 attempt 签名密钥。PostgreSQL Secret 的字段名为
`connection`，对象存储 Secret 为 `storage.json`，签名密钥为 `key`，平台令牌为 `token`。
配置可由 `clusterConfiguration` 随 chart 渲染，或由 `clusterConfigMap` 引用已审核的
`cluster.json`。worker 的身份与 `workerServiceAccount` 一致。

双命名空间部署先准备控制命名空间和工作命名空间，例如 `sim-platform-system` 与
`sim-platform-workloads`。Helm Release 安装在控制命名空间，将 `workloadNamespace`
和 `clusterConfiguration.namespace`（或外部 `cluster.json` 的 `namespace`）设为工作命名空间。
控制面 Secret、配置和 TLS 私钥留在控制命名空间。在工作命名空间提供 worker 信任的
回调 CA ConfigMap，以及 profile 引用的资源。chart 在该命名空间建立 worker ServiceAccount、
执行 Role、RoleBinding、quota 与 worker NetworkPolicy。RoleBinding 的 subject 是控制命名空间中的编排器。
对象存储等依赖位于其他命名空间时，配置对应的 `namespaceSelector` 和 `podSelector`。

已有单命名空间 Release 可留空 `workloadNamespace`，继续在 Release 命名空间创建 worker。
切换前暂停准入，排空原命名空间，逐一核对未回收的 attempt 和未完成的对象清理。
两个命名空间使用同一份已核对的数据库与对象存储，历史 task、UID 和对象版本可继续读回。

```bash
helm lint --strict config/kubernetes/chart -f "$SIM_CHART_VALUES"
helm template sim-platform config/kubernetes/chart --namespace "$SIM_TEST_NAMESPACE" -f "$SIM_CHART_VALUES"
```

Web Service 提供静态页面并将同源的 `/api/` 转到 API Service。内置代理对普通请求保留 300 秒的上游读取间隔。数据集的导入、片段预览、下载、训练导出及导出能力查询
可以等待工作节点，按路由所选 profile 的排队、启动、执行、终止和收尾预算之和，再加 300 秒准备与读回余量。
例如工作站 CPU 示例的预览与下载是 5,130 秒。长请求禁用代理重试，避免再次发起任务。实际截止时间仍由任务侧控制。
若部署值和已有 ConfigMap 都没有提供可匹配的 profile，按普通请求处理。
使用公共 Ingress 时，`/api` 直接到 API Service。需另外核对入口控制器、外部代理和客户端的等待时限。
站点更新后分别测试 Web Service 和实际对外入口。

设置 `callbackTLS.secretName` 可为集群内 worker
提供独立 TLS Service，将证书 DNS 名 `<release>-callbacks.<namespace>.svc` 加入
`allowedHosts`，将证书信任链写入 cluster 配置指定的回调 CA ConfigMap。
worker 使用 `https://<release>-callbacks.<namespace>.svc/internal/v1` 回调。
每个副本的暂存及缓存目录使用独立 emptyDir。

导入历史业务库时，按[迁移与联合恢复顺序](local-development.md#在隔离实例演练领域数据切换)
将 `hydrate` 或 `restore-postgres` 的目标设为控制命名空间独立 PVC 上的全新 `platform/`
子目录。先在隔离迁移进程挂载 PVC 根目录，由恢复命令创建此前不存在的 `platform/`。
在安装或重启编排器之前核对原快照来源、实例绑定和目录属主。将 `controllerDataClaim` 设为此 PVC
的名称。只有编排器挂载该子目录，容器内路径为 `/var/lib/sim-platform`。运行用户需有读写权。
空库试点可留空。不要将生成输入缓存、开发数据根或前一次恢复的旧副本挂给编排器。
同机多副本可使用 ReadWriteOnce，跨节点滚动更新须让新旧副本同时访问同一卷，并验证共享文件锁。
参见 [Kubernetes 卷访问模式](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#access-modes)。

API 使用独立临时目录。开放流量前依次完成 `import-snapshot` 和 [`verify-snapshot` 完整读回](local-development.md#在隔离实例演练领域数据切换)，核对历史路径到精确对象版本的映射。
用全新 API 副本冷读数据集、录像和导出，再重建主编排器核对同一实例的绑定、任务恢复与文件读回。
仍依赖宿主原始路径的功能须单独验收。

启用 `networkPolicy.enabled` 时，指定实际 DNS、PostgreSQL、对象存储和 Kubernetes
端点的 peer 与端口。公共 Ingress 控制器和监控采集器分别列入对应 peer。
worker 的工作负载标签需含本 release 的 `app.kubernetes.io/instance`。策略允许
worker 访问存储与 TLS 回调服务，也允许编排器按当前 Pod 身份访问内部采集端口。

升级 API 和编排器前，由离线管理角色执行
`python -m local_platform.persistence.postgres --scope business --credential-file "$SIM_MIGRATION_DSN"`，
将项目数据库升级至该提交要求的完整版本。启动检查逐项核对迁移版本和 SHA-256。比较报告默认保留 24 小时。数据库暂时不可达时，副本最多可在上次确认后的 30 秒内读回已有报告，每次读取仍核对有效期、文件大小和摘要。首次读取需要数据库在线。启用邀请目录时，使用独立凭据和[身份库迁移序列](../../local_platform/persistence/identity_migrations/)。
为两个独立的应用登录角色分别重新执行
`python -m local_platform.persistence.access --credential-file "$SIM_MIGRATION_DSN" --api-role "$SIM_API_ROLE"`
和 `python -m local_platform.persistence.access --credential-file "$SIM_MIGRATION_DSN" --controller-role "$SIM_CONTROLLER_ROLE"`。
将这两个角色各自的连接文件挂载到对应 Deployment。冻结、切换权威库和升级 schema 使用离线管理角色。

从带训练入口的部署升级时，先让运行中的训练结束或取消，再从私有集群配置移除
`training` 路由和 `cli.lerobot_train` handler，并更新邀请网关的工作台路由表。
仍提供 LeRobot 格式下载的部署继续配置 `cli.dataset_export` 及其导出解释器。


## 副本缓存和观测

对象模式的网页轨迹回放先读选定的数据集清单和单条轨迹索引。
解码量或 NPZ 文件超过 128 MiB 时，API 在下载数组前返回 413。缓存未命中时，
单文件版本通过对象缓存的读锁取用，多文件版本只在临时目录校验选定的数组。
作业只接收该轨迹的原始清单、索引和数组。切换版本或执行配置后重新取帧，
已验证的展示缓存不能授予作业资格。记录凭据、下载和离线读取不受网页大小限制。

对象模式的训练导出下载沿用 `/api/dataset-exports/{export_id}` 的登录和范围请求。
API 按数据库索引或迁移进来的小型 JSON 找到已提交的精确对象，核对长度及对象版本后，
将整份不可变 revision 校验到有水位的对象缓存。下载期间保持读锁，传输结束或断开时释放。
只返回绑定的成员，ETag 为该成员的 SHA-256。即使热缓存命中也要核实原始版本仍存在。
容量不足返回 507，已提交索引与工件冲突返回 409。先核对整份 revision、活动读者和卷水位，
不要将过大的文件写入 API 状态卷。单机本地文件下载和原生验收路径不变。

对象模式从已封存版本重建编排器的本地文件。在读取或发布期间持有对应 revision 的读锁。达到高水位时，优先回收最久未使用且没有读者的 revision。默认高、低水位分别为 85% 和 70%，可用 `SIM_PLATFORM_OBJECT_CACHE_HIGH_PERCENT`、`SIM_PLATFORM_OBJECT_CACHE_LOW_PERCENT` 调整。chart 将 Pod 的 ephemeral-storage limit 和缓存卷上限传入进程，使用两者及文件系统容量的最小值。固定版本超过高水位或读者占满容量时，回收该副本的空间后再试。

API 与主备编排器分别在集群内的 `/metrics` 提供 Prometheus 文本。API 记录路由类别、状态码、返回响应头的耗时。编排器记录选主 epoch 与租约余量、排队和执行阶段年龄、watch 重列、限流和回收、封存发布、数据库连接和缓存水位。抓取目标为各 Pod，监控来源通过 `networkPolicy.monitoringPeers` 配置。任务级定位从公开任务事件和 attempt 详情进入。联合恢复步骤见[本地开发指南](local-development.md)。

### 工作站持久盘和接单水位

新建双盘试点按[空库磁盘登记与读回](../design/local-workstation-k3s.md#空库磁盘登记与读回)准备。下述三盘绑定和启动脚本仅适用于已迁移的原工作站。

原工作站的 K3s 状态目录、业务 PostgreSQL、身份 PostgreSQL 和对象持久卷在 data2。etcd 的活动成员位于 `/mnt/data1/sim-platform-etcd-workstation`，宿主将该目录绑定到 K3s 状态目录下的 `control-plane-ssd`。内层 `agent/containerd` 和隔离输入分别绑定到第三块数据盘的专用目录，镜像下载、解包及容器可写层使用该盘。[原节点挂载和启动回执](../validation/single-node-k3s-etcd-20261129.md#12-月-5-日工作站启动设置)

重建这个已迁移的成员时，在首次启动前将下列两个可执行脚本按原名放入节点的 `/usr/local/libexec/sim-k3d/`，再将 `/bin/k3d-entrypoint-etcd-disk.sh` 链接到其中的同名脚本。使用单文件只读绑定安装入口时，将 etcd 检查挂载到 `/bin/k3d-entrypoint-etcd-disk.sh`，将运行时盘检查按原名挂载到 `/usr/local/libexec/sim-k3d/`。入口先读取同目录的磁盘检查。如果同目录没有安装件，入口从这个 libexec 目录加载。只为 etcd 分盘的节点只启用一个启动钩子。恢复 data2 的 `server/db/.sim-etcd-disk`、`server/db/etcd` 相对链接，以及 `/mnt/data1/sim-platform-etcd-workstation/.sim-workstation-etcd-disk` 标记。配置中的三个字段依次为 etcd 盘 UUID、绑定目录在该文件系统内的路径、K3s 状态盘 UUID。本机为 `1928cad7-e993-4487-b912-8b32d57d9c2e /sim-platform-etcd-workstation 42b5bfdf-5926-4d84-a7a8-6472fa713df9`。[etcd 启动检查](../../config/kubernetes/k3d/k3d-entrypoint-etcd-disk.sh) · [磁盘检查](../../config/kubernetes/k3d/k3d-entrypoint-runtime-disk.sh)

入口在启动 K3s 前核对两个 UUID、挂载子目录、读写属性和盘上标记，再核对成员入口链接、各级成员目录、后端库及每一段 WAL。后端库和 WAL 必须是位于已登记设备上的非空普通文件。挂载缺失、选错盘或成员文件缺失都会使入口退出。启动成功后，再从 K3s 进程打开的文件描述符检查 `member/snap/db` 和活动 WAL 的设备号与 data1 一致。

为 containerd 另行分盘的节点还要将 `/bin/k3d-entrypoint-runtime-disk.sh` 链接到可执行的[运行时盘检查脚本](../../config/kubernetes/k3d/k3d-entrypoint-runtime-disk.sh)。节点内由 root 管理的 `/etc/sim-platform-runtime-disk` 只有一行，依次填写运行时盘 UUID、该盘上的挂载子目录（如 `/sim-platform-k3s-runtime/containerd`）和状态盘 UUID，以空格分隔。原节点的入口逐个运行 `/bin/k3d-entrypoint-*.sh`。挂载检查失败时入口退出，K3s 保持停止。重建节点时，在首次启动前安装或只读挂载同一脚本与配置，并核实宿主上的运行时和隔离输入两项绑定。

迁移窗口内保留 data2 上的原运行时目录。开放接单前如需回退，停妥节点、撤下新绑定、核对原目录和挂载保护，再启动并读回业务数据。接单后如需回退，先排空并保全新运行时的写入，再核对回退点。见[工作站控制面维护回执](../validation/single-node-k3s-etcd-20261129.md)。

在宿主获取实际挂载 UUID。启动 PostgreSQL、对象存储或节点前，在服务的
`ExecStartPre` 中运行挂载校验。将 `--directory` 指向预先创建的专用目录。
联合备份前传入 `--distinct-mount` 和 `--distinct-uuid` 核实物理盘独立性。备份盘沿用主盘阈值时可省略额外参数。
两盘水位不同则同时指定 `--distinct-stop-bytes` 和 `--distinct-warn-bytes`，
备份目录用可重复的 `--distinct-directory` 指定。输出中的 `distinct_volume.below_warning` 代表备份盘告警。
`--report-to` 仅上报主盘的 UUID 和可用字节，组合检查失败时上报不可用。
备份盘仅在备份时需要就绪的站点，应将联合检查和日常主盘心跳分开执行。

```bash
python -m scripts.dev.check_workstation_disk --mount "$DATA_MOUNT" --uuid "$DATA_UUID" \
  --directory "$POSTGRES_DIR" --directory "$OBJECT_DIR" \
  --stop-bytes "$STOP_BYTES" --warn-bytes "$WARN_BYTES"
```

无工程虚拟环境时，在宿主实际挂载命名空间中使用
[离线入口](release-images.md#不使用工程虚拟环境的候选检查)。把上面的
`python -m scripts.dev.check_workstation_disk` 替换成
`python3 -I -S -B scripts/dev/run_candidate_tool.py --tools "$CATALOG" "$CATALOG_SHA256" check_workstation_disk`。
先省略 `--report-to` 核对真实挂载和水位。构件库、系统客户端库和监测角色均应能独立于旧运行目录使用。

Schema 11 允许管理员在 `sim_platform.workstation_storage_guard` 登记一条存储策略，
填写 `expected_uuid`、`stop_bytes`、`warn_bytes` 和 `heartbeat_seconds`。
给单独的监测账号执行 `python -m local_platform.persistence.access --credential-file
<管理员连接文件> --storage-monitor-role <角色>`。以小于心跳期限的间隔定时执行上述检查，
增加 `--report-to <监测账号连接文件>`。UUID 不符、目录不可写、水位低于停止线或
心跳过期时，数据库停止新准入和待执行工作的派发。已接收任务仍可读取或取消。正常
观测恢复后重新派发，警戒线以内的可用容量由检查程序的 `below_warning` 字段报告。

业务库迁移 031 也检查终态任务重新入队。存储守卫暂停时，新重试返回 HTTP 503 和
`STORAGE_ADMISSION_PAUSED`，不会占用排队额度或修改任务版本。已受理请求的原幂等键
仍可读回原回执。守卫恢复后，可以用被拒绝的键和仍有效的任务版本重试。
`GET /api/execution-capacity` 的 `pause_reason` 区分存储暂停与普通队列暂停。
页面只展示最近一次读取的状态，每次写入仍由数据库独立检查。

### 恢复原所有者的数据集与模型登记

恢复到专用数据库前，先核对该站的 authority UUID，在独立备份中验证数据集清单、
生成计划与作业、资产版本、模型登记和文件散列。用版本化对象存储保存完整的归档。
离线维护进程可使用 `local_platform.migration.owner_archives`，在同一事务内取得相应
域的写锁，核对专用权威库、归档固定版本及来源，再登记原 ID 和关系。普通 API 角色
只读取恢复后的业务目录。数据集预览按归档中的清单及 episode 成员冷读，删除记录会
屏蔽对应目录。原始作业记录仍可在备份中逐字节核对。

同一模型只能选择一种恢复入口。全量业务快照保留原登记和旧资格请求。由本机迁入的 LIBERO
检查点缺少当前集群的配置、镜像或资格登记时，列表、详情和评测选项显示需重新验证，保留旧行。
在目标站发起新资格请求，用新的任务标识跟踪目标模型。执行准入仍单独核对实际证明。
用于后续镜像更新的 `qualify_release_model.py` 要求已有远程资格，不能代替首次真实前向。

使用所有者归档恢复的模型登记保留原身份、原创建时间和固定对象引用。它在目标站初始显示需要资格验证。
每次验证都将文件保存到独立的尝试目录，第一次发布中断后可以用同一模型 ID 重新提交。
读取仍支持旧版单层目录，只有通过账本核验的证明才可用于执行。
管理员将该对象的 revision 和清单摘要绑定到相应能力 profile 后，由工作台提交正规资格
验证。相同源模型的并发请求使用同一登记，成功后可通过当前镜像的完整资格证明进入评测。

### 从节点可分配资源校准执行池

用 `--config` 传入完整集群配置或含 `clusterConfiguration` 的 JSON Helm values。
使用 Helm 配额时传后者，工具读取 `workerQuota.hard` 和扁平的 `namespaceQuota`，
不会自动查询集群中其他配额。完整配置经过与平台相同的解析，必须显式列出
`volumes`（无挂载时为 `[]`），并核对 values 中指定的作业命名空间和账号。
仅用 `--node-inventory` 离线估算时可只给 `profiles` 及可选的输入存储类和配额。
此时 `configuration_check` 为 `profiles-only`。现场查询或写入要求
`cluster-configuration`，仍需单独验证 Chart、回调连通性和实际授权。
先用按目标节点选择器导出的 NodeList JSON 离线估算。
以下示例按每节点额外预留 4 CPU、8 GiB 内存、8 GiB 临时盘与 12 个 Pod 名额，首批仅派发一项 CPU 任务。

```bash
python -m scripts.dev.configure_cluster_pools --node-inventory "$SIM_POOL_NODES" \
  --config "$SIM_POOL_VALUES_JSON" --reserve-cpu 4 --reserve-memory-mib 8192 \
  --reserve-ephemeral-mib 8192 --reserve-pods 12 --max-cpu-jobs 1 --max-gpu-slots 0
```

核算时过滤未就绪、不可调度及与放置要求不符的节点。按每类最大资源请求计算，
在容纳得下的节点上优先给 CPU 留一个名额。每个匹配节点的 `status.allocatable.pods` 须为完整数量。
`--reserve-pods` 默认为零，按现场常驻、系统组件与滚动升级峰值设置。工具不查询实时 Pod 用量。
优先级配额按匹配的 profile 计算，命名空间配额跨节点共享。
两个容器在同一 Pod 申请两张卡时占两个 GPU 名额和一个 Pod。临时输入 PVC 按任务申请量
及余量核算。每个节点的明细反映扣除 GPU 预留后的容量，实际派发上限查看 `active_capacity`。
参见 [Kubernetes 资源配额](https://kubernetes.io/docs/concepts/policy/resource-quotas/)。

现场将 `--node-inventory` 及其文件名替换为 `--kubeconfig "$SIM_KUBECONFIG" --node-selector "$SIM_POOL_SELECTOR"`。
核对命名空间剩余配额、常驻与升级负载、实际节点和两个池的上限，再用相同参数追加
`--apply-to <运维数据库连接文件>` 更新专属池。离线输入禁止写库。增减节点或调整配额、
profile 后重算。此估算适用于专属任务池，实际 Pod 落点由 Kubernetes 调度。

单独查看 `gpu_profiles`。每个配置按冻结摘要列出一项任务需要的整卡数、能同时满足
设备、CPU、内存和临时盘要求的单节点，以及受限原因。两台各一张卡的机器可以提供两个
单卡名额，双卡 Pod 要求两张卡能落在同一台机器上。静态可分配上限不表示当前空闲。

业务迁移 032 默认保持原有整卡计数。若单卡和双卡任务各自能满足节点、站点和配额要求，
但同时只能容纳一个任务，校准结果会标记 `serial_gpu=true`。此时 `active_capacity.gpu=1`
表示整个池一次运行一个 GPU 任务，按 `per_gpu_job` 核算配额。各匹配节点都留出一项完整任务的
最大开销，不能把这些节点的可选位置相加。双卡任务仍须占用同节点两张整卡，未确认回收前
不释放名额。指定 `--max-gpu-slots 1` 或命名空间只剩一张卡的配额时，双卡任务不能进入清单。
配额恢复后重新校准，能够并行时自动回到整卡计数和 `per_gpu_slot`。

业务迁移 033 让双侧分时任务占用一个物理名额，034 分别记录独占和配对上限。`gpu_mode_capacity` 列出
`exclusive` 和 `paired-time-slicing` 的上限，二者还受 `active_capacity.gpu` 的共同约束。
例如同一池有一台两卡独占节点和一台单卡配对节点，两种扩展资源配额各为 2 且其他资源充足时，
可用 2 个独占名额和 1 个配对名额。一侧用满时可以派发另一侧的可运行任务。
若各类任务都能单独放下而全池只允许一个 Pod，仍按共同上限串行。

[业务迁移 036](../../local_platform/persistence/migrations/036_gpu_node_bindings.sql) 增加
`gpu_node_bindings`，按配置摘要记录符合要求的节点名和节点摘要。各候选节点分别为可能落到
本机的 GPU 任务预留 CPU、内存、临时盘及 Pod 名额。节点的 `gpu_jobs` 表示独立可放置量，
不可相加替代池上限。这些估算仍要求专用节点、准确的运维预留和配额，不能强制其他负载遵守预留。

[业务迁移 037](../../local_platform/persistence/migrations/037_gpu_node_slots.sql) 增加按节点名记录的
`gpu_node_slots`。已有绑定但缺少名额时暂停该配置的派发，必须重新校准。
`--apply-to` 先检查业务库迁移版本和摘要，再在事务内写入计数模式、总上限、分类上限、允许的配置摘要、节点绑定和名额。
新任务在池锁内复核占用，只选一台符合条件且有空位的主机，冻结该次尝试的目标。重算只影响后续领取。
同一任务的双侧分时共占单卡节点的唯一名额。独占任务按整卡数计费。若节点的预留资源只够一个任务，
已验证可单独放下的双卡任务可独占该节点，池上限仍按原计数模式扣减。
取消后直到回收才释放。旧尝试保留原绑定，在每台候选节点上计入占用，无绑定的旧尝试按所有节点计入。
繁忙节点上的排队任务不妨碍其他符合条件的节点继续领任务。

Job 的必选节点亲和与原规则取交集。提交前检查可调度节点，启动时重新检查实际分配的节点。节点重建、资源或 GPU
模式变化、已公布的驱动版本标签变化时须重新校准，不能拿新节点代替原节点。
节点未公布版本标签时，无法仅从 Node 判断驱动变化，应另测容器设备。升级前已有的空值保留旧规则，
不追补历史资格。首次启用绑定前应先排空旧尝试，并对目标配置重新执行现场校准。
旧记录的分类上限为空时只沿用原整卡规则。配对任务须有新校准及对应摘要，空列表暂停所有 GPU 派发。
切换时先排空旧队列和未回收任务，在旧配置下暂停派发。更新后再以目标镜像、节点和配额重新校准。
调度器选取任务和加锁领取时各检查一次，未匹配的任务继续排队，排队截止时间保持有效。
任务详情的 `dispatch_blocker` 会提示需要重新校准（`GPU_PROFILE_NOT_SIZED`）、总量不足
（`POOL_CAPACITY_INSUFFICIENT`）、名额正被占用（`ACTIVE_POOL_FULL`）或存储暂停。
执行时仍核对实际放置和容器设备，校准自身不授予执行资格。

### 受邀项目入口

每个项目前端使用独立 HTTPS origin，对应一份相同 Chart、专属数据库、Worker
命名空间和具桶权限的对象存储账号。入口配置见
[受邀项目配置示例](../../config/kubernetes/invited-projects.example.json)。将示例中
authority ID 替换为各数据库 `domain_authority.instance_id` 的实测值。
API 收到的预期身份须与所连接的库一致，否则在业务执行前返回 409。

每个网关进程的 `directory_max_connections` 限定邀请目录连接数，默认 4 个。
成员检查和审计各自在短事务中核对当前目录状态。目录事务的锁等待上限为 1 秒，单条语句上限为 2 秒。
网关用同一配置限制在途写请求数。转发前先以状态 102 持久登记操作，然后归还目录连接供其他请求使用。
上游返回后，按同一请求编号登记终态。审计连接暂时中断时仅重试记录终态，重复回执按数据库唯一约束去重。
普通写回执的 `X-Workbench-Request-Id` 对应 `workbench_access_events.request_id`。
写请求已开始转发后，如响应丢失、上游身份校验失败或目录暂停终态审计，网关返回 503，保留 102 记录。工作台错误提示、响应体的 `request_id` 和响应头均给出同一核对编号。客户端先按业务编号、可信的 Location 或项目记录核对原操作。此类响应不带 Retry-After；待核期间不要重新提交。
写操作需要身份目录 schema 22，沿用已有最小角色权限。借用等待满 2 秒会返回 HTTP 503 和 `Retry-After`。
复用前的数据库探活语句限时 2 秒。
连接空闲满 60 秒或连接配置文件已替换时，下一次借用会重新连接。

身份目录和业务库使用独立的连接配置。业务库使用默认迁移范围，受邀网关使用身份目录迁移范围。
已有目录升级时只选目录的连接配置，按维护流程先备份并验证实例身份。迁移保留已有目录的版本和 SQL 摘要。
对全新邀请目录执行下列命令。已有活动目录只执行迁移命令。

```bash
python -m local_platform.persistence.postgres --scope identity --credential-file "$DIRECTORY_CREDENTIAL"
python -m local_platform.migration activate --scope identity --empty --credential-file "$DIRECTORY_CREDENTIAL"
```

迁移后使用
`python -m local_platform.identity.directory --credential-file <管理员连接文件> grant <入口角色>`
配置入口账号。使用同一命令的 `invite --issuer <发行方> --email <受邀邮箱> --project <项目>`
登记邀请，多个项目分别传入 `--project`。发行方验证邮箱后，首次登录绑定 subject。
`revoke --issuer <发行方> --email <受邀邮箱>` 撤销该主体后续访问。
`workbench_access_events` 记录主体摘要、项目、受控操作、方法和状态码。

仅需验收登录时，也使用当前邀请目录迁移版本。管理员核对目录实例、唯一受邀邮箱与已验证的回调，
在可信主机使用下列子命令。回调文件由可信登录代理在验证后写入属主专用目录；目录和普通文件均须
属于执行该命令的操作账号，仅属主可访问，
只含 `project`、`issuer`、`verified_email`、`subject`；脱敏运维回执供核对，不能代替绑定输入。

```bash
python -m local_platform.identity.directory --credential-file <管理员连接文件> bind-session-only \
  --authority <邀请目录实例UUID> --project <项目> --issuer <发行方> \
  --email <已核实的受邀邮箱> --verified-callback-file <私有回调记录文件>
```

该命令将唯一主体、单个项目和 `session_only` 成员权限与审计事件在同一事务登记；重复执行保留原记录，
身份、项目或既有权限冲突时终止。该成员可 GET `/api/auth/session` 和从项目同源 POST
`/api/auth/logout`。首页、静态文件和所有业务路由都在转发前拒绝。OAuth2 Proxy 仍负责销毁登录会话。
旧网关回退时只能读到普通成员；保留已升级目录与审计记录。需要撤回该绑定时使用上述 `revoke`，
下一次成员检查将拒绝访问。普通 `invite` 不会将已绑定的仅会话成员升级。

在专用登录项目的网关配置 `projects[]` 中设置 `"session_only_landing": true`。
从 `/signed-out` 登录或重新登录会回到 `/api/auth/session`。浏览器导航显示独立会话页，
只用此项目原有的六条登录路径。同源退出表单由站内网关以 303 交给 OAuth2 Proxy，
完成代理登出后才回到登录页。API 客户端仍可索取 JSON 并跟随返回的固定登出地址。

### 正式工作台授权

已完成 `session_only` 绑定的账号需要正式操作权限时，按获准的发行方、邮箱、唯一项目和目录实例执行下列命令。
命令核对原绑定审计，在同一事务变更成员权限并记录新审计。再次执行会读回同一次变更。
收到正式放行确认后再执行。生效范围由正式网关的路由表、业务项目和资源配额共同约束。

```bash
python -m local_platform.identity.directory --credential-file "$DIRECTORY_CREDENTIAL" enable-workbench-member \
  --authority "$DIRECTORY_AUTHORITY" --issuer "$VERIFIED_ISSUER" --email "$VERIFIED_EMAIL" --project "$PROJECT_ID"
```

恢复原权限时先关闭入口和新业务准入，然后以相同作用域调用 `revert-workbench-member`。
普通 `invite` 用于其他明确批准的账号和项目。每位需要数据隔离的用户使用独立项目。

[正式工作台路由](../../config/kubernetes/invited-workbench-routes.json)覆盖 r7 的 LIBERO 评测、
合成、数据集、资源页和训练导出。先按获准范围审核方法及路径，再写入私有网关配置的 `routes`。
网关验证项目成员和业务实例，入口代理负责登录和静态资源，Worker 回调走独立 mTLS Service。
同一域名切换前应验证正向读写和未获准操作的拒绝，包括运行环境修改、通用内部任务和实时采集。
正式工作台前端用 `npm --prefix apps/web run build` 生成 `dist/index.html`。
单次导入用 `npm --prefix apps/web run build:trial` 生成 `dist-single-import-trial/single-import-trial.html`，
只随单次导入门闸发布该入口及匹配资源。试用的 64 KiB 验收与正式上传额度分别记录。

### 单项目只读试用

试用需要邀请目录 schema 25 及支持 `trial_read_only` 的网关。保持业务库使用其对应版本，
首轮仍关闭任务接单。管理员核对现有 `session_only` 绑定的发行方、邮箱、唯一项目、
目录实例和原绑定审计，只在获准的截止时间内运行以下命令。

```bash
python -m local_platform.identity.directory --credential-file "$DIRECTORY_CREDENTIAL" start-read-only-trial \
  --authority "$DIRECTORY_AUTHORITY" --issuer "$VERIFIED_ISSUER" --email "$VERIFIED_EMAIL" \
  --project "$PROJECT_ID" --expires-at "$AUTHORIZED_DEADLINE_WITH_TIMEZONE"
```

只读试用可以打开本项目工作台。业务读操作仅有网关同时允许的 `/api/overview` 和 `/api/runs`。
其他业务读取、提交、上传和跨项目访问均拒绝。本项目的队列、Worker 和对象配额维持部署配置。
通过普通登录入口仍可检查会话及退出，试用不会添加项目成员关系或更换主体。角色变更和管理员审计
在同一事务记录，审计含项目、主体摘要、操作、状态和授权截止。重复执行相同授权不会重复写入。

到期后，新请求按原 `session_only` 处理。提前结束或清理已到期的试用时，将子命令换为
`end-read-only-trial`，使用同一条授权截止。结束后原登录绑定仍有效，同一截止无法重新启用试用。
结束并验证权限后可回退网关。旧的成员解析接口不会把受限试用当作普通成员。
该配置需要可撤销的服务端会话存储和未登录返回 401 的会话 API。验收时在第二个隔离的
合成浏览器上下文保留退出前的会话，确认登出完成后读回 401，且服务端记录已撤销。

专属 TLS 源站使用 Nginx 时，在已受访问控制的原有精确 `/oauth2/sign_out` location
内包含[代理错误处理](../../config/kubernetes/session-only/sign-out.location.conf)，并在该专属
server 内包含[内部重试页](../../config/kubernetes/session-only/retry.server.conf)。
上游会话存储删除失败时，代理可同时返回 500 和过期 Cookie。源站此时返回 503
和原生重试表单，让同一浏览器保留票据。重试成功后正常转发代理的清除 Cookie 与
302 跳转。部署时验证同浏览器重试和原会话失效，保留现有 TLS、身份检查与六条公开路径。

### 单项目单次示范导入试用

在原入口关闭时将独立邀请目录从 schema 25 迁至 26，保留原目录、ACL 和审计的恢复点。
网关使用支持 `trial_dataset_import` 的版本。只有获准项目的私有网关配置才设置
`"allow_import_trial": true`。该项目使用独立业务库、专用 Worker 命名空间和版本化对象桶。
完整业务 Helm 只启用锁定的 CPU 导入 profile，单编排器、单派发线程，命名空间限制 1 个 Job、1 个
Pod、GPU 为零。项目队列容量设为 1，限制对象上传和保留总量。确认项目 authority、实际异步导入、
HTTPS 回调 Service 的端口和 CA，以及 Worker 所在命名空间对版本化对象端点的 DNS、端口和策略。
用指定对象版本做一次写、读、删探针。公网入口的允许路径与截止由一次单独批准的操作设置。

管理员只对已经核实且仅属于一个项目的 `session_only` 绑定启用试用，最长 15 分钟。
省略项目开关、路由没同时配置、目录状态异常或身份不符时，拒绝导入。

```bash
python -m local_platform.identity.directory --credential-file "$DIRECTORY_CREDENTIAL" start-import-trial \
  --authority "$DIRECTORY_AUTHORITY" --issuer "$VERIFIED_ISSUER" --email "$VERIFIED_EMAIL" \
  --project "$PROJECT_ID" --expires-at "$AUTHORIZED_DEADLINE_WITH_TIMEZONE"
```

工作台唯一写入路径是 `POST /api/datasets/import`，要求 `application/zip`、`Prefer: respond-async`
和幂等键。网关按配置和 64 KiB 中的较小值限制实际上传。转发前重新核对初次观察的截止、绑定身份和项目。
准入事务同时保留幂等键摘要、文件摘要与 102 审计。一个试用授权最多向上游转发一次 POST。准入后遇到
连接失败、响应丢失或业务拒绝时，名额继续保留。业务端暂时查不到任务时，后续操作仍只读回原状态。

同键同文件的重复提交在网关转换为原状态 GET，并返回同一个 `X-Workbench-Request-Id` 和
`Location`。换键或换文件返回 409，当前路由允许时附上原 `import_id` 和 `Location`。
工作台可以从提交响应中的 `Location` 或当前认证会话的 `trial_import_status_url` 找回状态。
试用读取限于同项目的导入目录、数据集预览和版本。原导入状态仍受身份、项目和试用截止约束。

撤回时先关入口，再用 `end-import-trial` 和同一个绝对截止清除试用权限。自然到期后恢复会话权限。
审计中以 `trial_import_id` 关联原任务，再按 `request_id` 查原 POST 的 102 和网关终态。
目录可写时，转发或读回遇到传输错误会写入 503，重复提交产生的读回另记为 `trial-import-readback`。
网关终态用于核对传输，业务是否受理或发布以原导入状态和封存结果为准。
撤回权限后，已受理任务由专用业务端继续执行或按运营选择停止。取消时从私有 API 读回任务修订，
同一任务调用 `POST /api/v2/tasks/<任务UUID>/cancel`，传 `expected_revision` 和取消幂等键。
最终核对任务终态、Job／Pod、租约、对象上传及回收回执。在回退数据库或删除临时桶之前记录已发布
对象的准确版本并保全需保留的结果。孤立且已到期的上传使用
`python -m local_platform.migration.artifacts --credential-file "$BUSINESS_CREDENTIAL" collect-garbage --upload-id "$UPLOAD_ID"`
按既有 GC 规则回收，保留正常发布版本。正式入口仍须验证外部撤回与实际相同作用域的写入。

运行 `python -m local_platform.identity.gateway --config <项目配置> --socket <私有目录/gateway.sock>`。
为专属 OAuth2 Proxy 配置该 Unix socket 上游、固定 OIDC issuer、TLS、授权码
PKCE S256、nonce 校验和每个允许的精确回调 URI。保留受信任的身份头替换、
禁止客户端 Bearer 直通、使用 Secure 和 HttpOnly 会话 cookie。单独的项目域名
让两个浏览器页签分别固定到各自的项目。前端按当前成员关系列出项目切换入口。
普通用户可用的 API 方法和路由由管理员结合逐项前端验收发布。内网回调和
管理端口独立部署。对象版本下载可在配置固定项目 `object_origin` 后由入口流式返回。

项目队列上限在对应数据库的 `queue_limits` 配置，运行时限由该项目的固定 profile
预算执行。独占资源池的各项目派发和等待额度总和应在工作站分配额内。管理员使用
`SELECT configure_project_object_quota(<项目键>,<单次上传字节>,<保留字节>)` 登记对象额度。
已有不可变修订、待传内容和等待清理的放弃上传一并计入。工作台返回 413 或 429，
已接受的同键请求仍能读回原回执。这个额度按已声明的逻辑字节计量，卷剩余空间
另由宿主水位控制。在独立项目数据库内，旧业务使用的项目键为 `default`。

### 按项目开放注册和审批

开放注册的项目沿用每个 HTTPS origin 独立映射到业务实例、预期 authority 和服务凭据的部署方式。身份代理检查固定 OIDC 发行方、主体及已核实邮箱，经专属 Unix socket 将身份交给网关。把工作台和身份目录放在私网，只有身份代理连接网关。为允许申请的用户配置相应的 OIDC 登录范围。业务成员身份由数据库中的项目关系决定。

先对该部署的独立身份库执行迁移，从受控位置读取**已核实的原所有者登录记录**，将它与库中的既有主体和项目绑定核对。下面的变量指向操作方受控的文件或已核对的实例标识。网关数据库角色仅取得所需函数的执行权限。

```bash
python -m local_platform.persistence.postgres --credential-file "$DIRECTORY_OWNER_FILE" --scope identity
python -m local_platform.identity.directory --credential-file "$DIRECTORY_OWNER_FILE" \
  bootstrap-site-owner --authority "$DIRECTORY_AUTHORITY" --verified-callback-file "$OWNER_CALLBACK_FILE"
python -m local_platform.identity.directory --credential-file "$DIRECTORY_OWNER_FILE" \
  grant "$GATEWAY_ROLE" --registration
```

所有者记录使用受控私有目录中的原回调格式，含 `issuer`、`subject`、`verified_email`、`project`。身份 schema 27 保留已有成员绑定。初始化重复执行时仅接受同一所有者，站点管理员在启用注册的项目内管理申请和访问工作台。每个需要开放的 `projects[]` 配置项显式设置 `"public_registration": true`，在其网关中加载[工作台路由清单](../../config/kubernetes/invited-workbench-routes.json)。入口放行该项目的 `/access` 和下列身份路由，继续沿用原有的登录、回调、业务与退出路径。原邀请模式可按项目独立使用。

| 使用者 | 操作 |
| --- | --- |
| 已登录用户 | 首次打开首页会进入 `/access`。提交加入当前项目的申请后可刷新状态或退出。获批后从「进入工作台」打开资产。工作台侧栏的「项目权限」返回此页。 |
| 站点管理员 | 在目标项目的「项目审批」页查看申请，批准为普通成员、拒绝申请或撤销已授予的项目权限。 |
| 网关 | `GET /api/auth/registration` 返回本人在本站点、当前项目的状态。`POST` 同一路径提交申请。`GET /api/auth/registrations` 与 `POST /api/auth/registrations/<账号 UUID>/{approve,reject,revoke}` 仅供站点管理员使用。写请求需要当前项目的 HTTPS Origin，身份、项目和角色均由服务端确定。 |

每个请求重新查询权限。申请、决定、普通成员链接及其审计在同一事务中提交。审计表 `workbench_registration_events` 保存时间、操作者、对象账号、项目和结果。业务访问及权限拒绝沿用 `workbench_access_events`。申请人只能查看自己的状态。拒绝和撤权结果可在登录后查看，旧会话再读受保护的文件时会重新检查成员关系。
