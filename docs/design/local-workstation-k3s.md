# 本机单卡工作站的 Kubernetes 部署方案

交付目标是让单人工作台在一台干净机器上，仅凭受控代码、固定构件、已验镜像、站点配置和可恢复的业务数据重建。
本机 Ubuntu、单节点 K3s 和一张 4090 是首个站点。平台使用集群声明的容量和已分配的设备，不能把本机设备号、
盘符或节点数写入通用配方。目标集群须具备相应架构、存储、网络、设备和权限。先支持 Linux amd64，
其他架构需要相应的二进制锁及实测。整机停机会中断服务。多人、审批和公网入口单独规划。

## 从当前状态到完整交付

先看[实施顺序和未完成项](roadmap.md#单机部署实施计划)。下表是各阶段的放行条件。作业、镜像与站点分别验收。
空库验证不需要停用本机开发实例。迁移前保留原目录及可启动的原环境，先确认源端实际进程和入口，不能仅凭端口号推定在线。

### 证据起点

2026-12-20 以 `be701399` 的工作区和私有回执为起点，按[旧实现分类与复核](../validation/local-workstation-audit-20261220.md)重新核定依赖。
清理后以 `b4d81ec1` 复验。输入清单、材料和源码分别绑定，后续提交按实际变更核算影响。

| 已有证据 | 仍需证明 |
| --- | --- |
| [角色目录](../../config/kubernetes/images/catalog.json)对应 22 个在用自研角色。已在本机完成[封存与冷热复建](../validation/local-workstation-audit-20261220.md#普通构建与独立冷复建)，测过[仅控制面增量更新](../validation/local-workstation-audit-20261220.md#第二批普通构建与控制面更新)，原生包锁和上游声明差异分别记录 | 新节点冷恢复和逐个业务入口的站点验收。原有工作站标签和临时测试镜像均不自动取得发布资格 |
| 已按原始摘要、平台和层顺序核定 7 个基础镜像并载入本站 Docker。用本地别名传给构建器，保留原始引用和配置摘要 | 私库与节点 CRI 的冷拉、恢复和引用核验。Docker 本机别名不直接下发给集群 |
| 两盘已有容量保护、恢复点和模型、资产、回放、生成输入副本。9 个业务 SQLite 库已从备份隔离恢复，394 组合成与导出关联已读回 | 在目标数据库、版本桶和控制卷完成迁移、联合恢复和最后增量核对。[旧报告复核](../validation/local-workstation-audit-20261220.md#恢复构件发布和迁移)分开跟踪缺少原件的 156 份主报告和 145 份原始报告。两类在 86 条配方上重叠，后续同配方验收不能补签旧报告 |
| 已核对 K3s、Helm、PostgreSQL、SeaweedFS 输入，离线渲染 Chart，并在临时容器验证[数据库、版本桶与镜像仓库](../validation/local-workstation-audit-20261220.md#断网回归与联合恢复) | 未启用正式基础设施。端点隔离、节点重启、真实发布回滚、同卡共享和任务互斥仍待现场确认。原双卡站点历史成绩分开保留 |

复核时从私有维护目录的 `postcheck.json` 定位两份回执并核对独立摘要，再按回执核对 `inventory.json`、
`inputs.json`、构件目录和各角色预检结果。输入副本和恢复点用各自清单。私有路径、凭据和原始业务证据留在站点。
源提交、依赖、协议、硬件或输入变化后按依赖重算受影响范围，旧资格不自动转给新组合。

[12 月 22 日的分项证据](../validation/local-workstation-audit-20261220.md#12-月-22-日复核)覆盖
M2 的同提交构建、M4 的真实浏览器与临时数据服务、M5 的发布中断恢复和验收作业草案、
M6 的回放、双容器样例与[真实生成及导出读回](../validation/local-workstation-audit-20261220.md#原生生成与故障读回)，以及 M7 的断源恢复。
已在无原 Git 历史、无本机运行目录的单提交副本重建控制镜像。随后在[单卡空库试点](../validation/local-workstation-audit-20261220.md#单卡空库试点)启用 M3 基础设施，
实测 M4 工作台和部分 M6 路径。试点使用按摘要固定的候选镜像，尚未完成整节点恢复、正式发布或切流。

### 里程碑和依赖关系

| 里程碑 | 前置和可并行工作 | 完成时必须能出示的证据 |
| --- | --- | --- |
| M0 固定基线 | 从当前在用版本起步，独立记录原站点和本站 | 角色、入口、执行源码、解释器、包锁、模型、协议、卷、版本及消费者清单。恢复点可在隔离目录读回，列出未备份项和仍在变化的源 |
| M1 构件与基础镜像 | 依赖 M0。首批只选 `control`、`web`、`worker-data`，同时准备其他配方 | 每个目标有固定 Dockerfile、完整源码提交、锁及可追溯来源。对照官方引用、平台清单、配置与层，检查构建器按精确摘要可见。缺件、错架构、替换内容和断网缺层均有失败记录 |
| M2 独立构建 | 各角色通过 M1 即可开始，不等待 K3s 或其他角色 | 无宿主虚拟环境或个人缓存的冷构建与重复构建，记录峰值、耗时、网络、镜像身份、非特权启动、实际包及兼容差异。另留正常构建回执，与同提交材料回执配对。运行控制面无需加载仿真栈 |
| M3 节点与数据服务 | 与 M1、M2 并行准备。实际操作依赖站点容量、维护窗口和授权 | 节点重启 Ready、磁盘身份、守卫心跳、调度余量、私库冷拉、DNS/TLS 与隔离反例。PG 标记及同键两版对象重启后可读。控制卷和备份独立。实际回调与对象地址分别验证 |
| M4 空库 CPU 工作台 | 首批 M2 加 M3。使用隔离库、桶、卷与入口 | Web、API、编排器、PG 和对象服务各一份。浏览器导入、检查、预览、下载、取消、重试，重启后按版本冷读。关联请求、attempt、Job、Pod、镜像和输出。再按需加入资源检查、MuJoCo、CPU 回放及独立导出，官方读取器重开 HDF5 和 LeRobot |
| M5 本地持续交付 | 变更选择与失败用例可从 M0 并行做。依赖 M4 首个已验发布基线 | 本地受控主线提交自动触发变更分析、构建、验收和更新，云端额度为零也能工作。实测无关提交不发布、并发提交不倒退、失败不替换现役、第二版回退再前进。进行中的任务保留原有输入与镜像 |
| M6 计算覆盖 | 各批 M2 加 M4，先独占单侧，再验证双侧同卡。按站点配置复测多卡 | 见下方角色批次。每组给出实际前向、初态、动作、评分、成功或失败、录像、冷读、显存峰值、并发排队、取消及重新分配证据。双侧按实测物理 UUID 验证。禁止把一次冒烟写成完整评测 |
| M7 迁移与灾备演练 | M0 起可做只读对账。M3 后隔离导入，M4 后端到端冷读，可与 M5、M6 并行 | 从独立恢复点还原 PG、文件根、对象原版本及发布账本，核对表、序列、对象、绑定、作业与历史结果。验证重复导入、故障续作、错误卷拒绝、单写端、回退与恢复后新建任务。记录实测丢失窗口和耗时 |
| M8 受控切流 | M4、M5、M7 及开放能力的 M6 均通过。需单独批准停写和切换 | 空站与迁移目标分开。源端排空后冻结，补齐最后变化，核对最后一次已确认写入、活动任务和对象版本。仅一个控制器可接单。先验证目标读写再切入口，按下文分界执行回退。部分能力试用不得标记旧系统已替代 |
| M9 可移植性和逐项退役 | 依赖 M8 和全部在用能力的覆盖，旧环境保留至逐项批准 | 用另一隔离目标或新节点复建，切换站点配置后不依赖开发机路径。完成无宿主环境启动、构建和回退演练。按解释器列出所有使用方、最近一次新环境实跑、恢复路径和未解除引用。未满足任一项即保留 |

**首批交付与完整交付分两次判定。** M4 可用于隔离试点。M9 才能证明可脱离开发机。
缺少可信源版本、构件、恢复介质或现场权限时，记录受阻角色、下一项最小操作和风险，继续其他独立批次。
里程碑不构成授权。下载新软件、安装或启动基础设施、变更凭据或权限、操作现网、冻结迁移、切流及清理原件均须遵循实际授权。

### 角色批次与交付验收

- 首批三项共用平台锁和前端锁。第二批为 `worker-resource`、`worker-lerobot-export`、`worker-mujoco`、`replay-libero-cpu`。
  数据导入与普通下载先验，专用导出单独验收。首个 GPU 任务不要求先完成所有导出。
- `bench-maniskill` 和 `policy-maniskill-torch` 已完成[本机 GPU 仿真与 CPU 推理](../validation/local-workstation-audit-20261220.md#单侧使用-gpu-的原生检查)。
  站点另验每个检查点的路由、模型目录、预检与任务分别启动、两侧退出后释放卡。模型未达到目标与任务执行失败分别记录。
  已用现有 CPU 回放镜像和 `policy-groot` [联调 LIBERO-10](../validation/local-workstation-audit-20261220.md#libero-10-与-gr00t-的隔离联调)。
  另以独立 `bench-libero` 候选[分别跑通 OFT 和 OpenPI 的单回合](../validation/local-workstation-audit-20261220.md#独立镜像的双容器读回)。正式镜像按新摘要逐一验证，另验 GR00T。
  两个默认组合各有一侧使用 GPU。另在临时容器实测 GR00T 推理与 NVIDIA EGL 仿真共卡，
  仅供同卡预算参考。保留现行 LIBERO 的 CPU 渲染协议，在集群单独验证双侧调度和互斥。
- 双侧 GPU 分别验证 `bench-simpler` 与 `policy-octo`、`bench-robotwin` 与 `policy-openpi`、
  `bench-robocasa` 与 `policy-openpi-robocasa`、`bench-robodojo` 与 `policy-pi05-robodojo`。
  先验证隔离分时池，后续可以独立验证 DRA。两侧同 Pod，任务间保持物理卡互斥。资源不足时排队或说明不支持原因，
  不自动调整精度、负载、协议或成功判定。多卡节点先验同节点分卡，同卡模式只在独立单卡节点试验。
- `gen-maniskill`、`gen-robocasa-mimicgen` 及前述复用的生成、采集和回放入口按配方验证。
  对照上游源码、官方回放源、任务布局、数据划分、成功轨迹及导出读回。按实际变更决定重验范围，不为缺失旧路径重造报告。

每个角色进入构建前分开记录候选清单、已验证归档、实际可用基础镜像和已暂存输入。
构建成功后再记录角色、完整提交、Dockerfile、构件目录、镜像摘要和实际运行版本。同一镜像的不同入口各自保存任务回执。
测试失败、未运行、环境缺失和通过必须分列。回执含站点、时间和可读回的证据位置。

原有九个候选已并入[普通批量构建](../guides/release-images.md#先核对整批构建)，其中包括 LIBERO 三个源码包的成品锁和两套 OpenPI 所需的源码及工具。
旧候选的原始报告留作溯源。按当前配方重新取得同一提交的暂存、本机构建和 OCI 封存回执。
每个入口核对离线安装结果、协议与实际任务结果。对不影响任务语义的小幅数值偏差保留原始数据和判定依据，状态翻转、缺帧或协议不一致须单独调查。
应用变更优先[仅写构建缓存](../validation/local-workstation-audit-20261220.md#原生构建缓存复用)。需要新增可运行镜像时先查库存、容器、封存和回退引用。
待取候选与已验发布物分别登记，按文件名、Python ABI、架构和原始摘要匹配，源码提交要能在本地还原所需目录树。
对历史环境的可选依赖冲突，先验证真实入口与上游限制，再决定隔离或补齐。禁止从安装目录反推可发布的包。
大型资产、模型和基准自带的数据由独立输入清单管理。源码按需取 Git 对象，核对 LFS 指针和子模块，遇到未登记的资产或自动下载立即停止。
以可核验的输入身份复用未变资产，新增、改变或失去可信记录的对象再验。切换和恢复须按实际版本读回，不能用缓存替代。

### 本机变更到发布

首次生成发布计划时逐项指定可独立构建的角色。后续按本站已验发布账本逐角色比较。若在用镜像缺可信来源，自动发布暂停并报告原因。
[本地主线交接检查](../guides/release-images.md#核对本地主线事件)可从已验账本产生稳定事件标识，区分无变化、需构建、配置复核与受阻。
[批量构建](../guides/release-images.md#先核对整批构建)串行复核交接、整批容量和每个本地回执。
已有[单项增量构建与同输入复用](../validation/local-workstation-audit-20261220.md#限额内的控制镜像增量构建)，
[站点计划及发布核对](../guides/release-images.md#从站点批次生成更新计划)已在隔离测试串联。
[单次入口](../guides/release-images.md#处理一次已验证的主线变更)消费本地软件回归结果，串联变更选取、暂存、整批构建和重复通知复核。
本机日常可用 `--cache-only` 验证增量构建。正式事件可[自动封存并生成计划](../guides/release-images.md#主线构建后自动封存并生成计划)，复核镜像预算、共享层、验收命令和原站点基线。
待接入实际站点触发器，在隔离站验证真实构建、资格、发布、回滚与主线前移后的恢复。
工作区未提交的编辑可做预览，不能被当作已发布源码。构件库只存固定内容，依赖层按平台、解释器和实际锁分组，
先复制锁和安装依赖再复制业务源码。未变内容复用已核验层，变更共用执行身份须重验所有受影响的角色与组合。

1. 校验提交和站点基线，区分镜像、站点配置、文档和未知共享输入。保留缺配方和来源不明的阻塞信息。
2. 对选中角色执行[材料检查与独立构建](../guides/kubernetes-execution.md#从已封存的构件离线构建)，
   从相同输入的两份回执生成[发布计划](../guides/release-images.md#从离线构建生成发布计划)。
   缓存测试和离线暂存都不能签发正式镜像身份。
3. 通过候选库、隔离资格和真实任务后才可发布。锁内再读当前修订、候选摘要和期望提交，过期计划停止。
   Helm 更新后核对实际镜像、Pod、数据库与对象版本及一次业务读回，再确认新基线。
4. 构建或资格失败保留原版本。应用升级失败先对账应用、账本和数据兼容性，按[回退决定](#备份回退与扩容)处理。
   资格、备份、在途任务或回退槽仍引用的镜像和构件不回收。GitHub Actions 可提供补充回归，本站不依赖其启动。

## 本机基线与交付范围

北京时间 2026-12-20 22:23 封存 13 个候选后取样，NVMe 可用约 365 GiB，机械盘约 4,855 GiB。空库数据任务与升级错峰建议预留 465 GiB，
加导出及检查需 473 GiB，迁入历史再加导出需 569 GiB。按未取整字节计对应还差约 99、107 和 203 GiB。这些值包含运行峰值和告警余量，
构件检查可独立进行。容量和卷预算要在每批启动前重算。现有分区计划尚未单列控制卷，
空库拟给控制卷区 16 GiB，历史目标拟给控制卷区 72 GiB、对象区 56 GiB。卷申请、目录上限与磁盘真实余量分开核对。
独立构建不沿用部署余量作为停工条件。按临时文件、Docker 存储和封存目录的实际可用空间及峰值串行准入，
用[单机镜像限额](../guides/release-images.md#限制本机候选镜像)约束标签数、配置数、每角色版本和逻辑字节。优先复用原回执。
达到上限时先对账，禁止依靠逐批上调上限或自动清除无标签内容来腾出空间。运行预算保持独立。
这项例外不适用于安装、业务切换或删除历史镜像。下表保留首次采样，不能作为当前入口、服务或余量证明。

2026-12-10 在宿主机只读盘点。容量为当时可见值，上线窗口重新取样。下文的安装、迁移和验收均为计划。仓库另有双 RTX 4090、data1/data2/data3 和公网身份网关的原工作站。它提供可复用的镜像职责和业务回执，两台机器分别维护站点配置、发布账本和资格记录。[原工作站设计和镜像清单](scheduling-deployment-audit.md#单机最终部署方案) · [迁移后的本机工作台记录](../validation/workbench-pi05-portable-bindings-20261209.md)

| 项目 | 本机观测 | 对部署的影响 |
| --- | --- | --- |
| CPU、内存、系统 | i9-13900K，24 核、32 个逻辑 CPU，125 GiB RAM。Ubuntu 22.04.5、内核 6.8、cgroup v2。2 GiB swap 已启用，约 1.6 GiB 在用 | 按节点实际 Allocatable 核算，给桌面、开发进程及系统守护进程留量。在维护窗口验证 kubelet 的 swap 策略 |
| GPU | 1 × NVIDIA GeForce RTX 4090，24,564 MiB，驱动 580.196.07，NVIDIA Container Toolkit 1.20.2 | 一次最多调度一个需要整卡的作业。宿主开发任务和 Docker 容器也能占卡，GPU 验收须协调排空 |
| NVMe | 根文件系统 ext4，约 1.8 TiB，可用约 578 GiB。工程、开发数据、Docker 当前共盘 | 热数据库、etcd、首批对象和作业工作集用 SSD，设置根盘水位 |
| 机械盘 | 独立 ext4，约 7.3 TiB，可用约 5.1 TiB，通过 fstab 按卷标识挂载 | 建立站点专属子目录，放私库、联合备份和隔离恢复卷。启动时校验实际 UUID、物理盘和读写状态 |
| 运行服务 | `127.0.0.1:8080/` 返回 HTTP 200，实例内有 SQLite 和 WAL。Docker 27.5.1 与宿主 containerd 活跃，Docker 已登记 NVIDIA runtime，默认 context 未列出容器。k3s、kubelet 服务未运行，宿主 PATH 未发现 kubectl、Helm、k3s、k3d | 按空集群首次安装设计。K3s 自带 containerd。为它单独验证私库、CRI 和 GPU 注入 |
| 已有材料 | `.local-data/platform/` 约 28 GiB，官方源 `.local-data/source-replay/` 约 106 GiB，`.models/` 合计约 97 GiB，`.runtimes/assets/` 约 42 GiB，`.runtimes/envs/` 约 137 GiB | 按首批任务选资产和权重，先算重复版本、展开及恢复空间。原生环境由固定镜像重建 |

本轮用户入口限定本机回环。第一版提供工作台、已有数据读回、CPU 数据任务和通过本机资格的单卡任务。多成员登录、局域网或公网访问是后续可独立验收的范围。旧站的私库、DNS、隧道、OIDC 客户端、签名密钥和磁盘路径均需有本机来源才可启用。

## 拓扑与进程职责

```mermaid
flowchart LR
    U["本机浏览器"] --> E["回环入口"]
    E --> W["Web ×1"]
    W --> A["API ×1"]
    A --> D[("PostgreSQL")]
    C["编排器 ×1，数据库选主"] --> D
    C --> K["Kubernetes API"]
    K --> J["按 attempt 创建 Job / Pod"]
    J -->|"内部 HTTPS 回调"| W
    A --> S[("SeaweedFS 版本桶")]
    C --> S
    J -->|"限时对象授权"| S
    D -.-> B["机械盘联合恢复点"]
    S -.-> B
```

| 放置位置（拟用名） | 常驻或按需 | 职责与部署边界 |
| --- | --- | --- |
| 宿主、`kube-system` | 单 K3s server，含可调度 agent、内置 etcd、containerd、CNI、CoreDNS。GPU 阶段再启用设备插件及节点特征发现 | Docker 用于本地构建，节点按 digest 从私库拉取 |
| `sim-local-system` | Helm release `sim-local`。Web、API、编排器各一份 | Web 代理同源 API。API 接收请求、查询历史和处理回调。编排器沿用 PostgreSQL epoch 选主和对账。单副本重启时允许短暂中断 |
| `sim-local-data` | PostgreSQL 16 单实例、SeaweedFS 单机 S3 服务，各自独立持久卷和 ClusterIP | 数据库保存权威业务记录、队列、权限和发布索引。对象保存模型、场景、轨迹、录像及导出。SeaweedFS 的 filer 元数据、卷数据与配置均纳入备份。启用人员身份时单建身份库和账号 |
| `sim-local-jobs` | 每个 attempt 创建 Job，业务容器按 profile 组合 | CPU 作业通常单容器。成对评测在同一 Pod 内运行仿真与策略。输入初始化、双侧退出、回收和封存属于同一次 attempt |
| `sim-local-qual`、宿主私库 | 隔离验收 Job。候选库和正式库独立运行 | 验收者可建资格 Job，普通工作负载无此权限。私库持久化到机械盘，节点仅获拉取权限。构建、发布账号分开 |

**本站先运行五个常驻业务 Pod**，含三个应用和两个数据服务。API 和编排器共用 control 镜像。K3s、私库、存储监测及临时 Job 另计。首批只在隔离空库接入 CPU 数据任务，使用 web、control、worker-data 三个自研镜像和两个数据服务镜像。多人登录和审批另行验收。

现有 Chart 交付三种 Deployment、两个业务 Service、可选回调 Service、RBAC、配额及网络策略。Chart 默认每种应用两个副本，本站在 values 覆盖。模板只为副本数大于 1 的应用创建 PDB。PostgreSQL、版本桶、持久卷、命名空间、PriorityClass、GPU 插件、证书、私库和登录网关由站点另行配置。编排器是执行命名空间的写者，API 不需要 Kubernetes 令牌，worker 只持有本次 attempt 的授权。[Chart 默认值](../../config/kubernetes/chart/values.yaml) · [工作负载模板](../../config/kubernetes/chart/templates/workloads.yaml) · [授权清单](../../config/kubernetes/chart/templates/rbac.yaml)

### 隔离空库的数据服务

[独立清单](../../config/kubernetes/workstation-data.example.yaml)供自管数据服务的单人试点选用，已有合格服务的站点可直接提供连接。两个 StatefulSet 默认均为 **0 副本**。服务名、命名空间、选择器、密钥引用和卷名须同站点配置一起调整。保留 `OnDelete`，切换镜像或轮换启动配置时先排空，确认旧实例退出后再重建。每个实例只允许 1 副本，禁止强删仍可能写盘的 Pod。

1. 准备独立数据命名空间、可执行入站与出站策略的网络插件及保留型卷。分别为 `sim-pg`、`sim-s3` 准备 8 GiB 空卷，并为编排器另留 8 GiB 独立卷。每个数据卷按节点绑定、限制单节点读写，落实底层配额和目录属主。清单还用强制反亲和避免误扩容后在同一主机并发写盘。选取 Linux amd64 时，核对注解中的[上游索引](../../config/kubernetes/images/catalog.json)、实际镜像回执和私库的子清单摘要，替换示例中的无效地址。改平台须重选子清单。节点拉取授权与业务凭据分离。
2. PostgreSQL 以 999:999 运行。卷挂在 `/var/lib/postgresql/data`，`pgdata` 子目录由该用户持有、权限 0700。提供 `sim-pg-server` 的 TLS 文件及 `sim-pg-bootstrap` 的 `password`。首次初始化在本地套接字使用管理员身份，创建隔离业务库及独立的迁移和运行角色。按[认证规则](https://www.postgresql.org/docs/16/auth-pg-hba-conf.html)拒绝远程 postgres 和明文连接。确认受限角色登录正常后，一并撤下 bootstrap 卷、挂载与相关环境变量，在隔离卷重启验证。若初始化中断，先核查 PG_VERSION 与建库记录。不能假设重启会重新执行初始化。
3. SeaweedFS 以 1000:1000 运行。整卷挂到 `/data`，保留 filer 元数据、配置和卷。为 `sim-s3-server` 提供 TLS 文件，`sim-s3-identities` 的 `s3.json` 须包含实际的受限身份并禁用匿名访问。[mini](https://github.com/seaweedfs/seaweedfs/blob/4.53/weed/command/mini.go) 的 24 个 128 MB 卷仅供空库小样本，包含额外占用，不能据此推算可用量。临时授权存储管理员从受限维护环境建桶并启用版本，随后收回维护通路。主端口同时配置私钥且独立 HTTPS 端口为 0 时使用 [TLS](https://github.com/seaweedfs/seaweedfs/blob/4.53/weed/command/s3.go#L515-L604)。Chart 对象端口同步设为 8333。
4. 先在新命名空间做服务端试算，禁止直接对已有实例套用零副本示例。检查是否还有其他策略扩大访问范围。确认凭据与私钥的投射权限、只读根和临时目录，再分别启动。探针只检查监听。用实际角色验证数据库 `verify-full`、对象 CA 和桶版本查询。核验错误身份、明文和跨命名空间访问被拒绝。对同键写两个版本，重建两个 Pod 后读回数据库标记及两个指定版本。管理、存储监测和恢复另开受限路径，未验收前不开业务入口。

### 联合核对五个常驻 Pod

选自管数据服务时，从 [CPU 试点计划](../../scripts/dev/plan_cpu_checks.py) 导出带实际控制卷、资源预算和
API 地址的 `workstation.values` JSON。将占位仓库替换为本站核对过的引用，保持镜像绑定和摘要一致。
仅提交引用名称，不给检查器传 Secret 内容。以同一份 values 离线渲染应用，
数据面按步骤保存三份清单，分别对原文件计算摘要。每次用相应清单、摘要和阶段参数核对。

| `--phase` | 两个数据服务各自的期望副本 | PostgreSQL 文件和环境 |
| --- | ---: | --- |
| `prepare` | 0 | 空卷初始模板，含完整初始化引用 |
| `initialize` | 1 | 仅首次建库，保持初始化卷、挂载及两项环境变量 |
| `running` | 1 | 撤下 `bootstrap` 卷与挂载、`POSTGRES_PASSWORD_FILE`、`POSTGRES_INITDB_ARGS`，保留 `PGDATA` |

示例中 `sim-platform/postgres`、`sim-platform/seaweedfs` 是正式库的仓库名。
[离线暂存](../guides/release-images.md)返回的是 `sim-platform-build/<role>@sha256:…` 在本站的完整拉取引用。
只改示例的主机名无法把候选放到正式库。隔离空站若使用经批准的候选，须从暂存读回取得两条完整引用，
分别替换 StatefulSet 的 `image`，并保留这两项引用到试点结束。正式切换前按发布流程复核正式库、更新模板和替换 Pod。

从独立的私库读回记录生成本站 JSON 对象，两个键为 `postgres`、`seaweedfs`，值均为带仓库地址和平台摘要的完整引用。
核对命令可追加 `--data-images "$DATA_IMAGES" "$DATA_IMAGES_SHA256"`，逐字匹配两条引用并保留清单摘要。
采用候选库或自定义镜像路径时必须提供。省略仅核对示例中的仓库名和固定摘要，不验证本站仓库地址与库存。
两种情况均保留原上游索引和平台摘要检查。节点实际拉取和断网重启需在现场另验。

三个阶段均核对 TLS 文件投影、启动参数与不可变的 HBA 规则。清单采用 `OnDelete`，
更新模板后仍须在隔离试点核对实际 Pod 已替换、初始化引用已撤下、原数据可读。
下面以运行态为例。

```bash
python -m scripts.dev.check_workstation_pilot --phase running \
  --values "$SITE_VALUES_JSON" "$VALUES_SHA256" \
  --rendered "$APP_RENDERED" "$APP_SHA256" --data "$DATA_RENDERED" "$DATA_SHA256"
```

默认 release 为 `sim-local`，应用命名空间为 `sim-local-system`。变更时同时指定 `--release`、`--namespace`。
[核对工具](../../scripts/dev/check_workstation_pilot.py)检查服务选择器、端口、回调地址、八条预期连接的双向策略，
并逐项解析导入、检查、预览和下载的处理器。探针应直接访问 Pod 的 HTTP 或 TCP 端口，
API 请求带单个 `Host: localhost`。Web 回调配置须在预期目录读取 `tls.crt` 和 `tls.key`。
这里只核对引用和文件投影，不打开凭据。三个阶段都要核对实际启动参数、编排器数据根、数据服务镜像、
可写卷、CA 和凭据文件投射。站点可改卷名和密钥引用，SeaweedFS 的试点参数按独立清单固定。
五个 Pod 均对照有效用户、组和卷组。应用使用 Chart 生效值，数据服务使用各自的模板身份。
检查器核对服务账户、API 登录令牌和服务凭据的引用及挂载路径、探针监听地址、Web 启动参数和代理挂载。
首个 `worker-data` 任务使用镜像 PATH 或 `/app/.venv/bin/` 中的 `python`、`python3` 或 `python3.10`。
输入暂存沿用该执行镜像，也可显式使用同批的 `control`。核对失败时修正来源并重新渲染。
无本机虚拟环境时可用[离线构件库入口](../guides/release-images.md#不使用工程虚拟环境的候选检查)运行上述检查。
检查聚焦本试点模板，不评估其他策略叠加，也不确认独立物理卷、凭据值、证书有效性、镜像可拉取或实际连通。
准备和首次初始化期间的应用清单仅供核对。先完成数据服务的重启与持久化测试，再开放控制面。

#### 预留三个本机卷并核对绑定

空库试点在上面同一条命令中加 `--volume-layout "$EMPTY_STORAGE_JSON" "$LAYOUT_SHA256"`。
在[容量计划](#磁盘持久化和容量门槛)已通过的私有 JSON 顶层增加 `local_pilot`。示例值仅用于离线渲染。

```json
{
  "local_pilot": {
    "root": "/srv/sim-local/pilot",
    "hostname": "example-node",
    "storage_class": "pilot-local"
  }
}
```

`root` 是已核实的主盘下的独立新目录。按节点的 `kubernetes.io/hostname` 标签填写 `hostname`。
输出 `local_volumes.manifest` 是待核对的 Kubernetes List，仅保存在本站。
工具从实际渲染读出三份 PVC 名称和命名空间，按 `growth` 中 `controller`、`postgres`、
`objects` 的预算逐一生成独立子目录、同名卷区对应的 PV 和 PVC。使用独立静态存储类、
单节点亲和、`ReadWriteOnce` 和 `Retain`，两个方向同时指定绑定。修改类名、节点或目录都需重审。
预绑定时不能依靠调度器代为检查节点可用性。
[本地卷存储类](https://kubernetes.io/docs/concepts/storage/storage-classes/#local) ·
[指定和预留持久卷](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#reserving-a-persistentvolume)

- 操作前分别核对真实目录、挂载标识、属主、配额和空卷状态。目录应互不包含，不能通过符号链接或绑定挂载指向同一位置。
  在目标节点按相应写入用户用[挂载检查](../../scripts/dev/check_workstation_disk.py)逐一读回。生成清单不创建目录、不访问集群。
- 三组绑定完成后，将唯一的 StorageClass、三个 PV、三个 PVC 保存为一份 v1 List 或七份文档组成的 YAML，
  加 `--bound-volumes "$BOUND_VOLUMES" "$BOUND_SHA256"`。核对两侧绑定、UID、路径、容量、
  访问模式、节点和保留策略，记录 `local_volumes.binding_sha256`。缺任一绑定均不能签发该摘要。
- 重启、首次正式升级和回退演练后，用新采样重复运行并加 `--expected-binding-sha256 "$FIRST_BINDING"`。
  只变资源版本不影响摘要。同名重建、换目录或换设备需核查恢复来源。通过后仍须读回库表、对象历史版本和控制卷文件。
  省略卷参数只验证原先的工作负载和网络模板。

## 计算预算与单卡能力

以下是首轮**试配值**。以 `kubectl describe node` 的 Allocatable、已请求量及实际峰值校准，CPU 数以 Kubernetes CPU 为单位。容量变化只改站点配置和已验证的 profile。

| 层级 | 建议起步预算 | 核对方法 |
| --- | --- | --- |
| 宿主和 Kubernetes 守护进程 | 合计预留 4 CPU、12 GiB RAM，例如 system-reserved 3 CPU / 8 GiB，kube-reserved 1 CPU / 4 GiB | 对照启动后的 Allocatable。节点驱逐余量、桌面及活跃开发负载另行观察 |
| 应用常驻 | Web、API、编排器总计 2.1 CPU、2,176 MiB 内存、8,224 MiB 临时存储 | 首批在作业排空后升级，核算新旧 Pod 并存。将来增加副本时重算峰值及存储访问模式 |
| 数据服务及系统插件 | PostgreSQL、SeaweedFS 起步各请求 2 CPU / 4 GiB，另计 DNS、设备插件、监测及实测工作集 | 测导入、冷读模型和备份时的 RSS、数据库连接数、I/O 延迟，再定各自 limits |
| 作业命名空间 | CPU 数据任务每次 2 CPU、4 GiB 内存、8 GiB 临时盘。限制同时一个作业，两种 GPU 配额均为零 | 第二批加入资源检查和专用导出，后者需要 2 CPU、8 GiB 内存、16 GiB 临时盘。按最大任务重算配额，继续串行 |

worker 的 CPU、RAM、ephemeral-storage 均设置相等的 requests 和 limits。v2 profile 指定不可抢占的批处理 PriorityClass（`preemptionPolicy: Never`）、工作账号、镜像、handler、超时及必要的 RuntimeClass。批处理 CPU、内存和 Pod 数可以用 `workerQuota`。整卡用 `namespaceQuota["requests.nvidia.com/gpu"]`，临时存储用命名空间级 requests/limits 配额。临时 PVC 的容量、数量另计。用 `configure_cluster_pools` 先输出 CPU/GPU 池计算结果，检查最大 profile 后才给专属数据库使用 `--apply-to`。传给工具的 reserve 从 **Allocatable** 中扣除，计入常驻、升级和开发余量，避免重复扣除 kubelet 已预留资源。[配额模板](../../config/kubernetes/chart/templates/quota.yaml) · [池容量核算](../../scripts/dev/configure_cluster_pools.py)

首批试点用[空库 CPU values 模板](../../config/kubernetes/workstation-cpu.example.json)，
从[已核对的三个镜像生成草案](../guides/release-images.md#评审空站的首批三个镜像)。
使用 `sim-local-batch`、`execution.sim-platform.io/pool=local`、Linux amd64 节点。
仅配置数据导入、检查、预览和下载。12 CPU 和 48 GiB 是批处理配额上限，
实际用量由 profile 和资源池限制。作业命名空间最多一个非终态 Pod。
数据导出阶段把两项临时盘配额调至 16 GiB。启用独占 GPU 任务前先在隔离命名空间验收设备，
复核每个任务的 CPU、内存和临时盘上限，再按集群资源设置整卡配额和调度池。

| 业务组合 | 仿真 / 策略的 GPU 需求 | 本机处置及通过条件 |
| --- | --- | --- |
| CPU 数据任务 | 0 | 首批从已有文件导入、查询、预览和下载，按[离线试点](../guides/kubernetes-execution.md)关闭联网采集。第二批增加专用导出及能力检查，使用真实读取器重开 HDF5、LeRobot 和对应轨迹。CPU 回放和原生场景检查分别验收 |
| LIBERO＋π0.5 | CPU Mesa / 1 卡 | 首个 GPU 试点候选。旧站起点是仿真 2 CPU / 4 GiB / 5 GiB 临时盘，推理 4 CPU / 24 GiB / 27 GiB，合计 6 CPU / 28 GiB / 32 GiB。新节点须重做目标镜像前向、llvmpipe 双相机、真实回合、录像和取消。[成对任务回执](../validation/single-node-paired-libero-20261128.md) |
| ManiSkill 的已登记 PPO、兼容 RGB 策略 | 1 卡 / CPU | 若材料先齐可先验本组。先取 LiftPegUpright 的一种固定控制模式。旧站示例为仿真 4 CPU / 12 GiB，策略 1 CPU / 2 GiB。逐步核对动作和原生得分，RGB 另验真图像。[PPO 回执](../validation/single-node-maniskill-peg-joint-20261129.md) |
| LIBERO-10＋OFT、GR00T | CPU Mesa / 1 卡 | 每个模型独立登记、校验适配器、权重和实际峰值。GR00T 模型最低值 16,384 MiB。本机 24,564 MiB 整卡已有 GR00T 前向和抽样任务证据，正式镜像、完整协议及站点资格另验。[历史资格与分配](../validation/single-node-deployment-gaps-20261129.md) |
| RoboTwin＋π0.5、RoboCasa＋专用 π0.5、RoboDojo＋π0.5、SimplerEnv＋Octo | 仿真和推理各占一个容器，同一 Pod | 独占配置要求同一节点两张合格整卡。专用单卡节点可选[同任务分时](../guides/kubernetes-execution.md#同一任务的两个容器共用一张-gpu)，按两侧显存和预留量逐组合验收。本机尚未开放 GPU 业务派发。[双卡实跑](../validation/single-node-formal-evaluations-20261130.md) · [Octo 实跑](../validation/single-node-simpler-octo-20261129.md) |
| 合成、交互采集、自建场景、外部模型 | 按具体 provider、机器人、渲染器和权重 | 逐条开放已验路由。单卡专家生成与同一基准的双卡评测各自核算。键鼠采集须验证同 Pod 会话、断连、取消、保存和回放。站内训练已退役，保留数据导出 |

**独占整卡池。** 驱动与 Toolkit 先沿用实测版本。使 K3s 的 systemd 服务能发现 NVIDIA runtime，核对生成的 containerd 配置、`RuntimeClass/nvidia`、NVIDIA Device Plugin 和 GPU Feature Discovery（含其节点标签依赖）。从真实节点读取 product、memory、count、replicas 及 sharing 标签，核对 capacity/allocatable 均为 1 后再标记 `execution.sim-platform.io/gpu-sharing=exclusive`。GPU 容器显式请求 `nvidia.com/gpu: 1` 并核对唯一可见 UUID。CPU 同伴和初始化容器验证看不到 CUDA 设备。该池关闭 time-slicing、MPS、MIG。容量按单个就绪节点上可分配的整卡计算。若池中只有双卡任务，每个节点只计入能凑成整对的卡。启动时再次核对 Pod 实际绑定的节点，不能用其他节点的空余量替代。未登记动态资源分配（DRA）的任务也不接受 Pod 或容器额外提出的设备声明。宿主与 K3s 各自准入，维护窗口关闭旧实例的 GPU 派发、检查宿主 GPU 计算进程，两侧轮流取得所有权。[平台整卡核验](../../local_platform/cluster_execution/configuration.py) · [K3s 运行时配置](https://docs.k3s.io/advanced) · [NVIDIA 设备插件](https://github.com/NVIDIA/k8s-device-plugin)

### 单卡双容器分时预检

对两侧都要 GPU 的组合，站点可先在独立验收节点试验 [NVIDIA Time-Slicing](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-sharing.html)。业务执行器已支持显式的 `paired-time-slicing` 配置，现有独占配置和 CPU 试点均保持原样。首次试验选单物理卡节点，设置专用标签 `execution.sim-platform.io/gpu-sharing=paired-time-slicing`。插件 v1 只配 `sharing.timeSlicing`，`renameByDefault` 与 `failRequestsGreaterThanOne` 均为 `true`，仅对 `nvidia.com/gpu` 配置两个副本。核验 GFD 标签和唯一扩展资源 `nvidia.com/gpu.shared`，同一 Pod 的两个业务容器各占一份。只有一侧要 GPU 或只有一个容器的任务沿用独占池。同一节点切换前先排空并确认物理设备已释放。

以下命令只读三个本地 JSON 文件，分别为单个 Node 快照、设备插件配置和现有独占双 GPU 的单份 v2 profile。预留量取实测桌面、驱动和峰值余量之和，单位 MiB。

```bash
"$SITE_PY" -m scripts.dev.check_gpu_pair --node "$NODE_JSON" --plugin "$PLUGIN_JSON" \
  --profile "$PAIR_JSON" --reserve-vram-mib "$GPU_RESERVE_MIB"
```

预检核对单节点 Allocatable 总量、型号、整卡与副本数量、两侧显存之和及余量。只适用于简单节点选择器，输出始终为 `admission: false`。分时不隔离显存和故障。预检不会改动现有 profile、集群、数据库或验收资格。

**从试验转为业务前**，按以下顺序核对。

1. 暂停新提交并排空旧任务，等待两侧进程退出，确认挂载、物理卡和账本均已回收。旧版只识别整卡时，先保持独占配置升级控制面。
   用同一版维护工具和控制镜像备份、演练恢复及迁移业务库。业务迁移须完成到 038，worker 也要识别新字段。
   跨数据库版本回退需恢复匹配的库和发布记录，单独回退镜像可能无法启动。
2. 保持 GPU 派发暂停，在独立验收范围检查插件、现场隔离和负例。证明别的命名空间、其他控制器和宿主任务无法占用该卡。
   一台单卡机器每次只启用一种模式。切换需先排空、重新配置插件并检查标签和设备。多节点可将两种池分别放在不同节点。
3. 确认两侧请求和实际资源，复核新配置摘要和模型资格。校准时把单卡配对节点计为一个物理名额，命名空间与适用的优先级配额均需容纳两份共享资源。
   验证第一次启动、争抢、单侧失败、两侧退出、取消后交接和控制器重启。未通过则保持暂停，不更改任务精度或评分规则。

要核对隔离试验的[资源配额](https://kubernetes.io/docs/concepts/policy/resource-quotas/)，同时追加
`--trial-values "$TRIAL_VALUES_JSON" --priority-class "$PRIORITY_JSON" --protect-namespace "$CONTROL_NS" --protect-namespace "$WORKER_NS"`。重复最后一项，列全已有站点的命名空间。
提供试验的 Chart 值和[非抢占优先级](https://kubernetes.io/docs/concepts/scheduling-eviction/pod-priority-preemption/)。
要求同名的 `workloadNamespace` 与 `clusterConfiguration.namespace`，检查 `workerQuota`、
`namespaceQuota` 及选用的临时输入卷。一个 Pod 的两侧合占两份共享配额，整卡配额为零。
试验命名空间本身还须设置 `pods` 或 `count/pods`，有效上限为 1。前者限制非终态 Pod，
后者还计入保留对象。仅按优先级限制无法排除其他 Pod。`trial_quota.state` 只判断静态配额。

可选传入 `--pod-inventory "$POD_LIST_JSON"` 检查其他 Pod 的设备声明。由有权查看全命名空间
的运维身份取得同一集群的全量 v1 PodList（`GET /api/v1/pods`），保留资源版本，禁止过滤。
需要分页时先合并同一快照的全部分页。Node 需要有名称。快照可能含环境变量与内部配置，
应在本地受限目录短暂保管。占用部分仅输出汇总和列表资源版本。

`occupancy.bound_blockers` 包括分配到该节点仍在申请 GPU、正在删除或退出证据不全的 Pod。
含初始化容器、额外容器、资源变更和未解析的设备声明。未分配节点的潜在竞争者另列为
`unassigned`。只有默认调度器、明确限定其他独占池且无混杂设备请求的未绑定整卡 Pending Pod
另计入 `pending_exclusive_pool`，仍占命名空间对象名额。没有清单时显示 `not-checked`。工具会拒绝明确未完的分页和重复身份，但无法
证明采集者的查询范围或快照仍然有效。零占用也不证明宿主进程、驱动或实际设备空闲。

`request_headroom` 将快照内同节点已绑定且尚未确认结束的 Pod 请求从可分配量扣除，
再预留一个双容器 Pod。分别检查 [Pod 个数](https://kubernetes.io/docs/reference/config-api/kubelet-config.v1beta1/)、
CPU、内存和临时盘。含无 GPU 的 Pod、启动阶段峰值、常驻初始化容器和 Pod 开销。
同时提供试验配置时会检查试验命名空间中尚未退出的 Pod 和剩余对象名额。
`blocked` 表示已知不满足，`unknown` 表示缺清单、资源调整中或有未核实的开销等，
`fits-snapshot-requests` 仅表示上述快照内的请求能放下。请在尝试调度之前采集，避免重复计入试验本身。
未核实实时配额使用量、未绑定请求的最终落点、实际主机可用容量或设备分配。
参见 [Kubernetes API 列表分页](https://kubernetes.io/docs/reference/using-api/api-concepts/#retrieving-large-results-sets-in-chunks)
和 [Pod 状态字段](https://kubernetes.io/docs/reference/kubernetes-api/core/pod-v1/)。

#### 离线复核设备插件

只在自管、人工核对 GPU 标签的节点使用这组示例。已有设备插件的集群先核对现役配置，避免重复注册。
本机使用 [NVIDIA 官方 Chart 0.20.2](https://github.com/NVIDIA/k8s-device-plugin/tree/v0.20.2/deployments/helm/nvidia-device-plugin)，
[索引](https://nvidia.github.io/k8s-device-plugin/index.yaml)中的包摘要为
`55d4644eee1e3bacc9ec75ce7fa7032b6c23cc38a6babfdc9f09d175efc98526`。
先核对本地包 `PLUGIN_CHART`。本机 linux/amd64 可从[离线材料](#1-准备节点与站点材料)中取得
`selection.device_image`，用 `repository@manifest` 拼成 `PLUGIN_IMAGE`。使用私库时先核对读回的子清单摘要，
其他架构按本站清单单独确定。模板检查不拉取镜像，也不证明签名或现场可用性。

[规划工具](../../scripts/dev/plan_gpu_plugin.py)每次只指定一种模式。选 `exclusive` 或 `paired-time-slicing`，
分别输出到新的私有目录。运行时类默认 `nvidia`，可用 `--runtime-class` 显式指定。
下面只检查合成值与本地渲染结果。使用独立的 kubeconfig 和 Helm 目录，`KUBE_VERSION` 取目标 Kubernetes 版本。

```bash
tool=(python3 -I -S -B scripts/dev/run_candidate_tool.py --tools "$CATALOG" "$CATALOG_SHA256" plan_gpu_plugin)
"${tool[@]}" --mode "$MODE" --config-only > "$OUT/plugin.json"
"${tool[@]}" --mode "$MODE" --image "$PLUGIN_IMAGE" > "$OUT/values.json"
helm lint "$PLUGIN_CHART" -n gpu-checks -f "$OUT/values.json" --kube-version "$KUBE_VERSION"
helm template gpu-review "$PLUGIN_CHART" -n gpu-checks -f "$OUT/values.json" \
  --kube-version "$KUBE_VERSION" > "$OUT/plugin.yaml"
sha256sum "$OUT/plugin.yaml"
"${tool[@]}" --mode "$MODE" --image "$PLUGIN_IMAGE" --rendered "$OUT/plugin.yaml" "$RENDER_SHA256"
```

最后一步使用独立保存的渲染摘要。它核对配置选择、镜像、运行时、节点读取规则与关键容器参数。
分时模式的 `plugin.json` 可交给上节的 `--plugin`。以下事项仍需在站点处理。

- `nvidia.com/device-plugin.config` 用于选定插件模式。未启用自动发现时，须独立验证物理卡与
  Chart 的节点亲和条件，例如 `nvidia.com/gpu.present=true`。应用的
  `execution.sim-platform.io/gpu-sharing` 单独登记，等实际节点标签、资源和设备分配核验通过再允许调度。
- 仅写 ConfigMap 时，官方模板可能给主插件和配置容器额外能力。示例还在 Chart 层指定
  `migStrategy=none` 和 `deviceListStrategy=envvar`。本机渲染的这两处均未请求 `SYS_ADMIN`。
- 该版[另生成 MPS DaemonSet](https://github.com/NVIDIA/k8s-device-plugin/blob/v0.20.2/deployments/helm/nvidia-device-plugin/templates/daemonset-mps-control-daemon.yml)，
  其中两个容器要求特权，使用宿主 PID 空间。核对报告中的 `mps`、节点选择条件与实际节点，
  确认目标池没有 `nvidia.com/mps.capable=true` 或运行中的 MPS 工作负载。未经权限审核不得应用整份模板。
  本检查不改标签、不授予权限、不评估集群其他工作负载。自动发现及已有插件的配置另行核对。

#### 从六份离线证据生成双容器探针

用[探针工具](../../scripts/dev/plan_gpu_probe.py)先核对设备和资源申请。六份原件各用一个绝对路径和一个
独立保存的文件 SHA-256。追加所有受保护的站点命名空间，试验区必须单独准备。

若原 profile 明确指定 `runtimeClassName`，另给预检、草案和读回命令都追加
`--runtime-class "$RUNTIME_CLASS_JSON" "$RUNTIME_CLASS_SHA"`。仅接受同名、有 UID 和
资源版本、未删除的 `node.k8s.io/v1` RuntimeClass，且没有额外调度规则或开销。
缺少该证据时不能估算可用余量。Job 保留已声明的运行时和容忍度。
读回复核模板与实际 Pod 的放置约束，允许默认的 300 秒未就绪及失联容忍度。
静态记录不能证明节点已正确安装指定的运行时或已经获得设备。

草案和只读记录检查可以从源码根目录用系统 Python 3.10 的 `python3 -BES -m` 运行。
`plan_gpu_probe`、`audit_gpu_probe`、`project_gpu_pair`、`audit_gpu_pair` 和 `audit_gpu_handoff`
不要求宿主保留项目虚拟环境。它们读取已固定的本地文件，不连接集群。
采集真实记录和启动工作负载仍须使用已配置的客户端。

```bash
"$SITE_PY" -m scripts.dev.plan_gpu_probe \
  --node "$NODE_JSON" "$NODE_SHA" --plugin "$PLUGIN_JSON" "$PLUGIN_SHA" \
  --profile "$PAIR_JSON" "$PAIR_SHA" --pod-inventory "$POD_LIST_JSON" "$POD_LIST_SHA" \
  --trial-values "$TRIAL_VALUES_JSON" "$TRIAL_VALUES_SHA" --priority-class "$PRIORITY_JSON" "$PRIORITY_SHA" \
  --reserve-vram-mib "$GPU_RESERVE_MIB" --protect-namespace sim-local-system \
  --protect-namespace sim-local-data --protect-namespace sim-local-jobs --protect-namespace sim-local-qual
```

只在静态配额和请求快照同时满足时输出 `job` 草案。没有提交权限或设备预留效果。
实际运行前复核节点 UID、镜像预载、调度器、`podReplacementPolicy: Failed` 支持、
试验区网络和跨任务互斥。两侧各请求一个共享设备，禁用服务令牌和镜像拉取。
在同一 Pod 通过临时卷交换设备 UUID、Pod UID、profile 摘要和阶段。两侧同时持有 CUDA 上下文，
各读回不同的字节后退出。保存两侧的终止记录、宿主机设备与进程采样、退出和回收时间。
这里不使用业务请求、模型、回调或终结器，不能用探针证据代替下方完整业务检查。
已有[本机 Docker 对照](../validation/local-workstation-audit-20261220.md#单卡双容器的本机驱动检查)。

用[探针读回工具](../../scripts/dev/audit_gpu_probe.py)复核试验。上面的命令保留全部参数，只把模块名
换成 `scripts.dev.audit_gpu_probe`，追加 `--records "$PROBE_RECORDS_JSON" "$PROBE_RECORDS_SHA"`。
记录文件使用绝对路径和独立保存的原件 SHA-256，包含下列字段。

- `schema` 为 `sim-platform-gpu-probe-records.v1`。从独立核验的现场记录填入 `node_uid`、`job_uid`、
  `pod_uid` 和物理卡完整 `gpu_uuid`。`cancelled` 仅在前台取消试验中为 true。
- `active` 和 `finished` 各含当时的 `node`、`job`、`pods` 对象。两侧同时运行时采先一组，
  两侧都退出且对象尚在时采后一组。正常完成要保留两条终止消息，取消要保留前台删除证据。
- `drained` 含清理后的 `node`、`pods`。四次列表（含试验前）均用不同版本的全命名空间 PodList，
  不按试验标签过滤。原件留在受限目录，报告仅列摘要和核对结果。

退出码 0 表示所选场景的观察吻合。检查 `cancelled`、`byte_roundtrip_reported`、`exit_codes`、
`device_windows`、`original_pod_absent`，区分取消、双侧字节读回和对象移除。退出码 1 表示证据缺失
或相互矛盾，2 表示输入或绑定无法校验。快照不能证明来源、连续互斥、网络隔离、真实显存释放或可再次分配。
运行时镜像标识只核对两次采集间的一致性。试验值含 `clusterConfiguration.profiles` 时必须唯一匹配原 profile。

单独读 `business_projection`。工具在内存里用冻结的业务 profile 生成普通 S3 Pod 模板，
核对初始化零 GPU、业务双侧各一整卡和探针双侧各一个共享单元，检查镜像及 CPU、内存、临时盘申请。
探针只做小额分配，按两侧启动时较小的可用显存与型号预算取低值，扣除一次两侧总需求和预留量，
得到 `margin_after_reserve_mib`。负数记为 `insufficient`。取消、失败或证据不全记为
`unknown`。即使 `observed_state` 为 `fits-at-sampling`，仍须验证实际模型加载和仿真峰值。
同一张卡的两份读数不能相加。业务首次授权时，控制面同样按较小的空闲读数核对合计预算和一次预留，不能用探针记录代替业务启动证据。已有独占配置的摘要保持原样。

不同任务不在同一张卡上分时。多卡集群先沿用整卡池，把同一双卡 Pod 放在有足够设备的节点。
保留 [Kubernetes DRA](https://kubernetes.io/docs/concepts/scheduling-eviction/dynamic-resource-allocation/)
和 [NVIDIA GPU 驱动适配](https://github.com/kubernetes-sigs/dra-driver-nvidia-gpu)的独立试验。
在本机 RTX 4090 验证同一任务两侧共享、不同任务互斥、取消回收和协议支持后才考虑切换。不要在同一设备上同时开放两种分配方式。

#### 将真实请求同试验记录核对

准备带业务输入的双容器试验时，保留探针的六份原件、余量、受保护命名空间和可选 RuntimeClass 参数，
将模块换为 [scripts.dev.project_gpu_pair](../../scripts/dev/project_gpu_pair.py)。只在独立试验区已有完整 S3 配置、
空闲节点快照和冻结请求时使用。仅支持 `service.native` 和 `service.native_preflight`。模型资格仍须单独核对。
附加参数均使用绝对路径和预先保存的 SHA-256。程序按冻结的 GPU 配置选择核对方式。

1. 传入 `--envelope FILE SHA256` 和重复的 `--revision FILE SHA256`。分别提供冻结的执行请求、
   输入包、模型及源资产引用对应的 `ArtifactStore.resolve` 结果。每个引用一次。程序重算请求摘要，
   在内存渲染 Job。整卡请求仅作试验投影，将两侧各一份设备改为共享资源，按探针限定节点。
   对已冻结的 `paired-time-slicing` 请求，直接核对原 Job，保留原始资源和节点选择条件。
   使用迁移 036 后的校准池时，加 `--calibration FILE SHA256`，提供这次领取所用的原始
   `configure_cluster_pools` 报告。迁移 037 后需[重新校准节点名额](../guides/kubernetes-execution.md)，
   每次领取时固定一台主机。投影按实际领取节点核对其配对名额及三阶段身份和资源。
   旧报告不含 `gpu_node_slots` 时按原候选集合回放，不给旧记录追加分配证明。
   整卡投影不接受这项参数。旧的无绑定记录仍可单独核对。
   站点必须匹配该配置的设备池、两份副本和预留显存。初始化容器不分配 GPU。
   单侧用卡和多卡独占沿用原方案。单独保留输出的 `projection_sha256`。
2. 复核时保留全部原参数，追加 `--projection-sha256 SHA256 --records FILE SHA256`。
   记录含下节的 `witness` 对象、布尔值 `cancelled`、运行及结束时的 `active`、`finished`（各含
   `node`、`job`、`pods`），以及前台清理后的 `drained`（含 `node`、`pods`）。四次 PodList
   需完整且版本不同。实际 Job 和 Pod 均要匹配原先的请求、启动命令、挂载和资源，即便两组观察彼此相符。

原生共享请求的见证记录使用 `shared_profile_sha256`。核对启动时，`startup.required_free_mib` 包括两侧需求和一次站点预留，
`minimum_observed_mib` 取两侧读数的较小值。`margin_after_reserve_mib` 为两者之差。余量为负时结果为 `blocked`，
退出码 1，原件不完整或无效时退出码 2。整卡投影不提供原生共享启动通过的证据。

命令只给摘要和比较结果。试验失败或取消也可能得到 `matches-frozen-request`，需另看终态与退出码。
未读真实对象载荷，未证明硬件已释放，无权放行下一任务。没有完整原件时可按下节排查单项差异。

#### 同卡接手与运行中取消

使用校准池的三轮共享任务须在交接输入的 `site.calibration` 中共同引用同一份
`[文件路径, SHA256]`，与各轮投影一致。校准在中途发生变化时，按新基线重新取证。

用 [三轮记录核对工具](../../scripts/dev/audit_gpu_handoff.py) 检查同一物理 UUID 上的一次正常退出、一次运行中取消、
再一次正常退出。前轮清理后的完整 Node、PodList 作为后轮起点，三份请求和尝试必须彼此独立，且都来自整卡投影或都来自原生共享请求。任一轮共享启动显存不足均会阻止通过。
另存第二轮的取消请求，绑定尝试、请求摘要、Job 和 Pod，时间须在两侧同时运行期间。原件清单格式见 `--help`。

```bash
"$SITE_PY" -m scripts.dev.audit_gpu_handoff --handoff "$HANDOFF_JSON" "$HANDOFF_SHA256"
```

程序重验每轮请求、镜像、退出与清理记录，并交叉检查十份 PodList 中出现过的同卡竞争。
`matches-observations` 只说明快照一致。仍须独立验证连续互斥、实际设备释放、取消后未发布和原生结果。

### 复核隔离试验的双容器记录

[试验读回](../../scripts/dev/audit_gpu_pair.py)仅供独立试验。不同任务保持物理卡互斥，试验数据不能登记为业务资格。
在试验两侧均运行时和结束后各保留一次同节点 Node JSON 与完整的全命名空间 PodList。
沿用前述插件、原 profile 和预算。另在只读受限目录准备一份脱敏 JSON 对象：

- `node_uid`、`namespace`、`job_uid`、`pod_uid` 取自独立核验的试验记录。
  `exclusive_profile_sha256` 取自试验前冻结的 profile，`gpu_uuid` 是从该节点独立核实的物理卡完整 UUID。
- `evidence` 使用该 Pod 两端启动时采集的 `sim-platform-bootstrap.v1` 结构，主容器内嵌名为
  `simulator` 或 `policy` 的同伴证据。不复制请求令牌或凭据，也不从两端自报值倒推预期设备。
  核对记录来自同一站点、试验、Pod 与镜像。文件本身不能证明来源或采集时间。

```bash
"$SITE_PY" -m scripts.dev.audit_gpu_pair --node "$RUNNING_NODE" --plugin "$PLUGIN_JSON" \
  --profile "$PAIR_JSON" --reserve-vram-mib "$GPU_RESERVE_MIB" --witness "$TRIAL_WITNESS" \
  --active-pods "$RUNNING_PODS" --final-node "$END_NODE" --finished-pods "$END_PODS" \
  --active-job "$RUNNING_JOB" --finished-job "$END_JOB" \
  --expected-warmup-seconds "$FROZEN_WARMUP_SECONDS" \
  --trial-values "$TRIAL_VALUES_JSON" --priority-class "$PRIORITY_JSON" \
  --protect-namespace "$CONTROL_NS" --protect-namespace "$WORKER_NS"
```

工具核对每侧分时申请、声明镜像、cgroup 报告、启动时文件系统余量、CUDA 可见卡、显存总量以及同一对容器实例的
[运行及退出状态](https://kubernetes.io/docs/reference/kubernetes-api/core/pod-v1/)。保留失败时的退出码。
两次上报的运行时 `imageID` 分别比较，缺失记作不完整，仓库摘要仍需另查。节点结束后被封锁等情况单列，仍保留同一节点已确认的退出码。
正常完成须观察到原 Pod，排除正在删除、同一 Job 下多 Pod、清单未取全或退出不明的情况。

要复核回收，在上面的命令追加 `--drained-node "$DRAIN_NODE" --drained-pods "$DRAIN_PODS"`。
按顺序保留运行中、两侧退出、原 Pod 消失后的三组全命名空间清单。正常完成和失败查看 `drain`。
取消时另加 `--cancelled`，查看 `cancellation`，第二组需见 Job 的 `foregroundDeletion` 和正在删除的原 Pod。
第三组均须另取同节点状态，检查原 UID 消失、替代 Pod、其他设备请求及余量。空清单不能补齐退出证据。
资源版本用于识别重复采样，不能单独证明时间顺序。

要试算接续需求，追加 `--queue-at "$RFC3339_TIME" --queued-task "$TASK_JSON"`，按拟检查的顺序重复
`--queued-task`。使用回收时刻保存的 `GET /api/v2/tasks/{id}` 详情，任务快照仅留在站点。
`queue_projection` 按输入序号显示结果。三组记录一致且请求余量足够时，仅对首个与试验 profile 摘要相同、
仍在排队、旧尝试已回收且没有派发阻塞的任务计入一张物理卡和两份副本。重复快照只计一次。
试算不重排实际队列、不预留设备，仍须实测宿主设备释放和新任务分配。

- `trial_contract` 比较两次 Pod 的优先级、禁止抢占、分时选择器、初始化镜像、CPU 初始化预算、设备屏蔽、进程身份、请求卷和通信卷。
  依据两个时点中较高的命名空间对象数核对 `count/pods`，包括尚未回收的已退出 Pod。最后三项配额参数成组提供，
  每个应保护的命名空间都要列出。省略时仍可检查退出记录。
- `job_contract` 单独对照运行中和结束后的同一个 `batch/v1` Job。检查任务标识、模板、并发数、重试、期限及结束状态。
  快照可能含私有信息，只留在站点。缺证标为 `insufficient-evidence`，明确矛盾标为 `blocked`。
  从冻结的 profile 和站点配置独立生成同伴容器的命令和参数，逐次对照 Pod、Job 模板与两侧预热标志。
  `FROZEN_WARMUP_SECONDS` 取自试验前另存的请求，普通执行为 0，预热须等于该 profile 的
  `clusterConfiguration.evaluation_warmup_seconds` 配置值（1 至 3,600 秒）。两种模式都合法却无请求证据时按缺证处理。
  核对启动参数无法证明镜像内实际实现，后者另以镜像摘要、进程和业务输出验证。
- `device_windows` 比较同节点跨命名空间的已结束设备请求，按 UID 去重，计入初始化容器。明确重叠时保留冲突计数及原任务退出码，时间缺失、边界相等或重启导致证据不足时单列。即使两个样本都没发现重叠，期间被删除的 Pod 和宿主进程仍需连续的独立记录。

`min_free_minus_demand_mib` 取两个启动读数中的较低可用显存减去合计需求。读数不保证同时，
负值需排查启动时已有分配，非负也不能证明峰值安全。静态余量另算。
工具不核准准入或复用。仍需验证物理设备实际释放、宿主互斥、跨命名空间防护、渲染和峰值显存。

## 磁盘、持久化和容量门槛

输入库维护模型、Benchmark 资产、官方回放和生成输入四类不可变版本，按来源、相对路径、大小、摘要和可用范围建立引用。
同内容可共用一份只读原件，发布新版本时写入独立对象。北京时间 2026-12-20 封存的输入清单中，222,582 条映射约 305.29 GB，
去重后约 286.90 GB。这是冷副本规模，迁入版本桶或恢复新文件根时另计占用。
任务按锁定清单预取必需项。高频随机访问的权重和仿真资源优先放 NVMe，顺序回放按段加载，其余留机械盘。
首次写入时在私有临时路径核验并原子发布，复用须有匹配的不可变版本、长度和可信回执。可写副本失去可信性后重验。
容量不足时停止预取和新派发，按最近使用时间回收无读者、无在途引用且能从冷端恢复的副本。保留唯一原件、
现役和回退所需版本、冻结输入及恢复点。回收与冷读的正确性、并发占用和性能仍须在实际节点验收。

首批权威数据放 NVMe，机械盘保存独立恢复点。站点目录放在工程外，挂载按 UUID 校验。静态 local PV 用 `local.path` 和 `nodeAffinity` 绑定经过核对的目录与节点，业务卷设 `Retain`，StorageClass 使用 `WaitForFirstConsumer`。作业先用受预算约束的 `emptyDir`，需要独立大输入卷时另配能自动供应且回收策略为 `Delete` 的存储类并单算卷容量。目录和 PVC 声明容量都不能保证文件系统硬限额。[Kubernetes 本地卷](https://kubernetes.io/docs/concepts/storage/volumes/#local) · [执行卷合同](../guides/kubernetes-execution.md#资源与隔离)

| 介质 | 主要内容 | 恢复或清理单位 |
| --- | --- | --- |
| NVMe 系统卷 | K3s 的 etcd 与 containerd、kubelet、Pod 临时盘 | etcd 快照和 server token 异盘保存。首轮串行拉取，监测写延迟。计入解包、新旧镜像并存、日志、停止中的 Pod 和滞留卷 |
| NVMe 业务目录 | PostgreSQL 及 WAL、SeaweedFS 元数据和版本数据、编排器 `controllerDataClaim` 和可重建的预备输入各自分开 | 按同一冻结时刻联合恢复。API、编排器各用私有缓存。控制器恢复卷按路径展开全部历史工件，不能抵扣对象桶的占用 |
| 机械盘独立目录 | `sim-local/` 下的 `materials/`、`buildkit/`、`registry/`、`inputs/`、`backups/` 和 `restore-tests/` | 回收前核对现役、回退、其他消费者及恢复点引用。同盘恢复演练可检查读回，无法证明整盘丢失时能恢复 |

**首次恢复前**，从[容量示例](../../config/kubernetes/workstation-storage.example.json)复制站点私有配置。替换真实挂载点和 UUID。填写相对当前空闲空间的**新增预算**，已落盘的备份和材料不用重复扣减。单机 S3 试点需要完整的 Helm values JSON，独立作业命名空间使用临时盘，所有作业受 Pod 数或临时盘配额约束。先给试点单作业上限，按最大 profile 设置临时盘配额并用派发上限限制并发。

```bash
python -m scripts.dev.plan_workstation_storage --empty \
  --layout "$EMPTY_STORAGE_JSON" --values "$SITE_VALUES_JSON"

python -m scripts.dev.plan_workstation_storage --vault "$MIGRATION_VAULT" \
  --layout "$SITE_STORAGE_JSON" --values "$SITE_VALUES_JSON"
```

[预算工具](../../scripts/dev/plan_workstation_storage.py)验证快照清单摘要、文件标识和实际挂载，不重读载荷。控制卷按工件路径求和，S3 按所有文件摘要去重，联合备份估算包含控制卷去重工件、保留原版本号的对象副本和一份数据库预算。示例的 64 GiB 控制卷、48 GiB 对象桶与 16 GiB 节点新增量用于历史数据恢复试算。独立空库只做小样本时，控制卷和对象桶各试算 8 GiB，须在底层验证空间上限和对象服务卷预分配。要另核对实际目录上限、文件系统开销、版本增长、卷预分配、数据库导出、共享输入、解包与构建峰值。将预期增量写入对应分区，必要时在 `growth` 中添加独立项目。全量模型和官方源须另算。

空库布局先通过[磁盘登记](#空库磁盘登记与读回)所用的同一套配置检查。
`growth.data-service-margin` 必须位于节点临时盘，至少覆盖两个数据服务 Pod 的临时盘上限之和
（当前示例合计 4 GiB，下表预算留 8 GiB）。模型、评测源和生成输入每个额外 PVC
各建一个 `growth` 项，填写 `volume`、`budget` 和 `input_claim`。多个 profile 共用一个卷只计一次。
生成输入还须把同一项的 `read_claim` 设为 `generationPublicationReadClaim`，
由现场核实两侧视图确实对应同一份内容。表中未包含这些可选卷。

比较常驻、作业、排空后滚动升级和作业与升级重叠四种状态。按一次升级中所有旧副本仍在退出、所有新副本已启动估算。试算假定升级串行，已结束作业的残留、系统组件和数据服务临时写入另计入节点预算。相同文件系统只登记一次。已低于停接线的盘仍报告各阶段缺口，正式挂载检查继续拒绝接单。备份与权威数据共用物理盘、任一分区低于估算下限或峰值侵入告警线时返回 1，参数和挂载核验失败返回 2。通过只代表当前假设下的静态预算，不授予派发资格或更改生产水位。

空库试点的 `SITE_VALUES_JSON` 取[指定独立控制卷后的试点草案](../guides/release-images.md#评审空站的首批三个镜像)中的 `workstation.values`。确认只有编排器挂载该卷的 `platform` 子目录。
选择对应场景执行一条命令。`--empty` 完全跳过业务快照，仍扣除站点布局里的卷和备份预算。
按卷查看 `required_free_to_warning_bytes` 和 `shortfall_to_warning_bytes`，前者为每个场景的总空闲要求，后者为当前缺口。
`within_budget_if_drained` 要求作业与升级分开时各自达到告警余量，分区容量和备份隔离也须通过。
升级前须看到旧作业已退出并清回暂存空间。总判定 `within_budget` 与退出码仍按重叠峰值计算。

本站按 400 GiB 告警余量、16 GiB 节点新增、8 GiB 数据库、8 GiB 数据服务临时盘与误差
（`growth.data-service-margin`）、上述两套卷预算试算。三种应用各一份。下表按系统盘空闲 GiB 向上取整。

| 独占场景 | 先排空再升级 | 作业与升级重叠 |
| --- | ---: | ---: |
| 空库数据任务 | 465 | 473 |
| 空库加导出和资源检查 | 473 | 481 |
| 历史恢复后数据任务 | 561 | 569 |
| 历史恢复加导出和资源检查 | 569 | 577 |

若保留两套就要按实际新增量再算。调整上限前要检查实际镜像解包与卷增长。

NVMe 初始水位建议告警 400 GiB、停止 350 GiB，机械盘分别 1 TiB 和 512 GiB。停止线须高于实际 kubelet 驱逐线加在途任务剩余写入峰值。部署后用 [check_workstation_disk](../../scripts/dev/check_workstation_disk.py) 检查目录权限和实际水位。通过专用监测角色定期写入已登记的 `workstation_storage_guard`，验证心跳过期、挂错盘或低于停止线时停止新派发。控制副本默认 4 GiB 临时盘中仅 40% 给对象缓存，须测最大实际物化对象和并发读者。[存储守卫和缓存水位](../guides/kubernetes-execution.md#工作站持久盘和接单水位)

迁移 038 起，已登记的工作站在 PostgreSQL 重启后会暂停接单。即使旧心跳仍在有效期内，也要等监测角色重新核对挂载和可用容量并上报，再确认接单已恢复。时间晚于数据库当前时钟的观测同样不可用。此次变更保留原有记录，不为其他集群自动启用工作站水位。

### 空库磁盘登记与读回

首装使用同一批次的控制镜像、建表与访问工具、磁盘登记和容量工具。旧候选 `6db4aa22` 仅含业务迁移 030 且缺少登记入口，`9c369642` 的业务迁移到 032。两者都不能直接搭配当前容量工具。先核验首装批次和镜像内的维护入口，再登记卷。

双盘试点将节点临时盘、业务库、对象和控制卷放在同一文件系统，另设备份盘。
先用 [挂载检查](../guides/kubernetes-execution.md#工作站持久盘和接单水位) 核实目录、
两盘 UUID、独立物理盘和各自的水位。只在新试点完成业务建表、尚未激活时，
由维护者核对建库回执中的实例 UUID（`SELECT instance_id FROM sim_platform.domain_authority WHERE singleton`）
和评审过的布局文件 SHA-256。在控制镜像的维护进程里执行以下登记，凭据参数均为文件路径。

```bash
python -m local_platform.migration.workstation_guard --enroll-empty \
  --credential-file "$MIGRATION_DSN" --instance "$PILOT_INSTANCE" \
  --layout "$EMPTY_STORAGE_JSON" "$LAYOUT_SHA256" --heartbeat-seconds 60
```

[登记工具](../../local_platform/migration/workstation_guard.py) 要求无历史业务的 `EMPTY` 库，
只允许首次登记或完全相同的重复检查。回执应为关闭且无观测值。工具不变更授权、不激活库。
执行空库激活后，专用监测角色按短于超时的间隔（例如每 15 秒）用
`check_workstation_disk --report-to` 上报主盘实测结果。保持业务入口关闭，
去掉上述命令的 `--enroll-empty` 再运行一次，只读确认实例、登记参数、心跳与
`storage_admission_open=true`，单独记录 `below_warning`。缺少登记行时普通站点允许接单，
此项核查仍须失败。备份盘联合检查独立进行。正式数据导入、已有站点或多主盘布局另行规划，
不得用空库登记覆盖原有保护。

## 网络、身份和访问入口

1. 核对宿主所有路由表、VPN、Docker bridge、DNS 和端口。盘点时可见局域网 `192.168.0.0/24`、Docker `172.17.0.0/16` 及 `198.18.0.0/30` 路由。拟用 K3s 默认 Pod `10.42.0.0/16`、Service `10.43.0.0/16`，确认无重叠后随站点固定。首期关闭 Traefik 和 ServiceLB，业务 Service 均为 ClusterIP。6443 只向管理与集群所需来源放行。[K3s 网络要求](https://docs.k3s.io/installation/requirements) · [K3s 网络组件](https://docs.k3s.io/networking/networking-services)
2. 试点期间由管理员将 Web Service 转发到 `127.0.0.1:18080`，将 `sim-k3s.localhost` 在本机解析到 `127.0.0.1` 并加入 `allowedHosts`。浏览器打开 `http://sim-k3s.localhost:18080`，使用本站新生成的平台令牌登录。独立主机名隔离两套实例同名的 `sim_platform_session` Cookie，端口本身不能隔离 Cookie。日常使用时以 systemd 管理的回环反向代理承接固定地址，转发至经主机连通性验证的 Web ClusterIP，发布时重核 upstream。只有正式切换窗口才把原 8080 交给该入口。保留 Host、Cookie、流式响应、Range 和上传。从浏览器验证登录、录像拖动和大文件下载。[会话实现](../../local_platform/app/auth.py)
3. 节点从带 TLS 的私库按摘要拉取，通过 `registries.yaml` 配置本站 CA 和拉取身份，用 **K3s 的 CRI** 测试冷拉。对象服务为控制面和 worker 签发地址分别配置可达的 DNS、TLS SAN 与信任链。若浏览器直传或直下，另提供只接受授权访问的本机 HTTPS 对象入口，使 `signing_endpoint_url` 在浏览器可解析。代理保留签名要求的 Host、路径、查询和方法，测试 CORS 与 Range。对象管理端点留在私网。[K3s 私库配置](https://docs.k3s.io/installation/private-registry) · [版本化对象访问](../guides/local-development.md#隔离环境的版本化对象存储)
4. 配置 `callbackTLS.secretName`、工作命名空间的回调 CA、`allowedHosts` 和 `callback_url=https://sim-local-callbacks.sim-local-system.svc/internal/v1`。worker 连接 443，Web 回调端口 8443 只转内部 API。工作台的普通入口访问 `/internal/` 应返回 404。网络策略开放 DNS、按角色的 PG/S3、编排器到 Kubernetes API、worker 到回调及编排器到采集 Pod 的受控端口。按 CNI 实际转发后的端点和端口测试允许、拒绝两类流量。[回调及网络策略模板](../../config/kubernetes/chart/templates/network-policy.yaml)
5. API 和编排器访问同一个业务库和同一个项目桶，各自持有权限不同的数据库角色和 S3 凭据。离线迁移角色单独保管。Secret 键为数据库 `connection`、对象 `storage.json`、签名 `key`、平台令牌 `token`。仅编排器挂载签名密钥与其 ServiceAccount token，worker 通过限时授权访问本任务数据。签名密钥、证书、站点配置、K3s token 的恢复途径和轮换顺序须有受控副本。
6. 若开放给其他人，在 HTTPS 入口前部署 oauth2-proxy 和项目身份网关，准备独立身份库、回调域名、OIDC 客户端和以 issuer/subject 绑定的初始所有者。让业务请求始终经过项目网关，关闭能绕过网关的外部路径。用两份独立身份验证申请、批准、撤权、跨项目拒绝和审计，再开放相应来源地址。[项目注册与审批](../guides/kubernetes-execution.md#按项目开放注册和审批)

## 从空节点到第一个真实任务

### 1. 准备节点与站点材料

实施窗口记录 Git SHA、盘 UUID、可用字节、在途任务、GPU 计算进程、端口和路由。建立只供本站使用的 kubeconfig、CA、Secret 来源、站点配置及恢复目录。将 K3s 二进制、系统镜像、Helm、设备插件 Chart 和镜像的确切版本与校验和列入清单。原站用过 K3s `v1.37.2+k3s1` 和 Helm `v4.3.2`，可作为兼容性参照。实施时对所选受支持补丁和发布器使用的 Helm 参数做资格检查。[原站工具链记录](../validation/workstation-launch-20261126.md) · [K3s 安装要求](https://docs.k3s.io/installation/requirements)

在 Linux amd64 上可先用[工作站材料工具](../../scripts/dev/workstation_kit.py)打包，不加载工程虚拟环境。
从受信任提交运行。源库和接收目录用绝对路径，接收目录须为仓库和源库外的新目录。
先独立保存预览的 `selection_sha256` 和 `selection.tools_catalog_sha256`，用同一版本的锁验包。

```bash
kit=(python3 -B -S -m scripts.dev.workstation_kit --include-device-image)
"${kit[@]}" --store "$MATERIALS"
"${kit[@]}" --store "$MATERIALS" --selection-sha256 "$KIT_SHA256" \
  --destination "$NEW_KIT" --min-free-bytes "$RESERVE_BYTES"
"${kit[@]}" --store "$NEW_KIT/materials" --selection-sha256 "$KIT_SHA256" --verify
```

预览只检查路径和字节数，缺件退出 1。复制、验包按锁校验内容，另核对发行校验和及服务镜像索引的目标平台。
[节点锁](../../scripts/dev/workstation-boot-amd64.lock.json)与回归工具、服务和 Python 锁合用。
当前基础选择共 16 件，包含 K3s、离线系统镜像、安装脚本、Helm、Distribution、
PostgreSQL、SeaweedFS 的归档及相应检查材料和五个 Python 依赖。
仅需模板时三步统一使用 `--include-device-chart`，共 18 件。已有插件且无需模板时省略两种选项。
上例的 `--include-device-image` 同时携带模板、Chart 索引、NVIDIA 官方镜像索引和单平台 OCI 归档，
共 20 件。不含自研镜像、模型、现场配置或凭据。传输不导入镜像，也不绑定标签。
接收端 `--verify` 在核对归档摘要后还会对照上游索引，检查 PostgreSQL、SeaweedFS 和可选设备插件
的单平台布局、子清单、配置及每个镜像层的摘要。仅预览或复制不执行这项读回。

插件归档按[官方标签](https://github.com/NVIDIA/k8s-device-plugin/tree/v0.20.2)对应的源码提交、
镜像索引和 linux/amd64 子清单固定。使用前核对 `nvidia-device-plugin.index` 和
`nvidia-device-plugin.archive` 两项。归档只保留原始子清单、配置和有序层及单平台布局元数据。
现场复验还需检查[模板的 MPS 选择条件与权限](#离线复核设备插件)。
接收端可把 `$NEW_KIT/materials/manifests/host-tools/catalog.json` 和独立保存的工具目录摘要交给
[候选检查入口](../guides/release-images.md#不使用工程虚拟环境的候选检查)。仍需宿主的系统工具和适用的客户端库。
验包不执行下载的软件，也不证明镜像能在节点冷拉、发行签名有效或服务已就绪。

以下是拟用的 `/etc/rancher/k3s/config.yaml` 关键项，节点 IP、网段和防火墙先按本站实测确认。准备校验过的发行件与 systemd 服务后再启动。首次 `cluster-init` 使用单成员嵌入式 etcd，便于快照和恢复演练。[K3s server 参数](https://docs.k3s.io/cli/server)

```yaml
cluster-init: true
secrets-encryption: true
write-kubeconfig-mode: "0600"
disable:
  - traefik
  - servicelb
cluster-cidr: 10.42.0.0/16
service-cidr: 10.43.0.0/16
node-label:
  - execution.sim-platform.io/pool=local
kubelet-arg:
  - system-reserved=cpu=3,memory=8Gi
  - kube-reserved=cpu=1,memory=4Gi
```

本机正在使用 swap。首选在所选版本支持的 kubelet 配置文件中显式设置 `failSwapOn: false`、`memorySwap.swapBehavior: NoSwap`，保留桌面 swap，禁止工作 Pod 使用 swap。检查生效配置、Pod cgroup 的 swap 上限及节点重启后的行为。给使用机械盘的服务配置 systemd 挂载依赖和 UUID 启动检查。节点通过条件为重启后 Ready、CoreDNS 能解析服务、策略负例被拒绝、K3s CRI 可按摘要冷拉且 etcd 能保存并列出快照。[Kubernetes swap 管理](https://kubernetes.io/docs/concepts/cluster-administration/swap-memory-management/) · [K3s 快照](https://docs.k3s.io/cli/etcd-snapshot)

### 2. 准备数据面与镜像

先建各命名空间、独立持久卷、非抢占 PriorityClass、回调 TLS 和站点私库。用角色目录中固定的厂商镜像启动 PostgreSQL、SeaweedFS，给桶开启版本控制。向同一个键写入两份不同字节，通过两个 VersionId 分别读回 SHA-256。重建数据服务 Pod 后重做此项。核对数据库持久性、TLS、角色权限和磁盘守卫，再安装依赖它们的控制面。

原站角色目录有 **28** 项，已登记的 r45 现役与 r44 回退各启用 **26** 项。本站独立建账，优先准备 `web`、`control`、`postgres`、`seaweedfs`、`worker-data`，按首批用例加入 `worker-lerobot-export`、`worker-resource`、`replay-libero-cpu`，再加 `bench-libero` 和 `policy-openpi`。基础服务按登记的上游 digest，应用按选定主线提交和依赖锁构建。旧站镜像如能取得，先核对源码身份、入口及目标能力。每个角色记录所用 Dockerfile 或上游来源、Git SHA、manifest digest、实拉 imageID 和验收 Job UID。[角色与构建来源](../../config/kubernetes/images/catalog.json) · [旧站发布清单](../../config/kubernetes/images/workstation-release.json)

旧站 26 项中有 22 个自研角色。用[增量计划](../guides/release-images.md#比较已提交的构建输入)核对当前提交的 `build` 和 `hold`。首次只选三种自研镜像。独立构建配方、已备齐材料、生成镜像、实机验收及正式启用分别记账。不能将旧站缺少源码提交的镜像登记成本机增量基线。首批验收后按角色各自通过的提交重算。任务保留已冻结的镜像组合及确切输入版本，新组合重新验收。

### 3. 带起控制面，建立本机第一版

1. 为隔离试点创建空业务数据库和版本桶。离线迁移角色按本次 `control` 提交运行 `python -m local_platform.persistence.postgres --scope business --credential-file "$MIGRATION_DSN"`，授予 API、controller 分立的最小数据库角色。双盘试点先按[空库磁盘登记与读回](#空库磁盘登记与读回)登记，再用 `python -m local_platform.migration activate --empty --credential-file "$MIGRATION_DSN"` 激活并核验心跳。正式迁移的目标库走下一节的导入，保留独立身份。[数据库初始化与迁移](../guides/local-development.md#在隔离实例演练领域数据切换)
2. 编写本站私有 `values.json`，其中 `images.control/web` 填确切摘要，`workloadNamespace` 与 `clusterConfiguration.namespace` 同为 `sim-local-jobs`。`clusterConfiguration` 用 `schema: sim-platform-cluster.v1`、`artifact_backend: s3`，显式填路由、profile、资源、回调、CA 和工作账号。worker 标签 `app.kubernetes.io/instance` 与 release 名相同。开启有完整 peers 的 NetworkPolicy，关闭公共 Ingress。仓库 `cluster.example.json` 是 PVC 示范，含占位值。以 Chart 对象模式及已核对的 profile 填写本站值。[Chart 配置约束](../../config/kubernetes/chart/templates/config.yaml) · [对象模式与 profile v2](../guides/kubernetes-execution.md#固定能力镜像与-profile-v2)
3. 空集群需要一个种子 release。先按[首站三个 CPU 角色的现场验收](../guides/release-images.md#首站三个-cpu-角色的现场验收)逐项执行 `stage`，用 `qualify-cpu-pilot --print-jobs` 根据暂存记录生成模板，在隔离命名空间运行对应 Job，再用 `qualify-cpu-pilot` 复核整组。用这些不可变摘要和完整站点配置 `helm install` 一份仅回环可达、空项目的控制面。检查 Web、API、编排器 ready、编排器 epoch、CPU 试单及候选模型登记状态。当前发布器在 `promote` 中读取已有的 `helm status`、执行 `helm upgrade`，还会在当前 API 容器内检查模型绑定，空命名空间须先满足这三个条件。[发布器实现](../../scripts/dev/image_promotion.py) · [模型绑定检查入口](../../scripts/dev/release_site.py)
4. 以实际 Helm 修订规划首个正式版本。主应用首次可从只含 Chart 消费者的计划开始，独立基础服务先按固定摘要启动并保存回执，后续按已部署的辅助服务流程登记。举例，种子修订为 1、本站尚无已接受清单时，首个主应用正式计划为 `r2`，发布账本前态为 `none`。用已验的 digest、本站正式库引用和完整 values 调用 `promote`。涉及新模型时先用 `reserve` 取得正式引用，在该引用上取得新资格。发布器回读 Helm 修订、实际 Pod、配置及绑定后才接入日常流量。首版没有已验证的 K3s 回退槽，保有原 8080 恢复点。第二个正式版本通过后演练槽间回退。[发布及辅助服务登记](../guides/release-images.md#发布一个新构建)

本站 publisher 配置要指向本地候选库和正式库、各自的写入凭据文件、本站 `stateDirectory`、`candidateDirectory`、隔离资格命名空间，以及带本站 kubeconfig 的 `kubectl`、`helm` 和全部实际 `consumers`。旧站示例中有三个上下文和 `docker exec k3d-…`，新站的 consumers 只填实际使用本站私库的环境。种子部署和回退点若仍引用候选摘要，回收时保留相应内容。[发布站点配置示例](../../config/kubernetes/images/workstation/publisher.json)

实施时可从下面这些只读、渲染和服务端预检命令开始。`SITE` 是本站私有配置目录，`SITE_PY` 是带项目依赖的解释器，`KUBECONFIG` 指向本站专属管理上下文。其默认命名空间设为 `sim-local-system`，保留渲染清单中显式指定的工作命名空间。配额工具的四个变量按现场核算，单位分别为 CPU、MiB、MiB 和每节点预留的 Pod 数。最后一项包含系统组件、五个常驻业务 Pod 和升级峰值。

```bash
kubectl config current-context
kubectl get nodes -o wide
kubectl describe node "$NODE"
kubectl get runtimeclass,priorityclass,storageclass
kubectl get pods -A
helm template sim-local config/kubernetes/chart -n sim-local-system \
  -f "$SITE/values.json" > "$SITE/rendered.yaml"
kubectl apply --dry-run=server -f "$SITE/rendered.yaml"
"$SITE_PY" -m scripts.dev.configure_cluster_pools --kubeconfig "$KUBECONFIG" \
  --node-selector execution.sim-platform.io/pool=local --config "$SITE/values.json" \
  --reserve-cpu "$POOL_RESERVE_CPU" --reserve-memory-mib "$POOL_RESERVE_RAM_MIB" \
  --reserve-ephemeral-mib "$POOL_RESERVE_DISK_MIB" --reserve-pods "$POOL_RESERVE_PODS" \
  --max-cpu-jobs 1 --max-gpu-slots 0
```

确认以上预检符合预期后，用本站专用的业务库凭据单独配置池上限，实际读回派发容量。安装后检查一次升级及 Pod 重新就绪，再从本机打开转发端口。用节点侧 CRI 读回 digest，API 侧核对领域权威身份、已装 schema 和接单状态，编排器侧核对选主结果与实际工作命名空间。就绪探针要求业务库已激活，可用外部入口关闭、项目接单开关或试点账号隔离真实流量。

```bash
kubectl -n sim-local-system rollout status deployment/sim-local-api
kubectl -n sim-local-system rollout status deployment/sim-local-orchestrator
kubectl -n sim-local-system rollout status deployment/sim-local-web
kubectl -n sim-local-jobs get jobs,pods,pvc,resourcequota
kubectl -n sim-local-system port-forward --address 127.0.0.1 svc/sim-local-web 18080:80
```

### 4. 迁移 SQLite、资产和模型

| 顺序 | 操作 | 可核对的结果 |
| --- | --- | --- |
| 演练 | 先用一致性备份恢复出的独立 SQLite 根，预演停写、导入、重建与回退。用空试点库跑的样例与正式导入目标各用各的数据根、库和桶 | 记录库表数、文件数、待迁字节和耗时。测量读取、复制、展开、再读回各阶段，按实测吞吐安排最终停写窗口 |
| 最终冻结源 | 关闭 8080 接单和交互采集，排空 Run、生成、上传、取消、回收，核对宿主后代进程和 GPU 使用者，停旧控制面。离线运行 `local_platform.migration snapshot --source "$OLD_ROOT" --vault "$VAULT"`，vault 在独立私有目录 | 保存 `source_id`、行数和清单散列。确认 SQLite/WAL 一致，旧二进制一直停用。持有活动写者或未回收租约则延期切换 |
| 目标导入 | 初始化全新的目标业务库。依次运行 `import`、`hydrate` 到新真实文件根、核对同一 `source_id` 后，运行 `activate --credential-file "$MIGRATION_DSN" --source-id "$VERIFIED_SOURCE_ID" --source "$OLD_ROOT" --vault "$VAULT" --current-files "$NEW_ROOT"`。维护环境须能读原快照清单，同时独占源目录和实际控制卷的 `platform/` 子目录。运维进程设置目标 S3 凭据与数据根，执行 `local_platform.migration.artifacts … import-snapshot` 绑定旧文件和不可变对象版本，保持入口关闭并用 `verify-snapshot` 读回全部历史版本。身份库如启用单独迁移及授权 | 逐表核对行数与摘要，按 ID 冷读旧 Run、模型和数据集。源端与目标端各抽一条轨迹、一个场景和一段录像，核对字节、散列及实际解码。[完整 CLI 顺序和参数](../guides/local-development.md#在隔离实例演练领域数据切换) |
| 输入与资格 | 将试点的模型、资产、官方源封存为版本化输入，记录 object key、VersionId、大小、SHA-256 和包内清单。设置 `model_artifact`、`source_artifact`，重新执行目标镜像资格、原生 preflight 和方案冻结 | 新 Pod 在空缓存下只读取得固定输入。旧 READY 与历史结果可追溯。新执行身份需独立取得资格。每个启用组合有镜像、适配器、相机、动作、seed、预算和回收回执 |
| 大输入与发布 | 初期按 attempt 下载并验散列。热测后有需要再为固定输入发布只读 PVC，并配置跨命名空间的 `generationPublicationReadClaim` 指到同一发布内容。输出先进入 attempt 私有暂存区 | 内容不符拒绝执行。控制面核对 run、attempt、Pod UID、版本、长度和 SHA 后只发布一次。删除缓存或重建 API 后通过确切版本读回。[输入发布与读回](../guides/kubernetes-execution.md#发布数据合成配方和固定输入) |

迁移工具按已登记的 SQLite 域、文件根和生成记录建快照。逐项对照本机的 `settings.json`、`.local-data/model-bindings/`、`.local-data/source-replay/`、`.runtimes/assets/` 和 `.models/`，将仍被日常工作引用的内容映射到新站点设置、模型对象或基准资产。登记清单至少包含原引用、目标 revision、字节、SHA-256 和一次业务读回。迁移期保留本地解释器，集群从镜像提供对应版本。[快照文件范围](../../local_platform/persistence/file_paths.py) · [领域数据库清单](../../local_platform/persistence/domain.py)

**本地环境何时可以移除。** [换路径复验](../validation/local-workstation-audit-20261220.md#脱离宿主虚拟环境的复验)已覆盖 6 组源码还原及 RoboCasa 仿真构建输入。其他构建工具、运行和回退仍须分别证明。按解释器和虚拟环境列出仍在用它的角色、验收脚本、重建工具与回退入口。每个依赖方都要在无宿主虚拟环境、无个人缓存的隔离环境中，从固定源码和构件库完成离线重建，按相同输入通过实际读回或适用的原生验收，并演练切换到已验证的回退版。确认工具链也能独立运行、旧服务已停用、没有遗漏的任务和恢复点引用后，才逐项退役。未验证的角色继续保留所需环境。先分离仍在使用的资产、模型和官方回放源，禁止将整个 `.runtimes/` 当作可删除缓存。

正式切换用最后一次冻结所得版本，空试点库的 `activate --empty` 与 `import` 目标分开。保留必要的原格式文件根和源端恢复点，逐项核实新增前端页面、运行比较、批次、场景编辑、采集和数据导出在分离式 API 也能操作。真实业务 Pod 的挂载清单应只含该任务的输入、输出与运行配置，确保没有宿主工程根、开发 SQLite、权重目录或 Docker socket。业务子路径或模型输入尚未满足时，在站点开放清单注明对应范围。

**中断的原生任务。** 新建 SQLite 快照时，LIBERO、RoboTwin、Simpler、ManiSkill 和 RoboDojo
已失败或已取消、尚无已发布案例的任务，按运行、执行和流三项归属核对登记和账本。
只为已完成的回合形成展示索引。恢复后先读索引，播放时再取指定版本的录像。
未完成的尾段、无从确认的归属和缺失的录像不能补签。旧快照若已丢失归属信息，须保留原件另行核对。
这项恢复不会重启进程、发布新案例或授予执行资格。RoboCasa 沿用自己的回合记录。

#### 不打开业务文件的两次快照对账

用独立回执中的逻辑快照摘要 `snapshot_sha256` 核对两份已有的 `snapshot.json`。文件自身的字节摘要另验。
命令只读清单，不连接数据库或对象桶，不执行冻结。没有第二份快照时，自比仅能核验格式及统计口径。

```bash
.venv/bin/python -B -m scripts.dev.compare_migration_snapshots \
  --before "$BEFORE_VAULT" --before-digest "$BEFORE_SNAPSHOT_SHA256" \
  --after "$AFTER_VAULT" --after-digest "$AFTER_SNAPSHOT_SHA256"
```

退出码 0 表示逻辑快照摘要相同，1 表示两份有效清单不同，2 表示输入无效。另一次冻结可生成不同的 `source_id`。
分别核对来源、工具版本、库文件摘要、表内容摘要及行数、历史集合、路径与去重对象。默认隐藏业务文件路径。
仅在本机私有目录使用 `--include-paths` 查看路径差异。
`added_object_bytes` 按后一份清单新增的内容摘要去重，控制卷按每条路径核算。
该数不能当作实际传输量，已存在的对象也要核对目标版本和完整性。清单减少不授权删除，清单相同不授权切流。

## 验收、排期和切换决定

下列人日只用于拆分首次试点的现场操作，前提是镜像、软件、容量和窗口均已具备。完整交付还包括独立配方改造、
其余业务验收、持续交付、迁移演练、可移植性验证与环境退役。实际耗时以各阶段实测为准。证据进入本站私有验收目录，工程内只记录精简结果。

| 阶段 | 预估 | 准入或交付证据 |
| --- | --- | --- |
| A 盘点及节点 | 0.5–1 人日 | UUID、备份余量、GPU 所有权、路由、版本和端口清单。一次节点重启后 Ready，外部不可访问私有端点 |
| B 数据与首版控制面 | 1–2 人日 | 独立两版对象读回、PG 重启、回调 TLS 及网络正反例通过。逐个重启并验证冷读，增加副本后另测换主。种子安装和首次正式发布可复现 |
| C CPU 业务 | 0.5–1 人日 | 浏览器导入一个已知数据集，查询轨迹、预览、下载并用官方库重开导出。静态资产可浏览。若开放 MuJoCo 场景短步执行，加入 `worker-mujoco` 并验证其原生渲染。记录原始任务 ID、Job/Pod UID、镜像和对象版本 |
| D 单卡闭环 | 1–2 人日 | 从工作台执行 LIBERO＋π0.5 或 ManiSkill＋PPO 选定初态。保存首帧、动作、原生终态、可播放录像和结果散列。在运行中取消另一任务，两侧退出并有回收证明，随后新任务获同卡。补测另一组单侧 GPU 任务，双侧 GPU 按 M6 单独验收 |
| E 迁移、恢复与日常入口 | 1–2 人日加实测停写窗口 | 干净目标恢复并冷读。二次提交与编排换主无重复发布。切回演练成功。核验最后冻结点后才将日常入口接入本站，先仅开放已验 profile |

最低放行条件还包括以下故障演练，全部在隔离数据和已登记的维护窗口操作。

| 演练 | 预期现象与证据 |
| --- | --- |
| 重复提交、编排器换主 | 相同幂等键指向同一业务记录。原 Pod 续租或按持久意图对账。记录 epoch、attempt、Job/Pod UID，正式发布恰好一次 |
| 第二个 GPU 任务到达、模型进程失败、运行中取消 | 第二项等待容量。失败和取消的任务发布成功结果数为零，取得两侧终止证据才还卡。节点 `allocatable` 是总配额，验证复用需看旧 Pod 的设备分配、进程和新 Pod 的实际 UUID |
| 节点离线、对象损坏、盘错挂或低水位 | 缺回收证据的 attempt 保持待核对。缺版本、散列不符拒绝发布。磁盘守卫停止新工作，已接收工作仍可查询或请求取消。恢复后对账原 attempt，记录可恢复与须重新提交的作业 |
| 回环入口与权限 | 未授权请求被拒。工作台端口不可触达内部回调、数据库或对象管理面。worker 无权列 Secret 或创建 Job。对象传输和录像 Range 经各自可达端点成功，签名到期后拒绝 |
| 重启、滚动升级及恢复 | 一次整机重启，检查挂载、kubelet/etcd、业务副本、主编排器与存储守卫。重开升级前资源、旧报告和新录像，核对数据库权限和确切对象版本。隔离项目演练回退再前进 |

从平台事件和 Job/Pod 找到同一 attempt 的 UID 与时间区间，再对照 API 和编排器的 `/metrics`、Kubernetes Events、kubelet/containerd 日志和磁盘指标。记录从提交到派发、冷拉、输入就绪、首个动作、封存、浏览器首帧、取消到可复用的分段耗时，同时记录峰值 RAM、显存、临时盘、根盘余量、etcd fsync 延迟和主租约余量。冷缓存、热缓存、1 GPU＋1 CPU 混跑分别采样。记录任务原生未成功与执行异常各自的数量。单回合放行对应部署组合，完整榜单仍需按冻结协议跑足预算。[指标和观测入口](../guides/kubernetes-execution.md#副本缓存和观测)

## 备份、回退与扩容

冻结前在业务库独占权威行锁内核验上传、清单和历史路径映射，只读元数据。如果对象已封存、部分历史路径尚未登记，冻结事务失败，原库仍为 `ACTIVE`。保持业务入口关闭，用原快照和原项目重试 `import-snapshot`，补齐所有别名并复核后再冻结。冻结后不能补登记。备份仍须独立读回对象版本。

**恢复目标。** 首期建议本机单盘故障的试点 RPO 为 24 小时、RTO 为 4 小时。每天制作联合恢复点，发布、迁移前加做一份。计划切流时冻结后核对最后一笔写入，目标为切流窗口已确认写入零丢失。从故障发生到用户能重开既有结果并完成一个新 CPU 任务计 RTO。实测超出目标时，记录数据量、吞吐和最慢步骤再调整。两个盘同机，整机丢失的恢复要有独立于本机的加密副本。

**联合恢复点。** 排空并冻结应用写端，停止编排器，保存业务库、已启用的身份库、原格式文件、保留 S3 VersionId 的 SeaweedFS 提供方一致性快照，以及发布账本/镜像、values、证书、签名及恢复凭据。用 K3s 的 etcd 快照另存集群状态，并在受控位置保管与快照匹配的 server token。etcd 快照范围为集群状态，业务 PV 随应用恢复点另行保存。普通 S3 重传会产生新 VersionId。

先从提供方快照在隔离端点还原对象，再给业务库的 `backup-postgres` 同时提供 `--object-credential-file` 与 `--recovery-object-credential-file`，记录冻结时刻、表、序列、每个对象版本及其摘要。首次恢复前在新文件根所在盘额外预留一份 `control.dump`，按归档实际长度单列峰值。用 `restore-postgres` 恢复到新的空库和新文件根，身份库、有权限的登录角色及授权分别恢复。最后在 `resume-postgres` 指定恢复后对象端点和所有涉及的 `--cluster-config`，再次核对对象及 Job/Pod，确认只有一个业务写端。演练库保持同生产入口隔离。[联合恢复顺序](../guides/local-development.md#在隔离实例演练领域数据切换) · [K3s 备份与 token](https://docs.k3s.io/datastore/backup-restore)

分别演练两块盘失效。NVMe 故障时，从机械盘取得校验过的系统安装材料、etcd 快照、私库和应用恢复点，先恢复私网与数据服务，让入口、编排器和旧 Job 保持停用，完成账本对账后再恢复接单。机械盘故障时，NVMe 上的业务数据仍可读，暂停发布，重建私库与备份链。为此要在机械盘以外保存当前及回退版本的 OCI 清单、所需镜像层和发布账本，并实际冷拉。若选 NVMe 存该恢复材料，单列新增空间并重新核算峰值。尚无能容纳这些内容的独立介质时，先交付 NVMe 故障恢复，把私库整盘恢复列为未验范围。

| 需要退回的时刻 | 处置 |
| --- | --- |
| 首次快照中断，源端始终未留下冻结标记 | 确认复制进程已退出且源端持有写入权，隔离残留目录，读回原记录。需要重试时使用新空目录 |
| 新库已开始导入但尚未激活 | 停目标导入，核实目标状态后，用原冻结目录、快照与同一目标实例执行 `abort-before-activation`，恢复源端接单，并从 8080 读回最后的源端记录 |
| 新库已激活，准备切流或刚切流 | 关闭入口写入、排空目标，核对从冻结点起的写入和开放上传。确认零新增时才可用已验证的原格式恢复点恢复旧入口。有新增则先保全它们，并按下一行处理 |
| 目标已经受理新工作 | 首选在同一业务权威库上回退兼容的应用与镜像。先核对 schema 和当前冻结的模型/profile 兼容性。数据库或对象格式不兼容时，在空目标恢复联合点、核对新增写入的处置与可接受的恢复点，再切回。旧 SQLite 无法承接 v2 账本。禁止原库和恢复库同时接单 |

单独创建的 PostgreSQL 执行、排队和事件记录也会阻止旧格式回迁，包含尚未派发就过期的请求。
出现此类记录时走联合恢复。若回迁条件满足，须额外保留退役历史、
原快照及独立摘要。按[重新迁出步骤](../guides/local-development.md#在隔离实例演练领域数据切换)
重新捕获时核对各代执行记录、容量历史及来源。禁止用旧凭据重开任务。
验收包含同键跨代读回、缺件拒绝和未生成活动租约。

**日常运维。** 私库只保留现役和最近一个已验证回退组合，按发布账本、活跃消费者和离线恢复引用处理候选。持续记录盘水位、备份完成与恢复时长、失败回收和 GPU 等待。若对象桶或镜像预算不足，先按真实数据量扩盘或迁移存储，并给权威对象保留独立物理备份。每次迁移后从空缓存按原版本读回。新增单卡节点可提高独立任务吞吐。独占池要运行现有双卡成对任务，需在**同一可调度节点**提供两张合格 GPU。节点、镜像、资源类或模型身份变化后重新计算池容量并验证受影响组合。[镜像退役规则](../guides/release-images.md) · [放置检查](../../local_platform/cluster_execution/executor.py)
