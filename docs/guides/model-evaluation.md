# 模型与原生评测

当前原生评测覆盖六个基准，按各自原始 evaluator 执行。版本和任务范围由
[协议配置](../../config/evaluation-protocols/)及[基准规格](../../config/runtime-specs/)冻结。
当前验收状态见[工程状态](../status.md)，不从历史 READY 或旧成绩推断当前可用性。

## 操作流程

1. 在模型页安装或登记固定版本，检查其运行环境、权重和本体兼容性，再执行真实前向验证。
2. 在方案页选择基准和任务，固定 seed、次数、控制步数与并行参数；偏离原始默认的设置标为 custom。
3. 在对应原生工作台绑定模型，预检当前输入、实现、环境和资产后创建执行。
4. 查看逐任务进度、尝试、日志及录像。失败或取消后按该基准的整段调用单位显式重试，不拼接旧成功前缀。
5. 完整执行与资源回收后查看原生指标；使用[结果对比](protocol-result-comparison.md)核对条件和固定分母。

模型 READY 只证明相应版本的准入检查通过。实际任务成功、原生流程一致和完整预算是不同层次的证据。
评测代码、权重、环境或资产身份变化后须新建资格和冻结计划；不能修改旧摘要继续执行。

## 模型与本体

通用模型登记支持 π0.5、GR00T N1.7、OpenVLA-OFT；ManiSkill PPO、Simpler Octo 和
RoboDojo 专用 π0.5 由各基准入口绑定。不能仅凭同名模型把权重用于其他机器人。
相机、状态、动作单位、控制频率和 chunk 消费遵循[原生策略 I/O](generic-policy-io.md)。

独立推理服务在本机注册固定声明、版本和部署，服务端承担检查点转换。
通过 HTTP 会话管理和 V2 gRPC 检查真实观测/动作，只有当前部署与客户端身份匹配才授予准入。
服务声明的权重摘要标为 `provider_declared`，平台不声称校验过外部权重字节。
启动入口为 `python -m local_platform.external_policy.host --config <私有配置> --ready-file <私有文件>`；
凭据通过环境变量引用，不写入公开声明。当前外部物理绑定为 LIBERO Panda OSC_POSE。
跨节点寻址、TLS 与集群认证尚不属于该本机实现。

## 执行责任

原始 evaluator 决定任务顺序、reset、初态、warmup、动作执行、终止与计分。
平台负责冻结输入、启动隔离进程、资源租约、取消、媒体和结果关联。
策略随机流遵循原生语义，传输错误不能隐式重复推理或物理动作。
详细差异见 [LIBERO](../benchmarks/libero.md)、[RoboTwin](../benchmarks/robotwin.md)、
[RoboCasa](../benchmarks/robocasa.md)、[ManiSkill](../benchmarks/maniskill.md)、
[SimplerEnv](../benchmarks/simpler.md)、[RoboDojo](../benchmarks/robodojo.md)。

执行异常与正常任务失败分开记录。未完成案例留在原计划分母，未完整执行不显示完整成功率；
媒体文件存在、摘要正确与完整可解码分别检查。环境检查 `/api/runs` 不用于直接提交正式模型评测。

## 固定资源实例

资源页可对已检查的固定实例创建模型评测，使用 `/api/resource-evaluation`，
冻结任务、场景、模型和输入身份；其自定义任务结果不作为官方 Benchmark 成绩。
当前资源适配限文件 Panda 推物首模板，标为 EXPERIMENTAL_TRANSFER/custom_fixed_instance。
恢复固定物理初态，读取真实场景/腕部相机；模型动作经声明的坐标变换与 IK 执行。
首模板固定夹爪并记录被屏蔽的模型夹爪值，实际控制周期与来源模型周期不同，
这些差异写入实验合同，不应视为完整七维动作或官方任务等价适配。
模型采集产物与 Benchmark 原生合成分开管理，不能把模型 rollout 自动认作官方专家数据。
当前支持组合及前置条件以接口返回为准，不通过补图、补动作或替换控制器掩盖不兼容。

结果、任务和源资源按引用管理删除；取消或服务重启必须先确认旧进程退出才释放容量。
单机并发与后续部署限制见[执行容量](local-execution-capacity.md)。
