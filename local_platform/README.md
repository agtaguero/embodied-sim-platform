# 后端模块导航

`server.py` 是稳定 ASGI 入口；普通库调用直接导入对应子包，不导入服务器入口。

| 位置 | 职责 |
|---|---|
| `app/` | 应用工厂、服务装配、启动/关闭、平台、模型及共用原生执行 HTTP 路由、同源与静态页面边界 |
| `runs/` | 运行请求/结果、SQLite 记录、队列、执行绑定、批次、历史展示与运行 API |
| `evaluation/comparison/` | 当前与历史评测的比较投影、API 和不可变导出 |
| `evaluation/lifecycle.py`、`evaluation/results.py` | 评测删除/恢复边界及冻结成绩、动作记录核验 |
| `data_assets/` | 数据格式、官方源完整性、导出字段映射及数据资产登记、获取、组合、读回 |
| `native/` | 共享进程环境、所有权与租约、资格输入快照、JSON 模型进程传输、媒体录制、策略校验、执行源码清单，以及无项目依赖的位姿几何（`geometry.py`）和内容摘要/路径约束（`content.py`） |
| `models/` | 模型控制、固定模型族资格登记基类（`native_registry.py`）、原生 profile 路由、策略 RPC 客户端和运行入口 |
| `generation_control/` | 生成请求、结果统计、数据集生命周期/预览、展示缓存与批次协调，不授予执行资格 |
| `generation/` | 原生生成、采集、公共执行合同及 provider；ManiSkill 共用重放与 PPO 流程，MimicGen 共用输入转换、执行绑定、动态门生成和来源检查，任务参数位于 `config/generation/` |
| `generation_batches/` | 本地多来源生产批次的控制权、预算及收尾 |
| `resources/`、`resource_files/` 等 | 资源登记、文件与原生场景/任务服务；按原职责保留 |
| `composed_capture/` | 绑定已保存的推块实例版本，恢复 MuJoCo 初态，执行键鼠末端平移，按任务原生成功判据录制、读回校验并发布示范 |
| `*_execution/`、`*_serial/`、`robodojo/` | 原生执行；`robotwin_execution/`、`robocasa_execution/` 只保留串行流程与集群共用的模型登记、策略、IO、原生检查和参考评测代码 |
| `vla/`、`model_entry/`、`model_registry/`、`external_policy/` | 固定模型、外部推理与资格；公共 profile/检查点映射位于 `integration/` |
| `rpc/`、`integration/`、`benchmarks/`、`runners/` | 协议、模型 profile 路由（`integration/execution_profiles.py`）、观测/动作适配与原生仿真封装 |
| `cluster_execution/` | 远程执行核心：Kubernetes Job、attempt 存储与对账、输入/结果封存、runner 及 Pod 运行时（`worker.py`、`pod.py`）；不导入任何领域包 |
| `cluster_pod/` | Pod 入口（`python -m local_platform.cluster_pod`）：固定 handler 注册表及只在 Pod 内运行的发布、目录、预览和数据迁移 handler；其他模块不得导入 |
| `portable/` | 便携 Panda 推方块任务模型与 MuJoCo 引擎，供采集、资源执行和场景组合共用 |
| `model_evaluation/` | 运行 worker 子进程内的模型评测入口：组合基准适配、策略 RPC 与原生封装 |

## 依赖方向

应用工厂装配领域服务；运行存储、队列和业务库不反向导入 `server`。运行管理器按 `source_kind` 通过
`register_run_handler` 登记负责的执行服务（启动前、每类一次），固定模型族登记表经 `attach_native_registry` 接入。
媒体编码与 episode 录制共用 `native/media.py`，不依赖运行控制面；共用执行 HTTP 路由位于
`protocol_plans/execution_api.py`，由各执行领域的 API 挂载，不属于执行源码清单。
领域包不导入组合根：控制面的 `app/` 与 Pod 侧的 `cluster_pod/`。顶层包与顶层模块之间的导入图
（含函数内导入和字面量动态导入）保持无环，由布局测试守护；`runners/` 只放原生封装，评测入口位于
`model_evaluation/`，`benchmarks/` 适配器依赖 `runners/` 而不反向。
集群执行分两层：`cluster_execution` 只提供远程执行核心，各领域的集群适配放在自身包内
（`generation/cluster_capture.py`、`generation_control/cluster_catalog.py`、`runs/cluster.py`、
`models/cluster_qualification.py`、`model_entry/cluster.py`、`maniskill_execution/cluster.py`）。
应用工厂经 `attach_model_adapters` 向 `ClusterService` 注入模型资格、外部模型适配及
`app/native_routing.py` 绑定的基准准入规则。集群核心不反向导入依赖它的原生执行包。
生成展示和协调放在 `generation_control`，与 `generation` 的 worker 身份分开。
展示快照不可用于执行准入；现行严格核验仍由原实现负责。
模型验证、生成与采集统一要求执行容量租约，测试使用同一合同；普通线程锁不能替代准入。
任务特有的元数据、阶段规则、模型 I/O 和 RNG 格式由各入口明确校验，公共流程不猜测或降级。
JSON 策略进程的子类必须声明协议、消息预算、前向操作及元数据/状态校验钩子。
失败时收尾保留原异常，另行记录 `cleanup_error` 与日志；独立关闭的回收失败仍抛出，关闭流不等于进程已回收。
生成目录展示的 TTL 只标记快照过期；已有结果的重新扫描由显式刷新触发，读取展示不会授予执行资格。

生成 worker 绑定实际公共执行核心，并在导入所选 provider 前独立核对其身份。
Provider 入口不互相引用，共用实现位于 `generation/*_shared/`；登记显式绑定使用的共享文件。
ManiSkill 的 24 个 PPO/回放入口共用校验、资产和执行流程，各自参数文件独立参与身份计算。
模型、原生 preflight、生成 provider、采集与资源 worker 清单经 `native/source_identity.py`
自动绑定全部 `local_platform` 导入闭包，包括函数内导入与每级包入口。
发现过程只解析源码；动态选择的入口由固定登记或已选 checkpoint 显式加入，
参数/协议等非 Python 输入仍显式绑定，外部环境和资产保留独立身份。
闭包由 `tests/native_execution/test_execution_source_closure.py` 独立核对。
采集身份与展示代码分离，模型清单不靠控制面目录通配；串行预检直接包含策略实现。
资源 worker 在执行前核对冻结的代码摘要；资源评估沿用冻结运行身份中的同一完整清单。
目录和实现变化会使旧资格失效。
当前验收与重测边界见[工程状态](../docs/status.md)，provider 扩展见
[登记与执行身份](../docs/guides/generation-providers.md)。
