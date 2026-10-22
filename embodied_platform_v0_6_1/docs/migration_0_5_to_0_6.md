# 0.5 → 0.6 迁移：首版强制独立评测推理

## 已固定的决定

不再把合并运行当默认或保底路径。评测：独立环境镜像＋独立策略镜像，默认环境 Job＋专用 Policy Pod；一个平台 attempt 管理两侧。训练仍在训练平台；合成/训练每次固定一个后端，原生评测和可移植任务边界不变。任务控制器和已注册专家生成器不在本次强制网络拆分范围。

## 契约改动

| 原0.5 | 新0.6 |
|---|---|
| 引擎 RuntimeBundleRelease.policy_adapter_ids | 删除；算法列表归 PolicyRuntimeRelease |
| 引擎 RunSpec.model（权重/config引用） | 删除；改为仅含身份/摘要的 RemotePolicyBinding |
| 评测算法直接嵌入环境 Worker | PolicyInference gRPC；所有模型处理、历史和chunk在策略服务 |
| 一个评测只创建一个 Job | 一个环境 Job＋专用策略 Pod＋Service；分别挂载规格与身份 |
| 模型与IO兼容只检查环境runtime | EvaluationExecutionProfile 绑定环境、策略运行时、adapter、IO与资源 |
| EpisodeResult无策略部署身份 | 必填 PolicyResultIdentity，提交与冻结计划匹配 |
| 仅simulation.proto | 新增独立policy.proto；原四个环境RPC和字段号不改 |

新增 PolicyWorkerSpec、PolicyRuntimeRelease、EvaluationExecutionProfile、RemotePolicyBinding、PolicyResultIdentity 的 Schema，新增内部策略规格/连接/授权路径；外部评测仍提交 benchmark_release_id 与 model_id。

## 实施顺序

1. 保留历史0.5目录与spec原始字节；不原地改已经发布的镜像内容或评测记录。新目录必须新release ID（Mock名称只是隔离示例）。
2. 构建引擎镜像：移除被评测策略实现，加入轻量gRPC client；可以保留引擎本身需要的torch等库。
3. 构建策略镜像：安装该算法依赖与PolicyAdapter/PolicyIO/Server；模型权重仍外置；准备真实golden输入输出和资源配置。
4. 发布PolicyRuntimeRelease及唯一的EvaluationExecutionProfile；补齐两侧启动/健康/权限/故障策略。
5. 升级BE/SCH为配对调度，应用db/003_separate_policy_runtime.sql（先在测试数据库验证）；旧正在运行的attempt不热切换。
6. 新评测使用0.6 RunSpec和PolicyWorkerSpec，环境只获案例/资产权限，策略只获检查点权限。
7. 新客户端通过Describe校验协议、模型摘要与epoch；完成真实K8s/GPU/原生runner回归后，才退役0.5新准入。

严格JSON字段已发生删除/新增，0.5 RunSpec不能直接交给0.6 worker。历史0.5对象保留raw archival读取路径，不能拿新的Pydantic Literal强行重解析。训练数据v1/v2均保持格式；不为旧数据伪造策略部署身份。

## 故障与回滚

两侧任一失效均停止未完成episode；新attempt重新创建环境和策略epoch，已提交成绩继续保留。不能自动退回本地策略或替换另一引擎。回滚只对新准入生效，旧0.6产物按其版本保留。独立策略Pod必须由Reconciler清理，不能仅指望环境Job结束就自动删除它。

## 本次交付边界

契约、CPU Mock、两进程gRPC演示、部署清单生成与测试已提供。生产配对Controller、GPU资源预约、真实模型/镜像、真实资产、K8s API验证、TLS/租约令牌实现仍由工作包完成。官方protoc未执行，保留明确发布门。
