# 0.4 → 0.5 迁移与变更记录

## 冻结的需求

同一任务可在多个经过验证的后端下生成数据或作为训练环境；每次作业/会话只选一个后端。原生评测继续原生接入。无多后端批量计划、无热切换、无异引擎fallback、无强制混训。多用户独立作业不施加全平台单引擎互斥。

## 对代码和契约的改动

| 文件/模块 | 改动 |
|---|---|
| models.py | TaskRelease分型；新增PortableTaskDefinition、TaskBackendBinding、BackendMapping、ExecutionProvenance；RunSpec嵌入绑定并交叉校验 |
| portability.py | HTTP/RunSpec共用准入；角色/状态/目标/生成器/模式校验；源示范绑定与显式retarget策略 |
| runtime_interfaces.py | 保留原有接口，新增SemanticState/Goal、BackendAdapter、GoalController、PortableTaskLogic、SemanticGenerator、PortableTaskRuntime |
| semantic_utils.py | 关节符号/单位映射及单次仿真时间保持判定的CPU参考实现 |
| simulation.proto | 只新增ReleaseBinding字段10、11；四个RPC及Reset/Step时序不变 |
| embodied_mock | 新增两个MOCK绑定，单作业计划/单会话全部shard冻结，Describe返回实际选择；生成完成仍要求真实实现 |
| dataset.py | v1仍可读写；v2记录绑定来源和实际初始化，state__字段T+1；同分片不得混合不同来源 |
| export工具 | OpenAPI/Schema/字段索引/例子从源生成；新三引擎DRAFT不当作可运行实例 |
| deploy/render_worker.py | 单镜像，记录backend/binding注解；拒绝DRAFT/RETIRED对象 |
| db/002_portable_binding.sql | 单选profile/runtime/后端绑定不可变的迁移参考，未对真实PostgreSQL执行 |
| docs/work_packages | 八组新增任务与交接要求；主文档已整合而非要求工程师拼接历史对话 |

## 升级顺序

1. 保留0.4原目录、模型和历史数据原件；本包未覆盖源附件。
2. 升级契约工具、控制面、SDK、Mock；generate/test/proto-official分别执行。严格JSON字段和版本改变，不宣称旧0.4客户端可无条件连接。
3. 对旧原生任务显式登记task_kind=NATIVE_TASK；原生标识保持原值。发布新的0.5目录ID，不修改已发布旧payload。
4. 可移植任务新建独立TaskRelease，补齐实际资产、坐标/控制映射、成功判据与阈值；各后端逐项验收，只有证据齐全才发布。
5. 数据库先备份、跑迁移；历史生成作业的selected profile从原冻结计划回填；不可确定的历史记录保持归档，不能猜测或自动新绑。回填完成后才VALIDATE NOT VALID约束。
6. 训练SDK验证contract_version和ReleaseBinding；每个会话整个生命周期绑定不变，恢复只换epoch，不能热升级binding。
7. 新生成输出v2，旧v1不伪造provenance。先在训练平台验证reader版本，再切换生产数据发布。

## 序列化兼容边界

HTTP路径不改，但catalog/RunSpec字段扩展且strict extra=forbid，使用0.5合同工具生成。Proto只追加字段，wire可解析不等于语义兼容；Describe contract_version仍须检查。旧v1数据格式保持，v2显式新format ID，防止旧reader忽略新增后端来源。

## 回滚

正在运行的0.4与0.5会话不能混用端点；回滚时先停止新准入，让原版本按其冻结配置完成或有界终止。保留新数据为v2而不降级丢字段。回滚调度程序不改变既有RunSpec、原生评测规则或结果唯一键。

## 当前验证边界

合同、Mock和数值工具已提供；真实引擎任务迁移、资产/接触与控制等价验证、生成器算法、真实策略更新、镜像构建、数据库迁移和目标K8s部署仍待工程实现。本包所有DRAFT或MOCK例子都不是生产兼容性证据。
