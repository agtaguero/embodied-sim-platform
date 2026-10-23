# WP-SCH｜调度与协调器

**责任边界：** 只调度控制面冻结的执行计划，负责资源与生命周期，不计算成功率，不修改任务参数。

**本地阶段：** 先实现受控subprocess执行器、SQLite意图/状态持久化、进程组取消、超时与重启中断回收；启动器/参数只取内部注册项。K8s任务仍是后续集群交付。业务wall预算与启动预算分别监督，生产renderer不得用固定7200秒覆盖已接受的生成预算。详见项目根 `docs/local-development.md`。

负责人：由工程负责人指派。接口审阅方：契约负责人＋相关调用方。

## 输入与输出

输入：主文档、机器契约、对应 Mock 与 fixtures。输出：生产实现、模块单测、契约测试记录、已锁版本与部署说明；不以本文的 Mock 代替生产实现。

## 可直接分配的开发任务

| 任务ID | 必须实现 | 依赖契约 | 完成条件 |
|---|---|---|---|
| SCH01 | 消费 outbox，短事务领取协调任务，预留项目资源；外部 K8s 调用在事务外。 | db/transactions.md | 重复事件与控制器重启不新建重复逻辑执行。 |
| SCH02 | 以 run/shard/attempt 稳定名称渲染 Job/Pod/ConfigMap；核对 image digest 与 ResourceProfile。 | deploy/render_worker.py；RunSpec | CPU Mock 可渲染；真实资源经 G03 server-side dry-run。 |
| SCH03 | 给每个容器实例不同身份，领取 fence 租约，处理心跳超时与过期实例。 | claim/heartbeat | 同一 attempt 双 Pod 不得两者都有有效提交权。 |
| SCH04 | 执行有界基础设施重试，下一 attempt 仅领取未提交 case；策略失败不自动重试。 | EpisodeResult 与 pending_cases | 已接受结果的上传回包丢失先查询；不重跑已计分 case。 |
| SCH05 | 会话 shard 使用独立 endpoint/epoch；worker 丢失后新 epoch，授权重新发放，策略端 reset。 | SessionShard、ConnectionGrant | 不可把同 Service 后多个不同环境实例随机负载均衡。 |
| SCH06 | 取消、租约到期、硬预算和资源回收；定期对账 DB/Job/Pod/对象存储。 | 状态机、outbox | 取消在控制面关闭提交权；宽限期后强制释放；没有资源泄漏。 |

## 独立开发和自测

HTTP fencing 测试＋G03/G09；不需要真实引擎即可先测伪 Scheduler。

## 联调交接包

提交所实现的接口版本、endpoint/启动命令、成功与失败样例、测试命令与结果、日志/trace 示例、仍受限的能力及其错误码。调用方用同一批 golden 样例验收；不得通过私聊约定未入库的字段。

## 变更处理

需求超出冻结契约时：提 ADR → 双方确认 → 修改规范源 → 重新导出 → 更新 Mock/fixtures/test → 双方升级。禁止只改实现或只改文档。


## 0.5 可移植任务增量（必须与原任务一起交付）

| 任务ID | 新工作 | 通过条件 |
|---|---|---|
| SCH-P01 | 一个GENERATION/SESSION全部分片绑定同一runtime/profile；执行002迁移约束；恢复保留backend。 | 节点故障只新建同绑定实例；不跨引擎fallback；DRAFT部署被拒绝。 |

输入：`docs/portability_spec.md`、`docs/migration_0_4_to_0_5.md`、`models.py`、`portability.py`、`runtime_interfaces.py`、`tests/test_portability.py`。本需求不包括多引擎联合运行或混合训练。共享任务逻辑、单次绑定和每后端证据三项均不能省略。


## 0.6 强制策略分离增量（取代旧的同容器策略假设）

| 任务ID | 必须实现 | 完成条件 |
|---|---|---|
| SCH-R01 | 双角色资源预留、Policy Pod→ready→环境Job、专属Service与NetworkPolicy | 无未经声明GPU共享；部分调度超时清理 |
| SCH-R02 | 监控任一端故障、取消、完成和控制面重启，统一停止配对 | 换attempt/epoch，不接续丢失隐藏状态；孤立Pod回收 |

共同输入：`docs/policy_separation_spec.md`、`docs/migration_0_5_to_0_6.md`、`contracts/policy.proto`、双规格Schema、`tests/test_policy_separation.py`。先运行 `make policy-demo`；真实GPU/权限/协调器仍按验收门实现，不能把本机替身直接发布。


## 0.6.1打包规范增量

业务API/RPC拓扑不变，同步严格模型并回归；不得从用户请求覆盖包/版本/镜像。

共同输入：generator_packaging_spec.md、generator_packages.py、两份新增Schema和tests/test_generator_packaging.py。
