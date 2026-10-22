# 实现覆盖与设计覆盖分开记录

| 交付项 | 合同 | 当前可运行范围 | 生产实现/验证归属 |
|---|---|---|---|
| HTTP控制面 | OpenAPI + models.py | 本机内存Mock，身份为开发替身 | BE；OIDC/SQL/持久化待做 |
| 评测编排 | RunSpec/Lease/Commit/Report | 真实HTTP请求、人工合成结果的claim/commit闭环 | BE/SCH/ENG/POL |
| 训练数据通路 | Protobuf/SDK | 真实gRPC，toy数值环境，超时/重放/poison | ENG/SDK；真实引擎替换 |
| 标准数据 | EpisodeShard/Dataset Schema | ZIP/NPZ读写校验、来源字段 | DATA；机器人生成/导入算法待做 |
| 脚本/扩增作业 | GenerationRecipe/Create/Finish | 只准入与BUILDING对象，不运行生成器 | DATA/ENG/BE |
| 模型验证/导入Worker | ArtifactJobSpec/Report | Schema已定义；Mock模型为MOCK_JSON | POL/DATA/BE；真实进程和report对账待做 |
| K8s | render_worker.py、Job/Pod约束 | 合法RunSpec可渲染YAML | SCH/SRE；server dry-run与真实执行待做 |
| 数据库 | DDL、事务说明 | 未连接PostgreSQL | BE/G01 |
| 原生基准 | TaskRuntime与接入规范 | 不含真实LIBERO/ManiSkill/Isaac镜像 | ENG/G04/G05 |

Mock不能作为生产部署的代码认证。合同/Schema中有字段，不表示对应算法或外部基础设施已实现。

## 0.5增量

TaskBackendBinding/语义准入、单后端冻结计划、两个MOCK绑定、proto绑定描述、v2数据读写已能CPU验证。三个真实后端仅有DRAFT接口模板；未加载MuJoCo/SAPIEN/Isaac Sim，未实现真实接触规划、Controller或示范重定向。生成Mock不接受COMPLETED来伪造产物；返回REAL_GENERATION_REQUIRED。数据库002为未执行迁移参考。


## 0.6增量（实际证据见validation）

| 项目 | 可运行的交付 | 尚待真实实现／验证 |
|---|---|---|
| 发布与模型权限 | 两运行时/配对/双spec/成绩身份Schema，HTTP准入与角色Mock | OIDC、workload identity、逐次lease token校验、PostgreSQL事务 |
| 策略协议 | 5RPC的独立descriptor、真实loopback gRPC、toy随机策略、history/chunk/replay | 官方protoc、跨语言、大模型前向、GPU watchdog与显存控制 |
| 跨进程演示 | 环境主进程＋策略子进程，实际传帧取动作及3步toy环境 | 两真实镜像、LIBERO等原生环境、真实checkpoint |
| 双工作负载调度 | 可生成独立ConfigMap/Job/Pod/Service/NetworkPolicy，spec隔离与digest校验 | 实际Reconciler、双资源预留、ready/取消/孤立清扫、K8s API校验 |
| 回归 | 原生评测接口Mock、训练4RPC、单后端可移植准入与数据合同 | 原生基准一致性、两类机器人数据生成、真实训练更新 |

PolicyCore捕获toy计算异常只用于测试缓存终结状态；生产必须区分确定模型错误与GPU/网络/节点故障，不将所有Exception统一算策略失败。Dockerfile.policy 和 Dockerfile.runtime 是依赖材料和可执行入口的构建合同，不包含这些生产实现。
