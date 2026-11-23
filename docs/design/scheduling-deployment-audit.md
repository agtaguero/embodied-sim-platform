# 调度与部署边界

平台提供本机多维资源池和跨节点 Kubernetes 执行后端。对象存储模式支持多 API 副本和数据库选主的编排器。两种执行后端共用完整资源需求、
attempt、取消、回收与发布合同；Kubernetes 后端真实创建和观察 Job/Pod，不依赖本机 GPU
数量决定远程并发。配置分别见[本机执行资源池](../guides/local-execution-capacity.md)和
[Kubernetes 执行资源池](../guides/kubernetes-execution.md)。

## 资源分配

本机每次准入在同一事务中预留 CPU、RAM、临时存储，以及 GPU 任务的独占整卡/显存预算。
等待请求与活动租约保存完整需求和 profile 摘要；`active`、`releasing` 均占额度，子进程尚未
回收不能释放。RAM 发现同时检查主机可用量、cgroup v1/v2 当前组及可见祖先限制；临时存储
检查数据根所在文件系统。发现失败不按无限资源继续。GPU 查询在池锁和事务之外刷新。

本机自动 RAM/临时空间预算按请求 CPU 占总 CPU 的比例分配当前可用预算；这是明确的调度
分配策略，不是模型峰值测量。原生 CPU 自动预算在有 GPU 时按池 CPU/可用 GPU 数分配，
无 GPU 时每任务一个 CPU；管理员可显式配置。GPU 默认预留所选整卡全部显存，显式最低显存
需求仍采用整卡独占。空闲显存阈值只是额外准入条件，不能称为预留或 OOM 保证。

Kubernetes profile 绑定不可变镜像、固定 handler、完整 CPU/RAM/VRAM/临时空间和时间预算。
CPU/memory/ephemeral-storage 的 requests 与 limits 相等；worker 核验 cgroup 与已分配
设备。整卡 GPU 类核验型号、显存和 exclusive 设备插件配置，拒绝 MIG、time-slicing/MPS。
本机自动预算不直接升级为云端可信 profile，客户端也不能提交更低资源覆盖管理员配置。
已登记的模型最低显存从固定 runtime 元数据读取：GR00T 官方 16 GB 保守转换为 16384 MiB，
本机 claim、云端资格/消费者和整卡类都不得低于它；它仍不是模拟器加策略的整任务峰值。
没有公开固定证据的模型不编造最低值，管理员仍须验证完整 profile。

固定任务步数、候选数、协议环境数、图像尺寸和文件格式上限仍属于任务或协议合同。
已经去除的硬件假设包括双卡并发上限、固定原生 4 CPU、物理设备 0 回退、0..15 设备编号
上限，以及特定架构的软件 EGL 库路径。Pod 内 `cuda:0` 是分配后的逻辑设备，不是主机卡号。

## 现有入口的执行路径

| 入口 | Kubernetes 路径与输入/发布约束 |
| --- | --- |
| 通用评测 | 目标镜像 preflight 重新冻结执行身份；同 Pod 启动策略和模拟器，控制面验证结果及媒体后发布 |
| LIBERO、ManiSkill、Simpler、RoboDojo、RoboTwin、RoboCasa 原生入口 | 固定 native handler；新镜像 preflight，资格与执行使用同一 profile/image；历史主机计划不可直接迁移 |
| 固定组合实例模型评估 | 保留资源版本 pin，目标镜像重新冻结 Python、代码、模型资格与资源绑定；只读资产按 SHA 暂存，Pod 内存仓储投影共置策略/模拟器，控制面复核原始 trace/图像/合同 |
| 合成及交互采集 | 目标镜像冻结 provider 身份；单 Pod 保留实例与动作序列，采集会话通过受控桥接；终态产物经封存读回与发布屏障 |
| VLA、RoboTwin、RoboCasa 模型资格 | 完整资格流水线在目标 Pod 内执行，控制面保存新内容证明；旧 READY/stat 身份不授予跨节点资格 |
| 外部模型协议检查与消费 | 管理员配置镜像内固定 host，host、模型会话与消费者同 Pod；不连接保存的工作站 endpoint；实际镜像、权重及协议资格仍是部署前提 |
| 资源/场景/组合任务检查、资源执行 | 现有 service 自动选择固定远程 worker，显式输入引用与结果文件；不在控制面启动计算子进程 |
| 数据导入、下载、导出、官方获取、数据组合、rollout 检查/预览/交付 | 固定远程 handler 与只读内容清单；输出仅写 attempt 私有目录，全部摘要验证后由控制面发布；下载失败检查点须验证后才能恢复预算 |
| 配方目录、数据集关联检查及网页回放 | 目标镜像目录扫描、数组解压/来源指纹、PNG 编码在资源池执行；展示缓存不授予任务资格 |

云端入口不领取本机计算租约；控制面派发线程只用于有界监督，数量可由 `dispatch_workers`
配置，实际算力由 Kubernetes scheduler 和 profile 控制。普通目录/账本读取、展示缓存读写
仍是控制面工作。独立离线验证脚本继续使用它们显式配置的数据根和本机资源池，不会因为某个
运行中的 API 服务开启 Kubernetes 就隐式改变其执行位置。已退役的历史入口继续拒绝执行。

重构时须保留按领域区分的创建键、Run 与原生 stream 的关联、日志读法和重试粒度。
HTTP 状态码、脱敏样例及软件用例见[执行入口、重载与取消](../guides/execution-http-contracts.md)。

## 所有权与故障处理

本地 SQLite 部署由一个控制面管理。显式选择 PostgreSQL、版本化对象存储和独立编排器时，
多个 API 副本可读写相同的评测、合成、采集、模型和资源记录。
PostgreSQL 在同一事务内登记任务与幂等回执、队列计数、attempt、状态事件和待投递事件。
取消与正式封存输出使用同一任务锁。Pod 观察和逐 Pod 的终止证据持久化，进程重启可以继续原 attempt。
PVC 部署按 attempt 暂存输入，以只读方式挂载，输出隔离到 `attempts/<attempt_id>`。
对象存储部署按不可变版本物化输入并登记私有候选，空缓存副本可从正式发布引用下载。
两种部署均核对 scope、run、attempt、Pod UID、文件清单、字节数和 SHA 后发布。

取消先建立 fencing 屏障，再请求停止。Job/Pod 消失、心跳超时、DELETE 成功和节点失联都
不能单独证明资源已回收；不确定状态保持未回收，不自动重复执行。控制面重启继续 reconcile
持久 attempt；领域入口按自身合同恢复监督或报告中断，不承诺仿真时间步续跑。暂存输入只有
在所有引用它的 attempt 已确认回收后才能删除，用户原始资产不随清理删除。

本机任务的独立 subreaper 同样确认整棵后代树退出，包括脱离原进程组和关闭继承 FD 的辅助
进程。启动前登记的监督义务及回收证明进入持久租约日志，释放与控制面恢复共用检查；
监督者失联时保留资源，不能只看 PID 或文件锁。正常确认的证明先持久化，再允许临时目录退役。

从本机切换后端前，须先停止接收本机任务，结束并核验旧模拟器、策略及交互采集会话，
处理 `ExternalCleanup` 的历史待清理记录。旧记录中的 loopback endpoint、PID 或租约不属于
新 Pod，不能因切换配置就认定已退出，也不能改写旧记录为云端回收证据。保留原始历史资格与
结果；在目标镜像完成新资格并冻结新计划后，才恢复对应入口的接单。

## 尚需满足的部署与验证边界

| 边界 | 影响与要求 |
| --- | --- |
| 本机 RAM/CPU/临时空间为合作式记账 | 不创建每任务 cgroup/cpuset/文件系统配额；其他数据根、外部进程及超过预算的 worker 不受同一池强制约束，实际仍可能 OOM/磁盘耗尽 |
| CPU requests 与 limits 不同 | 本机发现只见 cgroup 上限；容器部署须给 limits/cpuset 或显式配置 CPU 总预算 |
| 控制面副本 | 多个 API 共享 PostgreSQL 任务与版本化 S3。独立编排器以数据库 epoch 单活消费持久队列。单物理机 kind CPU 已实测换主时原 Pod 续租且仅发布一次。目标集群故障域仍待验收。见 [E08 记录](../validation/validation-kubernetes-e08-20261123.json) |
| 目标镜像与输入部署 | 固定镜像包含解释器与官方源。对象模式从固定 revision 物化模型和输入，worker 只读挂载。沿用历史 PVC 模式时须另验其共享卷。目标镜像和资源类需取得对应资格 |
| 模型预算证据 | 自动预算不是经验证最低内存；管理员 profile 须覆盖同时存在的策略、模拟器和 host，缺少可信云端 profile 时拒绝提交 |
| 排队容量 | PostgreSQL 将 Run、生成、模型检查、资产作业、批次、远程调用和输入暂存计入同一全局及项目等待额度，开发默认分别为 512 和 256 |
| 准入等待 | 业务接单与远程调用按数据库时钟固定等待期限，默认 24 小时。执行租约及运行超时另行计算；过期原因回写原业务行 |
| 运行超时 | v2 profile 分别冻结排队、启动、运行、终止和封存预算。数据库时间、任务事件和停止原因可读回，Job deadline 限制 worker 运行时间 |
| 存储强制隔离 | emptyDir/容器临时空间有声明限制；共享 PVC 另需存储配额，产物字节预算不能替代卷配额 |
| 节点丢失 | 保守保留未回收账本；基础设施隔离与可核验停止证据恢复前不自动替代执行 |
| 单任务单 GPU | 当前实现独立任务跨节点并行；单任务多卡/多节点模型并行需要执行器自己的分片与汇总协议 |

软件回归覆盖多维准入、取消与清理、现有入口的远程路由、内容篡改、重复 Pod 与迟到发布。
真实 Kubernetes CPU 验证可以证明 Job/Pod、cgroup、卷读回及故障生命周期；不授予 GPU 原生
模型、真实 forward、生成轨迹或导出资格。模型、协议、代码和镜像改变后，必须重新完成目标
镜像资格及任务闭环。实际验收结论以本轮精简验证记录为准，不能把软件 mock 或旧机器证据
当作云端模型可运行的证明。

E02 在独立 PostgreSQL 16 实例上验证了远程调用的队列额度、事务、取消与发布竞争，以及
同一 attempt 的恢复和封存产物读回。命令、测试提交及范围见[E02 验证记录](../validation/validation-kubernetes-e02-20261123.json)。

领域数据可以在停写后切换到 PostgreSQL。运行、历史模型资格、数据资产、资源引用、生成计划与作业
保留原业务身份。切换、回迁及独立数据库恢复命令见[本地开发指南](../guides/local-development.md#在隔离实例演练领域数据切换)。

E03 在隔离的 PostgreSQL 16 和 SQLite 数据根完成了迁移、回迁及前向恢复演练。九库 95 表的核对、
HTTP 读回、恢复故障与未覆盖范围见[E03 验证记录](../validation/validation-kubernetes-e03-20261123.json)。

E04 在单物理机 kind 上以独立 HTTPS API、编排器及真实 CPU Pod 验证了同一 attempt 跨编排器重启、封存产物读回和运行中取消。两个 Pod 均取得终止证据，只有成功任务有正式发布记录。角色权限、软件回归及环境范围见[E04 验证记录](../validation/validation-kubernetes-e04-20261123.json)。

E05 的远端执行已使用 PostgreSQL 持久意图、分阶段期限和按项目及资源池的准入。单物理机 kind 实测了短时断连后原 attempt 继续、失租 worker 自停，以及同键重试只创建一个新 attempt。命令、Pod 终止与发布记录见[E05 远端执行验证](../validation/validation-kubernetes-e05-execution-20261123.json)。

E05 业务队列在隔离 PostgreSQL 上验证了原生多 stream 原子接单、各业务与 v2 任务共用额度、暂存超期及原 attempt 接管。原业务 ID、HTTP 响应、控制器重启与回归范围见[E05 业务队列验证](../validation/validation-kubernetes-e05-business-20261123.json)。

E06 已在版本化 S3 上验证可续传上传、精确版本回读、固定模型输入和 worker 候选发布。单物理机 kind 的 CPU Pod 通过 init 容器把输入放入私有卷，主容器以只读方式访问。编排器重启后，同一 attempt 的输出可从空缓存 API 下载。模型试件仅含合成标记。记录见 [E06 对象存储验证](../validation/validation-kubernetes-e06-artifacts-20261123.json)。

E07 在独立 PostgreSQL 和版本化 S3 上验证了两个 API 进程重复接单和空缓存下载。
采集控制器重启后，原命令按会话、序号和修订重读回执，继续使用原 worker。
软件试件保留了真实 HTTP、子进程输入、存储及封存检查，Kubernetes 对象观察来自模拟 API。
命令、首次失败、测试范围和环境见 [E07 公开业务验证](../validation/validation-kubernetes-e07-public-api-20261123.json)。

E09 从固定提交构建了 Web、控制面、CPU 资源、CPU 数据和 MuJoCo 采集镜像。在单物理机 kind 上，两个 API、两个 Web 和主备编排器滚动更换后，原 CPU worker 的 UID、单次发布和 S3 对象版本均可读回。部署字段、权限和服务端校验命令见 [E09 镜像与部署记录](../validation/validation-kubernetes-e09-20261123.json)。

E10 在单物理机 kind 上完成两个 API 与两个编排器的 PostgreSQL、版本化对象联合恢复。测试节点转为 `Ready=Unknown` 时，原 Pod 保留，重试返回 409。节点恢复并取得容器停止证据后，同一 attempt 完成取消。CPU 压测分别提交 1、2、10、50 和 100 个任务，实测同时运行峰值为 1、2、10、12 和 12。

双命名空间实测覆盖 worker 的 RoleBinding、配额、私有回调、存储读回和运行中取消。冻结的 ManiSkill 镜像从本机只读 TLS 仓库拉取，冷缓存耗时 24.08 秒，热缓存耗时 0.214 秒。热缓存复用了全部镜像层，传输的层字节数为零。

本机 GPU 完成了 ManiSkill README 的 20 个 case 和平台自定义 26 个绑定的 520 个 case，每个 case 的视频均已读回解码。视觉默认协议保留 700 回合预算，已注册策略覆盖其中 100 回合，其余六个任务缺少注册策略，总分留空。生产 GPU 资源类、多物理机网络与存储仍须在目标部署验收。见 [E10 验证记录](../validation/validation-kubernetes-e10-20261123.json)。
