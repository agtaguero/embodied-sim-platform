# 持久化事务边界（BE/SCHEDULER 共同实现）

001为新库初始迁移，002、003、004按顺序追加；已有数据库仅应用未执行的迁移，并按002要求审计历史回填。当前交付未对PostgreSQL执行这些脚本，执行验收命令见docs/integration_gates.md。本地阶段使用SQLite维护本地平台自己的运行记录；下述PostgreSQL锁、外键和outbox语义是集群实现参考，不能把SQLite通过当作G01通过。

## T1 创建运行
1. 鉴权并核对项目 entitlement；锁 projects 行，计算未释放 resource_reservations。GPU 预约与最终占用可分阶段，但不得重复扣同一 owner。
2. INSERT 幂等键；冲突先比 request_sha256，再返回已有响应。IN_PROGRESS 等待最多 2s，仍未完成返回 409 OPERATION_IN_PROGRESS，重试必须同键。
3. 校验所有成员、READY 模型和 artifact 所有权/引用摘要，冻结计划；插入 runs / run_units / planned_cases 与 outbox。
4. 幂等记录写入 202 完整响应，与业务插入一并 COMMIT。任何成员失败整体 ROLLBACK，不产生一半计划。

## T2 调度
短事务 SELECT outbox ... FOR UPDATE SKIP LOCKED；写处理租约并释放行锁。事务外创建固定名称的 K8s Job。AlreadyExists 时核对 spec fingerprint 和 owner UID，不能把不同配置的资源当成功。写回实际 UID；事件可重复投递。不得持数据库锁等待镜像启动或 GPU 作业完成。

## T3 Claim
按 attempt_id 锁 attempts 行；核对认证工作负载与受信 Pod UID、RunSpec 摘要、run 未取消。有效租约仅允许相同实例重取；过期则 lease_generation + 1，生成新随机 fence，DB 仅存 hash。排除 episode_results 已接受的 case，再返回 pending_cases。
同一 attempt 也可能有重复 Pod，因此 attempt_id 不是 fencing token。

## T4 结果提交
先在事务外校验产物存在/摘要/大小。短事务锁 runs→attempts（固定锁顺序）；再核对 lease 尚有效、fence hash、未越过取消屏障、案例确属分配。
INSERT episode_results ON CONFLICT DO NOTHING。已存在时同语义 result_sha256 返回原收据，不同摘要返回 RESULT_CONFLICT。只有首次插入才增加 runs.completed。
逻辑主键不包含 attempt_id、shard_id、Pod UID；重新分片与重试不能产生第二份成绩。

## T5 取消竞争
取消对非终态 runs 条件更新为 CANCEL_REQUESTED 并写 outbox。T4 在同一 runs 锁下检查该状态，因此先提交者保留，取消之后的新提交拒绝。K8s 资源确认回收后改 CANCELLED；API 的 202 不是容器已经停止。

## T6 数据集发布
先上传不可变分片并验证每个内嵌 NPZ、T+1/T、dtype、摘要和源家族 split。事务内插入/核验 source_families 的指纹与 split 唯一约束，再发布 datasets.manifest。
READY 要求达到目标且全部引用可读；预算结束但已有合格分片发布 PARTIAL。无合格数据或解析错误为 REJECTED。调用方必须显式接受 PARTIAL 才能用于后续生成，V1 的扩增准入默认只收 READY。

## T7 会话租约与预算
锁 sessions 后分发每 shard 的环境控制步 tokens，已分发与已消费之和不可超过 step_budget。丢失 shard 的剩余 tokens 保守计费或凭确认回收，不可无证据重复分配。
每个 Step 接受前在内存扣 count(ACTIVE) tokens，避免每控制步访问 DB；不足先申请新块，再接受命令。续租上限 hard_deadline，过期会话不可通过 renew 复活。

## ACL
用户模型的权重/配置复合外键强制同项目。目录资产归内部 platform_catalog 项目，通过 catalog_entitlements/受限 artifact_grants 授予读取；不能只因知道 artifact_id 就下载。工作负载只能访问其冻结 RunSpec 输入与本 attempt 输出命名空间。

## 0.5 单后端绑定事务

创建GENERATION前解析唯一profile、task、runtime、binding、recipe并运行validate_binding；将selected_compatibility_profile_id、冻结RunSpec bytes/摘要、Job意图和outbox原子写入。任何候选分片只能继承同一组合；禁止因某节点/引擎不足另选backend。Dataset v2在发布前校验每条episode来源与父作业绑定，且初始化artifact和分片READY。

SESSION创建时同时保存runtime_bundle_release_id、task_backend_binding_id和frozen_binding_sha256；所有shard读取该快照。续租不修改绑定；RECOVERING的新epoch复用旧快照，不能重查latest。需要换引擎或控制器时新建session。已退休版本的历史内容保留，由生命周期策略决定是否允许继续，不改写历史配置。

新SQL迁移含NOT VALID约束用于历史回填。NOT VALID仍对新写入生效；生产发布前由BE/DBA验证迁移事务和回填脚本。内存Mock不代表这些SQL已经执行。


## T8 评测双运行时（0.6，生产实现责任 BE/SCH）

T1 同时解析唯一 EvaluationExecutionProfile、环境镜像、策略镜像、固定模型和双侧资源。冻结两份独立规格及摘要；PolicyWorkerSpec 引用环境原始bytes摘要，环境侧没有模型artifact。事务内预留两侧资源之和（reservation owner仍为attempt），写 policy_execution_pairs/role_resources 与outbox。003 SQL是未执行迁移参考。

T2 按稳定pair名称创建策略Pod、Service、两份配置和身份，检查模型 ready，再启动环境Job。K8s调用在事务外，不宣称两Pod原子启动；启动deadline耗尽清理已启动一侧。反复协调当前DB意图与真实UID，不能只根据同名资源已存在认定成功。StrategyPod不设置多副本随机负载均衡。

连接授权锁run→attempt→pair核对状态与epoch，只对有效环境instance/lease_generation签发短期token。服务接受Act前验证该授权；租约过期或接管后旧token失效。活动评测的环境/策略发生实例替换，生产统一结束旧pair，分配新attempt及policy_epoch，不在旧context中续推。Mock通用claim保留基础fencing行为，不能作为完整pair恢复Controller。

T4附加检查PolicyResultIdentity与冻结spec完全一致；策略服务无结果写权限。T5设置取消屏障后，先停止新命令，再终止双方并回收Service/Secret/预留。结果响应丢失先查唯一键；已接受的失败不重跑。关闭资源与业务终态分开记录，FAILED pair仍需清理已存在资源；周期reaper必须扫描终态残留，不只扫描非终态队列。

读取权限：策略身份只获其模型weights/config/normalization及可信schema；环境身份只获环境spec输入和结果输出。两者均不直接访问数据库，也不共享整个项目存储桶凭据。验证任务是另一个受限身份。

## T9 模型验证与数据导入

使用004中的artifact_jobs和artifact_job_attempts，不为模型验证伪造物理run/unit/case。work_id代表一次逻辑验证或导入；每次基础设施重试创建新的attempt_id、instance_id、lease_generation和不可覆盖result_object_key。逻辑任务固定同项目目标Model或Dataset和输入快照；attempt保存ArtifactJobSpec原始bytes及摘要。MODEL_VALIDATION仅引用model_id，DATASET_IMPORT仅引用dataset_id，不能同时设置两个目标。

创建目标业务对象、artifact_jobs、幂等响应和outbox在同一事务提交。调度为新attempt写入冻结规格、租约和资源预约；实际进程或Pod启动在事务外。资源owner为ARTIFACT_JOB_ATTEMPT；重复事件不能创建第二份相同attempt_index或重复预留。运行中的输入快照、目标和输出key不可原地替换。

Controller读取该attempt预留的report对象，在事务外核验摘要、检查项、产物及manifest。在同一短事务按artifact_jobs→artifact_job_attempts→目标对象的固定顺序加锁，检查任务尚未取消、当前attempt/instance/lease_generation与report一致、租约有效、input_spec_sha256匹配。ACCEPT时先保证各引用artifact READY，再CAS发布Model READY或Dataset READY；REJECT是确定性检查失败，发布目标REJECTED。写入report身份、attempt终态、任务终态和释放资源的outbox一起提交。无report或进程中断属于基础设施失败，按有界预算决定新attempt，不把它解释成模型无效。

取消先关闭任务提交权，再终止执行并回收预约。旧attempt、旧租约、取消后的report只归档，不能推进目标状态。同attempt同report重放返回原结果；不同report摘要拒绝并保留审计。目标READY/REJECTED后，不因后来的attempt改变结论；重新验证采用新的逻辑任务和版本规则。

## T10 发布对象状态

PUBLISHED允许保持或转RETIRED，RETIRED只能保持；两者均禁止返回DRAFT。payload、content_sha256、release_id、kind、contract_version和is_mock在发布后冻结。内容变化创建新release_id，不能通过“退回草稿→改内容→重新发布”绕过不可变性。001负责新库，004中的CREATE OR REPLACE FUNCTION负责已有库升级；G01须覆盖两步回退攻击和退休后复活。
