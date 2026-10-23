# WP-BE｜控制面与持久化

**责任边界：** 拥有 HTTP/manifest 领域语义、项目隔离、事务和发布原子性；不得导入原生引擎。

**本地阶段：** 先实现FastAPI与SQLite持久化的本地管理服务，真实运行交给受控独立进程；不要求PostgreSQL/K8s先就绪，不将本地身份机制当作生产RBAC。集群DDL按001→002→003→004；验证/导入使用独立artifact_jobs与artifact_job_attempts。已发布/退休对象禁止返回DRAFT，退休对象禁止复活，详见db/transactions.md的T9/T10。

负责人：由工程负责人指派。接口审阅方：契约负责人＋相关调用方。

## 输入与输出

输入：主文档、机器契约、对应 Mock 与 fixtures。输出：生产实现、模块单测、契约测试记录、已锁版本与部署说明；不以本文的 Mock 代替生产实现。

## 可直接分配的开发任务

| 任务ID | 必须实现 | 依赖契约 | 完成条件 |
|---|---|---|---|
| BE01 | 用 models.py 产生请求验证与响应；所有规范错误用 Problem；生产替换 dev token 为 OIDC/RBAC。 | control-plane.openapi.yaml；docs/error_codes.md | 字段/枚举不漂移；跨项目所有引用返回不可见。 |
| BE02 | 落地 SQL、迁移、immutable catalog、entitlement、幂等记录与 outbox；先提交意图，再异步调度。 | db/001_initial.sql；transactions.md | 并发相同幂等请求只有一个资源；不持行锁等待 K8s 或模型运行。 |
| BE03 | 实现 catalog 准入与 RunSpec 编译，校验任务/运行时/IO/资源/模型和模式。 | RunSpec.schema.json；TrainingPreset | 整套评测所有成员先验证再写入，避免半套创建。 |
| BE04 | 处理模型验证与数据导入/发布；只在摘要、格式、验证报告和来源检查完成后 READY。 | ArtifactRecord、ModelRecord、DatasetManifest | 生产异步验证；Mock 的同步 READY 不得照搬为真实模型实现。 |
| BE05 | 接受 Worker claim/heartbeat/commit/finish；逻辑结果键不含 attempt；为实例分配 fence。 | internal/v1/attempts/* | 旧 lease、取消竞争、同键不同结果全部拒绝；重试不增加成绩。 |
| BE06 | 聚合覆盖率、宏平均和有效状态；发布完整数据 manifest；实现会话授权与配额。 | EvaluationReport；state_machines.yaml | 完整覆盖才有完整分数；数据 manifest 引用都 READY；资源计数事务一致。 |

## 独立开发和自测

tests/test_http.py＋G01 PostgreSQL 并发验证；Schema/HTTP 测试只是起点。

## 联调交接包

提交所实现的接口版本、endpoint/启动命令、成功与失败样例、测试命令与结果、日志/trace 示例、仍受限的能力及其错误码。调用方用同一批 golden 样例验收；不得通过私聊约定未入库的字段。

## 变更处理

需求超出冻结契约时：提 ADR → 双方确认 → 修改规范源 → 重新导出 → 更新 Mock/fixtures/test → 双方升级。禁止只改实现或只改文档。


## 0.5 可移植任务增量（必须与原任务一起交付）

| 任务ID | 新工作 | 通过条件 |
|---|---|---|
| BE-P01 | 发布/准入TaskBackendBinding，复用portability.validate_binding；冻结完整绑定与v2数据来源。 | 角色/状态/生成器/模式缺失在创建之前返回409；同幂等键换profile返回409。 |

输入：`docs/portability_spec.md`、`docs/migration_0_4_to_0_5.md`、`models.py`、`portability.py`、`runtime_interfaces.py`、`tests/test_portability.py`。本需求不包括多引擎联合运行或混合训练。共享任务逻辑、单次绑定和每后端证据三项均不能省略。


## 0.6 强制策略分离增量（取代旧的同容器策略假设）

| 任务ID | 必须实现 | 完成条件 |
|---|---|---|
| BE-R01 | 实现策略目录、唯一配对解析和双规格；原请求到冻结spec在同事务留证 | schema、模型hash、IO、全部成员准入一致 |
| BE-R02 | 内部角色鉴权、策略模型artifact白名单、短期连接授权 | 环境不能取权重；旧epoch/取消/未就绪不发授权 |
| BE-R03 | 成绩校验PolicyResultIdentity，执行003迁移与配对状态事务 | 错误模型/运行时/epoch拒绝；保留成绩唯一键 |

共同输入：`docs/policy_separation_spec.md`、`docs/migration_0_5_to_0_6.md`、`contracts/policy.proto`、双规格Schema、`tests/test_policy_separation.py`。先运行 `make policy-demo`；真实GPU/权限/协调器仍按验收门实现，不能把本机替身直接发布。


## 0.6.1打包规范增量

|任务|交付|验收|
|---|---|---|
| BE-PKG01 | 精确版本准入与发布身份一致性 | 409后无作业/资源，历史payload不改 |

共同输入：generator_packaging_spec.md、generator_packages.py、两份新增Schema和tests/test_generator_packaging.py。
