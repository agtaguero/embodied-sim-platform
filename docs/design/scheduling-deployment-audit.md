# 调度、部署与 LeRobot v3 审计（2026-11-15）

本轮先拉取并快进同步远程 `main@6c777d08`，再审计当前代码和本机实例。
普通 fetch 因既有无效 `refs/codex/turn-diffs/checkpoints` 引用失败；隔离裸仓库
fetch 成功，远程提交也已存在本地，核对线性差异后按该 SHA 快进，未改动内部引用。
本轮修改工程规范与现状文档，运行逻辑保持原样；下面的待办不是已实现能力。
精简结果见[审计记录](../validation/validation-scheduling-audit-20261115.json)。

## 当前结论与入口覆盖

双卡池已启用，但不等于全部评测和合成都能同时跑两张卡，更不等于单个任务会
自动使用两张卡。当前模式是两个经过隔离验证的任务各使用一张物理卡。

| 入口 | 当前资源模式 | 依据 |
| --- | --- | --- |
| ManiSkill 环境检查 | 每任务独占一张已配置 GPU，可与另一 GPU 任务并行 | `execution_capacity/gpu.py:run_supports_gpu_lease` |
| ManiSkill 原生 PPO 评测 | 同上 | 同上及 `maniskill_execution/native.py` |
| 官方 ManiSkill PPO 合成 provider | 同上 | `gpu.py:generation_supports_gpu_lease`、`generation/service.py` |
| RoboCasa/MimicGen、LIBERO、RoboTwin 等其他合成 | 整个数据根排他 | `generation/service.py:_execute` |
| 其他原生评测、通用模型评测、模型验证和已有训练入口 | 整个数据根排他 | `runs/manager.py:execute`、模型控制层 |
| 旧交互采集入口 | 排他且 `timeout=0`，忙时拒绝，不是持久排队 | `generation/capture.py` |
| LeRobot v3 导出 | 独立 CPU 子进程，进程内互斥；不占 GPU 租约 | `generation/exports.py:write_lerobot` |

本机 `/api/execution-capacity` 实测：GPU 0、1，CPU 槽位 1，活动与等待均为 0，
`local_only=true`、`multi_node=false`。可选资源看门狗 `execution_gate.enabled=false`。
本次未修改该配置，历史双卡原生通过结果见[环境修复记录](../records/2026-11/runtime-gpu-repair.md)。

`cpu_shared` 是容量引擎已有模式，但当前生产调用点没有申请该模式；旧文档中
固定 Panda CPU 共享任务的说明是历史实现范围，不能据此宣称现行入口正在共享。

## 队列已经保证什么

同一规范数据根内，原生执行共享 `ExecutionCapacity`。FIFO 在租约申请到达后
生效，评测与合成各有自己的内存队列和调度线程，不能称为全部 HTTP 提交的统一
严格先来先服务。GPU UUID 租约防止已准入 GPU 任务重复占卡；排他租约阻止其他
原生执行并入。配置变更要求没有活动租约和等待者。

所有权锁、每租约的继承文件描述符和 fencing token 防止旧执行者发布或过早归还
资源。取消、超时、回收失败、父进程崩溃及新控制面接管已有回归覆盖。
当前验证 122 项通过；LeRobot 原生读回的 4 项因环境缺失跳过，不算通过。

这些保证的边界是单机、单数据根、平台管理的执行。另一个数据根或外部进程可以
使用同一 GPU；现有文件锁不能阻止它们，也不负责集群资源归属。

## 尚不能保证资源不会冲突

| 问题 | 具体触发与影响 | 优先级 |
| --- | --- | --- |
| 缺少按任务声明与预留资源 | GPU 仅检查健康状态和至少 2048 MiB 空闲，没有按模型/仿真预算预留显存；任务即使独占平台卡槽，仍可能 OOM。CPU、RAM、磁盘也没有统一原子预留。 | P0 |
| 资源看门狗未启用 | 当前实例没有全局资源压力准入保护；即使启用，也只是阻止新领取，不会隔离正在运行的进程。 | P0 |
| 队首长期无法满足 | 全局租约 FIFO 不绕过队首；无可用 GPU 的请求可能挡住后续任务。生产 claim 未传等待时限，运行时限从领取后才开始。需要可观察的等待原因、期限和取消。 | P0 |
| 排队与导出没有完整背压 | 评测/合成 `queue.Queue()` 没有总量上限；LeRobot 的线程锁没有持久作业、取消或排队期限，大量导出请求会占等待线程。 | P1 |
| 恢复并非自动续跑 | 数据库保存等待/执行状态；重启会回收租约、清空旧等待者，生成任务按证据恢复或标记中断，需要显式重试，不是可跨节点续接的作业队列。 | P1 |
| 录制后的 CPU 工作仍消耗宿主资源 | LeRobot 写入/读回在子进程，ZIP 打包仍在请求侧；线程数限制不是内存、CPU 核数或磁盘配额。 | P1 |

生成任务已有 `max_wall_seconds`、输出 `max_bytes`，部分数据搬运入口会检查磁盘
余量；这些是局部保护。`generation/worker.py` 的 RLIMIT 只覆盖归档导入分支，
不能当作原生生成任务全部已经受内存限制。单次 `nvidia-smi` 检查也不是资源预留。

## 避免绑定本机配置的实施边界

当前确实仍有写死项：GPU 列表最多 2 个（API 和选择器）、评测与合成各 2 个
调度线程、CPU 槽位只接受 1/2（含 SQLite CHECK）、2048 MiB 门槛。UUID 是从
本机发现后存入本地配置，并非源码写死；但发现器没有显式校验继承的 CUDA/NVIDIA
可见设备范围，不能把宿主 `nvidia-smi` 返回列表当作容器获配设备。

后续实现应按以下顺序进行，并分别验证和合入：

1. 建立与部署无关的任务资源声明：GPU 数量和能力、显存估算、CPU、RAM、
   临时存储、并发上限和等待期限。需求由服务端已验证的执行 profile 给出，客户端
   不能靠标签降低资源预算。配置本机为两卡只是一份部署设置；提供 0/1/N 卡测试。
2. 本地执行器统一准入、资源预留、排队背压和取消。无可用设备、预算超限或等待
   到期须有明确状态；允许调度资源兼容任务时仍须防止排他任务饿死。外部负载和
   数据根之间的隔离不能只靠本进程锁。将调度线程数与实际容量/部署预算关联。
3. 提取执行器合同：提交、查询、取消、回收、日志及最终发布。保存逻辑任务 ID、
   attempt、输入摘要、幂等发布键和 fencing；节点上的 GPU UUID、PID 只作本次
   attempt 的运行证据，不成为所有部署必须满足的物理卡号。
4. Kubernetes 执行器以 Job/Pod 领取资源。一般独立仿真/推理任务申请 1 GPU，
   原生多 GPU 模型另行声明数量；通过设备插件分配，不由控制面硬选宿主 GPU 0/1。
   声明 CPU、memory、ephemeral-storage 的 requests/limits，模型/源数据只读挂载，
   输出使用任务独立空间并在验证后发布。每 Pod 使用获配设备，不能覆盖容器隔离。
5. 用具备事务与恢复能力的共享作业存储替换跨节点 SQLite/flock 假设，覆盖重复投递、
   Pod 驱逐/节点丢失、取消后迟到结果与发布竞态。仅增加 Uvicorn 副本不会变成集群。

GPU 配额属于设备扩展资源；requests 与 limits 同时声明时必须相等，只有 limits
时可作为请求使用，见 [Kubernetes GPU 调度](https://kubernetes.io/docs/tasks/manage-gpus/scheduling-gpus/)。
CPU、内存及临时存储预算和容器限制见
[Kubernetes 资源管理](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/)。
这些机制约束放置和消耗，仍须正确估算任务峰值；不能承诺绝无 OOM。

## LeRobot v3：GPU 与进程的决定

当前平台实现是**原生轨迹生成后导出 v3 数据集**，不是直接调用 LeRobot 实时录制。
`lerobot_export.py` 固定官方 0.4.4，`use_videos=False`，PNG 图像嵌入 parquet；
`image_writer_processes=0`、`image_writer_threads=0` 表示官方写入器内部同步执行。
外层 `write_lerobot` 已启动独立 Python 子进程、清空 `CUDA_VISIBLE_DEVICES`、限制
数学库线程，并在官方读回核验后发布。写入器内部同步不等于控制面内执行。

**决定：保留 CPU 导出和独立进程，不额外占用一张 GPU，也不再嵌套一层进程池。**
下一步让整个写入、核验、打包流程进入受限的导出 worker，由持久 CPU 作业队列
管理状态、取消、超时与数据读取租约。线程可用于协调 I/O，重负载与故障边界放在
独立进程；k8s 上对应 CPU Job。当前默认独立 `lerobot-export` 环境在本机缺失，
服务也未配置 `SIM_PLATFORM_LEROBOT_PYTHON` 替代路径，导出入口应返回 503。
20 个既有环境通过依赖检查不包含这个尚未安装的导出环境，须补建后重新原生读回。

只有未来增加高分辨率、多相机 MP4 连续录制，并测出 CPU 编码成为瓶颈时，才增加
明确的 NVENC 编码 profile。它需要相容编码器、版本核验、设备/显存预算和视频
质量验收；不能默认从无损 PNG 改成有损视频。参考
[LeRobot 官方流式编码](https://huggingface.co/docs/lerobot/streaming_video_encoding)，
其当前 main 的按相机后台编码和硬件编码能力不能当作锁定 0.4.4 已安装验证的能力。
该文档的有界队列会在溢出时丢帧；平台严格轨迹应明确背压/降速或失败，不能无声
丢帧后仍报告完整成功。实时链路应把仿真/推理、采样、编码、发布分阶段，并测量
队列长度、丢帧、CPU/GPU 峰值及 I/O 吞吐再决定并发。
