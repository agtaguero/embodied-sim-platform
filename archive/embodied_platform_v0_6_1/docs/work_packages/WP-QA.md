# WP-QA｜QA、SRE 与发布

**责任边界：** 明确 CPU 合同通过与真实系统通过的差异；管理证据和部署绑定，不从样例数值推断SLA。

**本地阶段：** 先执行项目根 `docs/local-development.md` 的L0–L4。环境随机/脚本检查、真实模型评分、CPU Mock、集群门禁分别记录；保留旧validation和SHA256SUMS，不将原198项证据改成本轮结果。Isaac Sim须校验6.2.0及每个物理后端的实际任务证据；受限GPU探测失败不能直接判定宿主驱动故障。

负责人：由工程负责人指派。接口审阅方：契约负责人＋相关调用方。

## 输入与输出

输入：主文档、机器契约、对应 Mock 与 fixtures。输出：生产实现、模块单测、契约测试记录、已锁版本与部署说明；不以本文的 Mock 代替生产实现。

## 可直接分配的开发任务

| 任务ID | 必须实现 | 依赖契约 | 完成条件 |
|---|---|---|---|
| QA01 | 契约变更CI：生成、diff、pytest、官方protoc、Schema/OpenAPI校验。 | Makefile；tests/；validation/ | 任一字段号/必填/enum变更有版本评审；生成文件没有人工修订。 |
| QA02 | 准备 OIDC、镜像仓库、对象存储、数据库、命名空间、网络策略和worker身份。 | 部署绑定表；G01/G03 | 不把 dev token、明文gRPC或模拟digest用于生产。 |
| QA03 | 验证GPU分配、headless图形、可写缓存/共享内存、健康端点与回收。 | ResourceProfile；deploy/ | EGL/Vulkan/Kit 各自验证；不默认共享GPU性能可用。 |
| QA04 | 实施重复Pod/断网/超时/kill/提交回包丢失/取消竞争；检查fence与epoch。 | G09；事务与gRPC错误规范 | 没有重复计分、丢失终态误训练或资源泄漏。 |
| QA05 | 按实际图像与并发量测物理/渲染/推理/传输分段时间、显存和成本。 | G10 | 以实测定义SLA/容量，未测配置不对外承诺。 |
| QA06 | 收齐各组证据、SBOM、运行镜像、配置fingerprint和回归结果。 | integration_gates.md | 三后端+两类生成+真实训练联调都通过才发布V1。 |

## 独立开发和自测

本地 make test 通过后，逐项执行 G01–G10；当前所有真实环境门均待执行。

## 联调交接包

提交所实现的接口版本、endpoint/启动命令、成功与失败样例、测试命令与结果、日志/trace 示例、仍受限的能力及其错误码。调用方用同一批 golden 样例验收；不得通过私聊约定未入库的字段。

## 变更处理

需求超出冻结契约时：提 ADR → 双方确认 → 修改规范源 → 重新导出 → 更新 Mock/fixtures/test → 双方升级。禁止只改实现或只改文档。


## 0.5 可移植任务增量（必须与原任务一起交付）

| 任务ID | 新工作 | 通过条件 |
|---|---|---|
| QA-P01 | 以同一可移植任务而非三个不同任务验收三后端，建立模式×方法×后端证据矩阵。 | 本次全部契约测试与真实P01–P08分开记录；MOCK/DRAFT不得发布为生产可运行。 |

输入：`docs/portability_spec.md`、`docs/migration_0_4_to_0_5.md`、`models.py`、`portability.py`、`runtime_interfaces.py`、`tests/test_portability.py`。本需求不包括多引擎联合运行或混合训练。共享任务逻辑、单次绑定和每后端证据三项均不能省略。


## 0.6 强制策略分离增量（取代旧的同容器策略假设）

| 任务ID | 必须实现 | 完成条件 |
|---|---|---|
| QA-R01 | 执行新增SP01..SP10和既有G/P发布门 | 分清CPU、双进程、镜像、集群和GPU证据 |
| QA-R02 | 扫描镜像/权限边界、配额、孤立回收、错误分类、版本配对 | 不是简单检查torch存在与否；不让Mock证据替代真实验收 |

共同输入：`docs/policy_separation_spec.md`、`docs/migration_0_5_to_0_6.md`、`contracts/policy.proto`、双规格Schema、`tests/test_policy_separation.py`。先运行 `make policy-demo`；真实GPU/权限/协调器仍按验收门实现，不能把本机替身直接发布。


## 0.6.1打包规范增量

|任务|交付|验收|
|---|---|---|
| QA-PKG01 | 缺包/错版/重名/摘要与full-core锁检查 | 在最终镜像内验证；与CPU测试区分 |
| QA-PKG02 | CI影响图、证据与回滚组合 | 选择性升级，无原地替换 |

共同输入：generator_packaging_spec.md、generator_packages.py、两份新增Schema和tests/test_generator_packaging.py。
