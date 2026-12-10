# 执行资源池与所有权

本页说明单机或单个容器、同一规范数据根的资源池。每个任务同时声明并预留 CPU、RAM、
临时空间；GPU 任务另领取独占整卡与显存预算。跨节点执行使用独立的
[Kubernetes 后端](kubernetes-execution.md)，不是扩大本机锁或增加控制面副本。单任务不会
被自动拆成多卡计算；部署边界见[调度审计](../design/scheduling-deployment-audit.md)。

工作台的「执行资源」页显示接单状态、执行中和排队的任务，以及已预留的 CPU 槽位和已分配 GPU。
展开「资源明细」可查看各卡分配与内存、临时空间预留。本机部署在「本机维护」提供运行时探测、路径覆盖和调度预算。
打开页面只读取当前记录，手动探测才更新运行时结果。集群部署展示项目队列、排队期限及资源池上限。

## 自动发现与配置

新实例默认自动发现资源。CPU 总预算取当前进程 affinity 与 Linux cgroup v1/v2 当前组及
祖先配额的较小值，分数配额向下取整且至少允许一个可运行线程；GPU 池取容器及 CUDA
分配范围内的健康整卡。自动模式保存发现策略，
不把旧机器的卡号或 UUID 当成新机器配置。已有显式配置保留，可在「运行与管理 → 执行资源 → 本机维护 → 调度预算」恢复自动。

cgroup 只体现 CPU 上限（Kubernetes `limits.cpu`、`docker --cpus`），不体现
`requests.cpu` 或 CPU 份额。只设 requests、不设 limits 的 Pod 没有 `cpu.max` 配额，
自动预算会退回进程 affinity（通常是整个节点的核数），多个 Pod 共用节点时会超额并行。
在 Kubernetes 中部署时应设置 `limits.cpu`（或使用静态 CPU 管理器的 cpuset），
否则用手动 `cpu_slots` 设为与 requests 一致的值。

RAM 总量取主机 MemTotal 与可见 cgroup v1/v2 当前组/祖先限制的最小值，可用量还扣除
cgroup 使用量并受 MemAvailable 限制。无法读取或解释限制时拒绝准入。自动 RAM 池以服务
启动时可用量为基线，并随实际限制收紧；临时空间以数据根文件系统的可用字节为基线。
每次准入重新检查可用量。检查空闲量与扣除活动租约是两个条件，不能互相替代。

`GET /api/execution-capacity` 返回发现策略、CPU/RAM/临时空间总额、已预留量和可用量、
GPU 显存预留及活动/等待租约。`memory_free_mib` 是当前系统观测，`memory_available_mib`
是池预算扣除租约，两者含义不同。
`PUT /api/execution-capacity/config` 在队列空闲时更新配置，例如：

```json
{"cpu_slots":"auto","gpu_devices":"auto","execution_cpu_slots":"auto","task_cpu_slots":1,"memory_mib":"auto","ephemeral_storage_mib":"auto","task_memory_mib":"auto","task_ephemeral_storage_mib":"auto","task_gpu_memory_mib":"whole_device","gpu_min_free_memory_mib":2048}
```

- `cpu_slots`：`"auto"` 或正整数。手动预算仍受当前进程实际 CPU 分配限制；响应的
  `configured_cpu_slots` 是手动值，`cpu_slots` 是有效值。
- `gpu_devices`：`"auto"`、完整 GPU UUID/当前枚举索引列表，或关闭 GPU 池的空列表。
  显式选择按 UUID 保存；迁机需要重新选择或切回自动。
- `execution_cpu_slots`：原生执行（评测运行、合成作业、模型资格验证及离线基准验证）的每任务
  CPU 预算。`"auto"`（默认）在有可用 GPU 时取总 CPU 数除以卡数的向下整数，至少为 1；
  无 GPU 时每任务为 1，允许 CPU 任务按池并发。也可设为不超过有效总预算的正整数。
  这是一项动态分配策略，不代表某个模型实际需要的线程数。响应的 `configured_execution_cpu_slots`
  为手动值（自动时为 null），`execution_cpu_slots` 为有效值。
- `task_cpu_slots`：服务任务（导出、数据导入、官方获取、数据组合、交互采集、资源检查）的
  每任务 CPU 预算，默认 1，可配置且不能超过有效总预算。显式请求的 CPU 数量优先于两类默认值。
  GPU 任务同样消耗 CPU 预算。子进程的 OMP/MKL/OpenBLAS/NumExpr/Mesa/PyTorch 线程数
  由租约预算设置；这是合作式线程预算与并发记账，不是操作系统 CPU 隔离。
  自动内存/临时空间预算会按 CPU 占比变化；含独立内存限制的 worker 仍须满足其自身约束。
- `memory_mib`、`ephemeral_storage_mib`：总 RAM/临时空间池，`"auto"` 或正整数 MiB。
  手动值仍受当前发现的总容量限制，活动租约不得超额；临时空间记账不创建磁盘配额。
- `task_memory_mib`、`task_ephemeral_storage_mib`：每任务预算，`"auto"` 或正整数 MiB。
  自动值为 `min(池总预算, 当前可用量) × 请求CPU / 池CPU`，向下取整且至少 1 MiB。
  等待中的自动请求在每次准入尝试时按当时的池重新计算，授予后随租约固定；否则单卡默认下
  占满全部 CPU 的任务会冻结全部可用量，排队期间任何写入或内存占用都会让它无限等待。
  显式值（`task_*` 配置或 resource profile）在进入等待队列时冻结，不因压力变化静默缩小。
  这个调度上限分配不是模型最低需求、实测峰值或 OOM 保证；需要已验证预算时由可信执行层
  提供完整 resource profile。
- `task_gpu_memory_mib`：默认 `"whole_device"`，获得卡后预留该卡全部显存；正整数表示
  最低显存需求，仍独占整卡，不与另一个任务共享。CPU 任务显存预算为 0。
  内置 GR00T 的最低值来自固定 runtime source.json 的官方推理要求，保守地把 16 GB 按
  16 GiB（16384 MiB）记账；请求和 profile 不能调低。该值不包括模拟器等整任务峰值，
  其余没有已登记最低量的模型明确为未知，不填入猜测数字。
- `gpu_min_free_memory_mib`：非负整数，默认 2048；0 关闭显存门槛，仍检查设备健康。
  空闲显存检查不等于显存预留，也不保证不会 OOM。

省略字段保留原配置；字符串、布尔值和小数不会被转换成资源数量。活动或等待任务期间
配置返回 409，控制面不可用返回 503。配置、模式、完整资源需求及 profile 身份保存在
`execution-capacity.sqlite3` 的等待队列和租约中。升级保留历史与手动配置；旧租约缺少的
内存字段保持未知，不填入编造的历史预算。恢复确认旧进程不再持有所有权后才退役旧租约。
GPU 任务在池为空时明确失败，不再退回默认设备 0 或排他执行。

## 任务分配与进程环境

评测执行器、模型验证、合成 provider、交互采集按固定执行声明选择资源。
ManiSkill、RoboTwin 等 CUDA/SAPIEN 路径领取 GPU；冻结软件 EGL 的 LIBERO/RoboCasa
合成路径领取 CPU。导出、数据导入、官方获取、数据组合和资源检查使用 CPU 租约。
这些 CPU 任务可与 GPU 任务并行，受同一 CPU、RAM、临时空间预算约束。
资源请求采用不可变 `Resources`/`ResourceRequest`；CPU、RAM、临时空间必须为正，
GPU 数量为 0 或 1。管理员 profile 绑定冻结执行身份与摘要，不能由业务请求任意选择路径
或覆盖资源。`load_profile` 是可信执行层接口；自动策略也保存明确的策略名和需求摘要。
生成目录扫描是控制面读取，不占资源池：严格扫描在已领取租约的作业中核对计划，
再领取租约可能在池满时互相等待；后台展示扫描每个加载器同时只运行一次、有超时，
并以较低 CPU 优先级（nice +10）运行，让出 CPU 给持有租约的执行任务。

调度在同一事务中选择最早满足全部维度的等待请求；GPU 全忙或某个请求内存不足不会阻挡
后面的可执行 CPU 请求。RAM/临时空间不足时排队，不先领取 CPU/GPU 再等待剩余维度。
显式维护排他请求仍是屏障。队列按需求创建工作线程，CPU、GPU 两类派发线程分别有界，
默认每类上限来自有效 CPU 总预算与对应工作类型的每任务预算；`SIM_PLATFORM_DISPATCH_WORKERS`
可显式设置每队列每类派发线程上限，启动时校验。GPU 类还受池内卡数限制（空池保留一个
派发线程报告不可执行）。等待 GPU 显存或设备的线程不占 CPU 类派发名额。
资源租约始终检查实际容量，增加线程不会增加设备或 CPU 额度。
合成批次 `max_inflight` 留空/null 默认按当前池派发，显式正整数继续限制在途成员数。

GPU 设备通过 UUID 进入子进程的 `CUDA_VISIBLE_DEVICES`；其内部 `cuda:0` 指被分配卡。
EGL 用驱动设备 UUID 选择渲染设备，SAPIEN/Isaac 的图形与物理设备同样绑定租约。
模型和引擎的不可变身份不包含临时分配 UUID，但工作进程独立核对实际分配，运行记录保存
租约、完整资源预算、profile 摘要和 GPU UUID。子环境含 `SIM_PLATFORM_MEMORY_MIB`、
`SIM_PLATFORM_GPU_MEMORY_MIB`、`SIM_PLATFORM_EPHEMERAL_STORAGE_MIB`。这些数字供 worker
协作遵守；本机没有任务级 cgroup 强制限制。API 明确返回 `cooperative_accounting` 和
`allocation_policy_not_validated_peak_or_oom_guarantee`。用户配置不通过模型 `cuda_device` 绕过池选择。
CPU 工作进程隐藏 CUDA 设备；控制面线程不修改进程级设备环境。

离线验证入口同样领取资源租约：批量基准验证默认按池派发，采集及 LIBERO 多阶段验证
共享本次调用的池。策略通信诊断的 `--gpu` 仅筛选可见设备，省略时自动分配；
`--cpu-threads` 可显式设置任务预算。独立验证调用使用隔离数据根，不与运行中的平台
实例或其他离线调用共享记账，运行前仍需协调这些独立负载。

Isaac/Kit 任务的数据与日志目录位于任务工作目录；编译缓存按 Kit 的标准机制共享。
每个任务的图形、物理设备与 CPU/PhysX 线程数都遵守租约，禁止自动扩展到其他 GPU。

软件 EGL 按系统动态链接器发现驱动，不假定 Debian/x86_64 库路径。非标准部署可设置
`SIM_PLATFORM_MESA_VENDOR_JSON`、`SIM_PLATFORM_EGL_LIBRARY`、
`SIM_PLATFORM_MESA_EGL_LIBRARY`、`SIM_PLATFORM_MESA_DRI_LIBRARY`。
实际驱动文件仍参与冻结身份与字节校验；路径设置不授予原生资格。

## 取消、回收与发布

执行入口使用 `claim(scope, run_id, mode=..., request=...)` 领取完整租约；省略 request 时
使用上述自动或手动配置策略。原生任务用 `workload="execution"`，服务任务使用服务预算。控制面所有权、继承文件描述符、
递增 fencing token 共同约束取消、回收和发布。子进程未退出时，不因终态或超时归还资源；
回收失败保留租约与必要输入，停止接单也不能替代进程回收。发布前核对租约仍有效。
导出、获取和组合的子进程同样继承所有权，取消/超时先回收再释放。

本机原生进程由独立 Linux subreaper 监督。普通退出、取消及控制面退出均先回收整棵后代树，
包括另建会话、关闭继承描述符的辅助进程；确认没有待回收子进程后才写入本次启动绑定的回收凭据。
启动授权前把监督义务持久登记到租约，正常释放与重启恢复都核对这些凭据。
确认结果连同凭据内容写入租约后，写在共享服务目录中的凭据文件随即删除，释放与恢复以租约内证据为准；
按运行目录和进程登记表保存的凭据保留不变。
监督进程失联、凭据缺失或损坏时保留资源占用，不能因文件锁可取得或 PID 已消失而归还额度。
旧任务仍保留其原始回收合同，不能补写新凭据冒充本轮证明。

第二个服务不能在已有服务或继承工作进程仍存活时接管同一数据根。服务关闭先进入
`draining`，唤醒等待者，回收进程、停止任务线程后才关闭数据库与所有权锁。
重启按既有规则中断或恢复操作，不承诺仿真时间步续跑。

不同数据根及外部进程不受同一池协调。本机 RAM 预留是账本额度，不会锁定物理页；
CPU 线程参数不等于 cpuset，临时空间预留不限制其他目录或文件系统的写入。实际任务仍
可能超过预算，不能宣称不会 OOM。SQLite/flock 不构成跨节点事务。

选择 Kubernetes 后端时，现有业务入口自动使用管理员 image/profile 和独立 Job/Pod，
不消耗本机 CPU/GPU 租约。控制面派发数量只限制监督线程；完整需求由集群准入并对
CPU/RAM/容器临时空间设置 requests/limits。GPU 使用经验证的独占整卡类，PVC 还需其
自身配额。配置缺失、集群不可用或资格不匹配时报告失败，不回退本机。详见
[Kubernetes 执行资源池](kubernetes-execution.md)。

执行代码、驱动或协议身份改变后，必须新建冻结计划并重新完成原生资格与任务验收；
软件调度回归和设备映射探测不替代真实模型、生成轨迹与导出验收。

现有双 GPU 主机的真实混合负载验收使用
`scripts/validation/validate_local_gpu_workflows.py`，在空闲设备上选择新的独立输出目录运行。
它通过正式服务新建合成与评测计划，记录资源账本、实际 GPU 进程和分配环境，验证官方导出读回、
内存排队、CPU/GPU 并发、取消与再次分配。脚本的双 GPU 测试场景不限制平台资源池规模；
它也不替代其他模型、完整基准或云端镜像验收。
