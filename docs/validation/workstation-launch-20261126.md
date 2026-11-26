# SimLab 工作站上线候选与验收

2026 年 11 月 26 日，北京时间。工作站为 `byd-MS-7E06`。正式域名为 [SimLab](https://sim.agtaguero.win/)。20:41 公网入口已恢复至 v5 闭窗配置。完整工作台尚未上线。GitHub 已发布的重构前开发基线为 [`v0.11.0-dev`](https://github.com/agtaguero/embodied-sim-platform/releases/tag/v0.11.0-dev)，指向 `14d27f890b818b0ee7cbd5dbbf0f312b50d8e250`。

## 阶段结论

| 阶段 | 状态 | 实测范围 |
| --- | --- | --- |
| 候选及回退 | 已通过 | `local-k3s-1125` 的 rev7 和 rev5 固定清单各 22 个对象，安装、升级复现核对通过。实际回退到管理修订 8（rev5 内容），浏览器解码并下载同一数据集，随后恢复到管理修订 9（rev7 内容）。 |
| 评测 | 已通过 | rev6 与 rev7 的控制面、Web、对应 Worker 摘要一致。π0.5 在一张 RTX 4090 完成 LIBERO 单回合约 289 秒，网页完整播放录像。rev7 固定实例评测 294 秒，32 步达上限，1 回合，任务未达标，4 张相机图和动作记录读回。两次是运行小测，官方成绩待完整协议评测。 |
| 合成与训练交接 | 已通过 | LIBERO 以固定登记示范原生回放产生 1 条质检通过轨迹，约 63 秒执行、约 74 秒发布回收。rev7 专用 CPU Worker 完成 LeRobot 0.4.4 的 v3.0 官方写入和读回，1 条、71 帧，网页导出约 17 秒。空 CRI CPU VM 实测浏览器下载并匹配封存 ZIP。训练所需数据、机器人和控制契约随导出交接，训练在平台外执行。 |
| 资产、场景与任务 | 已通过 | 复用原版本的测试方块编辑、保存、预览和场景样例。rev7 从网页重新查询方块 v2、文件与预览、方块场景 v2、关联入口和任务定义。固定物理初态的真实 CPU 采样用时 16 秒，网页读回与评测初态摘要一致。 |
| 数据集导入 | 已通过 | rev7 本机真实网页提交一次 5,307 字节 FrozenLake ZIP，150 ms 首次看到导入回执。K3s CPU Worker 完成并回收，网页读回 1 条、6 步、7 观测及首帧。固定对象版本的 manifest、JSON、NPZ 逐项校验。本机 Chrome 再次导入专用测试副本，660 ms 见编号、约 7 秒读到新数据集及首帧。验证独立恢复副本后，从网页删除该副本。两个 API 均返回 404，资产历史返回 200，三个封存版本仍可读，原样本和跨 Pod 回退样本均保留。 |
| 并行和取消 | 已通过 | 已有评测和 CPU 合成 Worker 重叠 28 秒。两个新增最小 GPU Job 重叠运行 20 秒，每个 Pod 只看到自己的不同 GPU。两份各 1 配置的真实评测用于取消，预检 2 次、主评测 Worker 1 次、已完成回合 0。A 排队取消没有创建评测 Worker。B 从运行详情取消后账本约 18.3 秒完成回收，Worker Job、Pod、活跃租约与 GPU 计算进程归零。 |
| 服务恢复和持久化 | 已通过 | 实际替换两个编排器 Pod，领导 epoch 26→27。正在运行的 B 保留相同 task、attempt 和 Pod UID。排空后逐一替换两个 API Pod，新 Pod 从同一对象版本读回同一数据集。重建前后和 rev5 下载的原样 ZIP 中三个文件逐字节匹配，ZIP 外层的时间字段随现场打包变化。 |
| 策略资格 | 已通过（复用实测） | π0.5 第 4 轮资格的模型、profile、镜像摘要、attempt、Job 和 Pod 与当前账本一致。原 Worker 完成真实 GPU 前向，188 个 GPU 进程采样有记录。rev7 的网页验证在 97 ms 返回 202 并命中原证明，本轮新增资格 Worker 为 0。 |
| 完整 Web 候选 | 本机已通过 | Helm 修订 10 只更新 Web 镜像，保留两个 API 和两个编排器的 Pod UID。用户工作站 Chrome 刷新后显示全部业务导航、原数据集、实际 LIBERO 执行详情和完整 714 字节日志。首次观察运行历史约 2.4 秒，进入详情 652 ms，打开日志 537 ms。 |
| 公网试用登录 | 已通过 | 本机 Chrome 的真实本人账号通过 OIDC 登录，站点会话返回 200，从试用首页打开「导入数据」表单。先前退出和旧会话 401 有独立记录。 |
| 公网试用导入 | 待验证 | 首次短窗在选择 FrozenLake ZIP 时被 Chrome 扩展拦截，实际接单 0、K3s Job 0。修正站点与文件权限后，本机彩排完成一次真实导入。公网接单、执行和网页读回待现场验证。 |
| 公网试用撤权 | 已通过 | 在截止时间前关闭写入并恢复本人仅会话角色。到期检查确认活动租约为零。 |
| 公网路由回退 | 已通过 | 通过本机 Chrome 在 Cloudflare 控制台保存回退。连接器第 15 版完整生效配置的 SHA-256 与封存 v5 一致，2 条连接就绪。原 v5 源站通过严格 TLS 1.3 返回 HTTP 403，未设置 Cookie。 |
| 正式工作台 | 阻塞 | 现役 `owner-invite` 为 Helm rev2，业务库 schema 22，邀请库 schema 24，本人仅 `session_only`。正式授权、目标项目、角色与业务数据来源须明确。正式域名的永久放行、真实多账号数据隔离和到期实测待验证。 |

网页时间从操作或重新打开页面起，含轮询和浏览器观察开销。本轮运行详情首屏约 69 ms，测试方块查询至打开约 337 ms，固定版本首次观察约 2.8 秒。预检受理后独立显示状态。保留与删除预览首次观察约 5.5 秒。API 重建后数据下载链接约 0.67 秒可见，旧版本原样 ZIP 首次下载约 12.5 秒。目录刷新既有回执为 HTTP 200 约 29 ms，后台 12.525 秒，显示 454 条定义。定义、实际 Worker 调用、评测配置和 episode 分别计数。

同一节点可用内存约 62.5 GiB，其他 Pod 已请求约 15.9 GiB。两份锁定 LIBERO 作业合计请求 56 GiB，本次用资源较小的真实设备探针验证双卡分配，用真实评测验证等待和回收。编排器重启恢复到持久任务及仍存活的远程 attempt。丢失原生评测进程时，现行重试从所选任务序列首例重新执行。合成和导入按已经封存的步骤、原任务与发布回执恢复，未封存的进程内状态待按执行类型验证。[执行合同](../guides/kubernetes-execution.md)

## 源码集成回归

在隔离的 PostgreSQL 16 和开启版本控制的 SeaweedFS S3 桶上执行软件回归，9,693 项通过、45 项跳过、25 项按标记排除，耗时 19 分钟。排除项为 `native`、`gpu` 或 `egl`，原生能力沿用上表的独立实测。Helm 渲染检查 4 项通过，独立运行 Nginx 的退出代理检查 1 项通过。完整工作台和单次导入试用入口分别构建，前端 412 项测试以及真 Chromium 的 30 项界面用例通过。

## 镜像锁

活体与空 CRI 独立 CPU VM 复用同一清单。表中为 rev7 的 manifest digest。完整工作台候选只更新 Web 至 `sha256:626d56b991ec7a66a4f2ac3c908eb0e20fd0af5766f3cc89c7b083c453ac8528`。首页和 14 个 JavaScript 制品与 rev7 有差异。新镜像的 26 个静态文件逐字节匹配完整构建，K3s 已经通过认证 TLS 按摘要拉取。原 Web 摘要保留供回退。复跑使用 `release-lock.json` 内含 registry 路径的完整引用和对应 profile 证明。

| 镜像角色 | 引用及运行环境 | SHA-256 |
| --- | --- | --- |
| Web | Nginx 与 React 静态制品。独立于控制面和 Worker 发布 | `a45e55a478b7f6384a9ec947b4e6a2d5dcc15424d90407e8e97a4abf1905a2f5` |
| Control | 同一控制面镜像的 API 与编排器入口。Python、PostgreSQL 和对象接口。迁移由独立运维命令和数据库角色执行 | `062cde68b949f71b61bfc835568af58d1f0684263ef84870e5aa7821ba087a76` |
| CPU 资源 | `resource` 的资产检查、场景组合和资源执行。包含 CPU 图形依赖 | `3b439c4c96dc3a61158e012c7b73ce3eba1954cb90e7cb7b7709b7aa4d53932e` |
| CPU 数据 | `data` 的导入、预览、数据处理、发布及传输 | `b7ae8cd745376321ca1b8dba29b0a932850cd8a03a5453a8219a4fc25b4bf39d` |
| CPU 导出 | `b895-dataset-export` 的能力检查及 LeRobot 导出。使用独立 Python 3.11、Torch 和视频依赖，并保持相同导出身份 | `eebaa4e1f65415ef6612d25e21b3209d2972ea11c3ecfe7b5d67649e1a9bea9f` |
| LIBERO 原生 GPU | `owner-libero-native` 的 π0.5 前向资格、预检、评测和固定实例。原生仿真和策略共置，申请一卡，权重由封存对象输入 | `55061187c42d15a69918fc9a48cc7185d911b19c8bce01c917a484a4bb22d750` |
| 资格与采样 | 单一镜像供 `owner-policy` GPU 能力和 `owner-sampler` CPU 采样，入口与资源分别声明 | `344388132e87248e15548e30394dc8af7f03027bcf96b5fc9450363e370e13c8` |
| LIBERO 原生回放 | `registered-libero-replay` 的目录、冻结与原生示范重放。CPU/MuJoCo，示范来自版本桶 | `8c42f485c87f026d3ecf6aeb86212815b8a5d9f37868bc8e726216443f7efb73` |

基础设施独立运行。现场有 K3s `v1.37.2+k3s1`、Helm `v4.3.2`、NVIDIA Device Plugin、内部 TLS Registry、PostgreSQL 16.16 和 SeaweedFS 版本桶。数据库及对象卷在 `/mnt/data2`，模型和示范通过注册后的对象版本引用。API、编排器缓存和 Worker 暂存卷为可重建数据。CPU 数据与导出的合并等待依赖兼容和验收。现有原生能力包括 RoboTwin 专家、LIBERO 与 ManiSkill 官方源回放、RoboCasa 原生回放和官方 MimicGen 扩增。正式首批 K3s 小测覆盖 LIBERO 登记回放，其他能力沿用对应环境证据。[合成提供方](../guides/generation-providers.md) · [能力验收矩阵](validation-synthesis-acceptance-20261120.md)

## 复跑、迁移和回退

工作站原包路径为 `/mnt/data2/sim-platform/exports/local-k3s-candidate-20261125/continuation/helm-r7-release-20261125`。在包目录执行 `sha256sum -c SHA256SUMS`，并先运行 `verify-release.py` 复现安装与升级清单。以已核实的隔离 K3s 上下文运行 `verify-release.py --live 7 --require-idle`。命令细节与固定 Chart、values、各 Worker 路由和 RBAC 同包存放。

重装或迁移前导入八个 OCI 镜像及 registry CA，按计划配置目标节点标签、RuntimeClass、GPU 插件及 CPU、内存、临时磁盘和整卡请求。恢复 PostgreSQL 和版本化对象桶到独立目标，核对版本历史、ACL、校验和与队列，再注入目标 Kubernetes Secret 和回调证书。每个项目使用独立业务权威和独立对象存储凭据。部署时用目标 namespace、存储、节点和证书 values，保持 Worker 回调 TLS 与桶的连接策略。工作站 CPU VM 已从空 CRI 按摘要拉取全套镜像并实际导入和导出。第二物理节点与 GPU 冷启动待验证。[部署指南](../guides/kubernetes-execution.md)

隔离应用回退用 `helm rollback local-k3s-1125 5 -n sim-local-k3s-1125 --wait --timeout 180s --history-max 0`，滚动完成后等待原 Pod 退出，再用 `verify-release.py --live 5 --require-idle` 核对。回到候选内容时将上述修订号改为 7 并复查。正式现役回退是 `owner-invite` rev2、配套业务 schema 22 和 v5 边缘配置。涉及写入或迁移时先停止新准入、排空并封存新的数据库和确切对象版本，恢复到新目标后再切回单一权威。data1 现有本人绑定后的联合恢复组为 `/mnt/data1/sim-platform-backups/sim-owner-invite-postbind-joint-20261126t040255z`，邀请库、业务库、ACL 和确切对象卷均已在独立目标还原核对。

## 公网放行和剩余验收

试用包以 Web `562fd216de7fe6731dc509feecd90de60156994f` 和业务 `125179d8e9b0d9b9bf635c822051a883721a753c` 固定。工作站复验其 18 个运行文件、19 个边缘匹配模式、三字段离线切换及完整 v5 恢复摘要。5,307 字节 FrozenLake ZIP 的 SHA-256 为 `431f4b5fdbfad5c440b341a14119634bcb29511d35bcac1a018fd592f98af8a5`。已有隔离 OAuth 登录、导入直链刷新和旧路由提示。试用工作台仅提供单次导入和对应读取。正式工作台使用独立 [网关路由表](../../config/kubernetes/invited-workbench-routes.json) 和普通成员。

- 本次现场授权覆盖现有域名规则的 Path、Service URL 和 CA Pool、原本人账号与一次固定样本导入。19:37:17 开窗，19:40:22 提前关闭，硬截止为 19:42:12。两个独立到期计时器已核对。20:33 已回收 10 项临时 K3s 资源并释放临时端口。
- 20:41 写回原三个字段，回退复核记录为 `public-v5-restore-2041.json`。仅在同一本机 Chrome 的控制台权限、站点访问和固定样本选取均已验证，且认证中继现场至少剩余 335 秒时安排后续短窗。
- 单次导入项目已将 PostgreSQL 账本和版本化对象桶迁至 data2 的独立 Retain 卷，原业务 authority、S3 桶与私有服务名保留。实测新对象 Pod 重建后按两个原 VersionId 读回，测试版本已清理。两个库分别核验 154 张表、17 个序列以及角色与 ACL，同名数据库 Pod 恢复后 API 和编排器均就绪。切换时 API 曾短暂返回 503，编排器租约代次从 3 升至 4。
- 正常提交依次记登录、接单编号、任务和 Job 完成、浏览器读回。若接单后窗口到期，门闸先关闭并恢复 v5。由已授权专用项目运维端沿原编号查询任务、审计和确切版本，保留结果供同一获准角色后续读回。只把正式浏览器实测写入网页读回栏。
- 长期正式放行需要明确获准账号、项目、业务范围和数据源。私有目标已通过 11 项业务读回，包括录像和导出的确切 data2 对象版本。正式投放后仍需复核登录、登出、过期、无权限和回退。第二名真实受邀成员待验证。
- 实时示范采集 handler、较大 ZIP 的正式边缘上限、R-140 裸 404 的可信存储判据和多节点实测保留为待验证。专家脚本、示范回放、示范扩增各按已有提供方声明核对，本次端到端样本使用 LIBERO 的登记回放。

## 清理与证据

本轮确认三份浏览器下载包的内部文件摘要一致，保留一份，清理两份，共 5,714,048 字节。双 GPU 探针的测试命名空间已回收。原历史工作树仍含已锁定镜像的源版本和外部验收引用。Docker 现场盘点为 206 个独立镜像 ID、238 个命名标签，保留运行、回退、构建缓存和下载缓存。

`.cache/` 约 203 GiB，主要是 uv 117 GiB、wheel 31 GiB 和各运行时安装材料。`.local-data/` 约 163 GiB，主要是原生回放源 104 GiB、实例 43 GiB、验收数据 15 GiB。`.runtimes/` 约 221 GiB，主要是独立环境 134 GiB、源码 43 GiB、运行资产 41 GiB。上述数据支撑复跑和镜像重建。

脱敏记录在工作站的 `/mnt/data2/sim-platform/exports/launch-candidate-20261126`。原始媒体、运行凭据、数据库和对象内容按各自原存储目录保管。
