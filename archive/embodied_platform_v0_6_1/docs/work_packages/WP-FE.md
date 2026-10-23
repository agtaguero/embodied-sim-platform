# WP-FE｜前端工作台

**责任边界：** OpenAPI 为唯一远端契约；前端不连接 gRPC，不自行推断 runtime 或计分规则。

**本地阶段：** 实现React工作台与本地FastAPI连接；展示多benchmark目录、实际依赖状态、固定原生绑定和可选已验证组合，分别显示runtime版本与physics_backend。随机/脚本环境检查和正式模型评分分开；不可运行的组合显示原因，运行页保留日志、结果与中断状态。平台启动方式见项目根 `docs/local-development.md`。

负责人：由工程负责人指派。接口审阅方：契约负责人＋相关调用方。

## 输入与输出

输入：主文档、机器契约、对应 Mock 与 fixtures。输出：生产实现、模块单测、契约测试记录、已锁版本与部署说明；不以本文的 Mock 代替生产实现。

## 可直接分配的开发任务

| 任务ID | 必须实现 | 依赖契约 | 完成条件 |
|---|---|---|---|
| FE01 | 建立按项目的 API client、Bearer 注入、Problem 展示、游标分页；取消或刷新页面不等于取消作业。 | GET catalog/models/jobs/datasets/sessions | 401/403/404、空页/多页、retryable 与 violations 可展示。 |
| FE02 | 任务目录以 CompatibilityProfile 联动任务、模型 IO、后端与用途；隐藏不可用组合，但服务端仍作最终准入。 | catalog/{kind}；Fixture catalog.json | 单成员和多成员 suite 均可选，改变任务后清理不兼容旧值。 |
| FE03 | 实现 prepare-upload→直接 PUT→complete→轮询 READY→注册 model→轮询 READY。 | artifacts、models；examples/model.create.json | PUT 必带 required_headers；失败不误显示 READY；禁止在前端反序列化检查点。 |
| FE04 | 创建评测/合成/导入；幂等键在同一次提交与网络重试中保持，用户修改表单后新建键。 | evaluations/generations/datasets:import | 两次点击只产生一个资源；同键不同体 409 可诊断。 |
| FE05 | 展示任务成功率、有效/计划数、preliminary_score、complete_score、mock_result；作业 SUCCEEDED 不等于策略全成功。 | jobs/report | 覆盖不足时完整分数为空；Mock 有明显标识；不生成未经许可公开榜单。 |
| FE06 | 会话创建/续租/关闭、lease 与 shard 状态展示；connection token 不写日志。 | sessions 与 :renew/:close | CANCEL_REQUESTED/DRAINING 与真正终态分开显示。 |

## 独立开发和自测

tests/test_http.py；先启动 make mock，浏览 /docs。

## 联调交接包

提交所实现的接口版本、endpoint/启动命令、成功与失败样例、测试命令与结果、日志/trace 示例、仍受限的能力及其错误码。调用方用同一批 golden 样例验收；不得通过私聊约定未入库的字段。

## 变更处理

需求超出冻结契约时：提 ADR → 双方确认 → 修改规范源 → 重新导出 → 更新 Mock/fixtures/test → 双方升级。禁止只改实现或只改文档。


## 0.5 可移植任务增量（必须与原任务一起交付）

| 任务ID | 新工作 | 通过条件 |
|---|---|---|
| FE-P01 | 生成／训练后端为单选；目录按任务、模式、recipe/preset过滤；显示所选backend/binding。 | 禁止新增backend数组或切换当前session按钮；多后端按钮仅新建独立运行。 |

输入：`docs/portability_spec.md`、`docs/migration_0_4_to_0_5.md`、`models.py`、`portability.py`、`runtime_interfaces.py`、`tests/test_portability.py`。本需求不包括多引擎联合运行或混合训练。共享任务逻辑、单次绑定和每后端证据三项均不能省略。


## 0.6 强制策略分离增量（取代旧的同容器策略假设）

| 任务ID | 必须实现 | 完成条件 |
|---|---|---|
| FE-R01 | 目录检查 EvaluationExecutionProfile；保持外部评测请求不变 | 缺失/歧义配对错误可定位，用户不填写地址/镜像 |
| FE-R02 | 展示两个固定运行时与配对就绪/错误信息 | 启动中与正式计分区别；生产详细状态由BE读模型返回 |

共同输入：`docs/policy_separation_spec.md`、`docs/migration_0_5_to_0_6.md`、`contracts/policy.proto`、双规格Schema、`tests/test_policy_separation.py`。先运行 `make policy-demo`；真实GPU/权限/协调器仍按验收门实现，不能把本机替身直接发布。


## 0.6.1打包规范增量

业务API/RPC拓扑不变，同步严格模型并回归；不得从用户请求覆盖包/版本/镜像。

共同输入：generator_packaging_spec.md、generator_packages.py、两份新增Schema和tests/test_generator_packaging.py。
