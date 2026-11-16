# 执行资源池与所有权

当前调度范围为单机或单个容器、同一规范数据根。多个任务按执行器声明领取 CPU 或
CPU + 独占 GPU；单任务不会被自动拆成多卡分布式计算。跨节点边界见[部署审计](../design/scheduling-deployment-audit.md)。

## 自动发现与配置

新实例默认自动发现资源。CPU 总预算取当前进程 affinity 与 Linux cgroup v1/v2 当前组及
祖先配额的较小值，分数配额向下取整且至少允许一个可运行线程；GPU 池取容器及 CUDA
分配范围内的健康整卡。自动模式保存发现策略，
不把旧机器的卡号或 UUID 当成新机器配置。已有显式配置保留，可在执行容量面板恢复自动。

cgroup 只体现 CPU 上限（Kubernetes `limits.cpu`、`docker --cpus`），不体现
`requests.cpu` 或 CPU 份额。只设 requests、不设 limits 的 Pod 没有 `cpu.max` 配额，
自动预算会退回进程 affinity（通常是整个节点的核数），多个 Pod 共用节点时会超额并行。
在 Kubernetes 中部署时应设置 `limits.cpu`（或使用静态 CPU 管理器的 cpuset），
否则用手动 `cpu_slots` 设为与 requests 一致的值。

`GET /api/execution-capacity` 返回发现策略、有效预算、CPU 使用量、GPU 列表、活动与等待租约。
`PUT /api/execution-capacity/config` 在队列空闲时更新配置，例如：

```json
{"cpu_slots":"auto","gpu_devices":"auto","execution_cpu_slots":"auto","task_cpu_slots":1,"gpu_min_free_memory_mib":2048}
```

- `cpu_slots`：`"auto"` 或正整数。手动预算仍受当前进程实际 CPU 分配限制；响应的
  `configured_cpu_slots` 是手动值，`cpu_slots` 是有效值。
- `gpu_devices`：`"auto"`、完整 GPU UUID/当前枚举索引列表，或关闭 GPU 池的空列表。
  显式选择按 UUID 保存；迁机需要重新选择或切回自动。
- `execution_cpu_slots`：原生执行（评测运行、合成作业、模型资格验证及离线基准验证）的每任务
  CPU 预算。`"auto"`（默认）取 4 与有效总预算的较小值，即统一资源池之前评测与合成使用的
  4 线程；也可设为不超过有效总预算的正整数。响应的 `configured_execution_cpu_slots`
  为手动值（自动时为 null），`execution_cpu_slots` 为有效值。
- `task_cpu_slots`：服务任务（导出、数据导入、官方获取、数据组合、交互采集、资源检查）的
  每任务 CPU 预算，默认 1，可配置且不能超过有效总预算。显式请求的 CPU 数量优先于两类默认值。
  GPU 任务同样消耗 CPU 预算。子进程的 OMP/MKL/OpenBLAS/NumExpr/Mesa/PyTorch 线程数
  由租约预算设置；这是合作式线程预算与并发记账，不是操作系统 CPU 隔离。
  增加线程不自动扩大内存预算；含独立内存限制的资源检查 worker 仍须按该预算配置线程。
- `gpu_min_free_memory_mib`：非负整数，默认 2048；0 关闭显存门槛，仍检查设备健康。
  空闲显存检查不等于显存预留，也不保证不会 OOM。

省略字段保留原配置；字符串、布尔值和小数不会被转换成资源数量。活动或等待任务期间
配置返回 409，控制面不可用返回 503。配置、模式和租约 CPU 数量保存在
`execution-capacity.sqlite3`；升级迁移保留历史与已有手动配置。
GPU 任务在池为空时明确失败，不再退回默认设备 0 或排他执行。

## 任务分配与进程环境

评测执行器、模型验证、合成 provider、交互采集按固定执行声明选择资源。
ManiSkill、RoboTwin 等 CUDA/SAPIEN 路径领取 GPU；冻结软件 EGL 的 LIBERO/RoboCasa
合成路径领取 CPU。导出、数据导入、官方获取、数据组合和资源检查使用 CPU 租约。
这些 CPU 任务可与 GPU 任务并行，受同一 CPU 总预算约束。
生成目录扫描是控制面读取，不占资源池：严格扫描在已领取租约的作业中核对计划，
再领取租约可能在池满时互相等待；后台展示扫描每个加载器同时只运行一次、有超时，
并以较低 CPU 优先级（nice +10）运行，让出 CPU 给持有租约的执行任务。

调度选择最早可满足的等待请求；GPU 全忙不会阻挡后面的可执行 CPU 请求。
显式维护排他请求仍是屏障。队列按需求创建工作线程，CPU、GPU 两类派发线程分别有界，
默认每类上限来自有效 CPU 总预算与对应工作类型的每任务预算；`SIM_PLATFORM_DISPATCH_WORKERS`
可显式设置每队列每类派发线程上限，启动时校验。GPU 类还受池内卡数限制（空池保留一个
派发线程报告不可执行）。等待 GPU 显存或设备的线程不占 CPU 类派发名额。
资源租约始终检查实际容量，增加线程不会增加设备或 CPU 额度。
合成批次 `max_inflight` 留空/null 默认按当前池派发，显式正整数继续限制在途成员数。

GPU 设备通过 UUID 进入子进程的 `CUDA_VISIBLE_DEVICES`；其内部 `cuda:0` 指被分配卡。
EGL 用驱动设备 UUID 选择渲染设备，SAPIEN/Isaac 的图形与物理设备同样绑定租约。
模型和引擎的不可变身份不包含临时分配 UUID，但工作进程独立核对实际分配，运行记录保存
租约、CPU 数量和 GPU UUID。用户配置不再通过模型 `cuda_device` 绕过池选择。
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

执行入口使用 `claim(scope, run_id, mode=...)` 领取显式租约。控制面所有权、继承文件描述符、
递增 fencing token 共同约束取消、回收和发布。子进程未退出时，不因终态或超时归还资源；
回收失败保留租约与必要输入，停止接单也不能替代进程回收。发布前核对租约仍有效。
导出、获取和组合的子进程同样继承所有权，取消/超时先回收再释放。

第二个服务不能在已有服务或继承工作进程仍存活时接管同一数据根。服务关闭先进入
`draining`，唤醒等待者，回收进程、停止任务线程后才关闭数据库与所有权锁。
重启按既有规则中断或恢复操作，不承诺仿真时间步续跑。

不同数据根及外部进程不受同一池协调。SQLite/flock 不构成跨节点调度或共享存储事务。
在云容器中使用时，资源发现遵守容器已获分配范围；Kubernetes 集群级排队、Job/Pod
创建和跨节点恢复仍需独立实现，不能通过增加控制面副本数获得集群并行。

执行代码、驱动或协议身份改变后，必须新建冻结计划并重新完成原生资格与任务验收；
软件调度回归和设备映射探测不替代真实模型、生成轨迹与导出验收。
