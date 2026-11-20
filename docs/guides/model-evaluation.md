# 模型与原生评测

当前原生评测覆盖六个基准。LIBERO 使用已确认的 VLA 串行套件循环与原生环境，
其余入口遵循各自原始 evaluator。版本和任务范围由
[协议配置](../../config/evaluation-protocols/)及[基准规格](../../config/runtime-specs/)冻结。
当前验收状态见[工程状态](../status.md)，不从历史 READY 或旧成绩推断当前可用性。

2026-11-18 已确认面向已训练模型的[六基准新默认协议](../benchmarks/default-evaluation-protocols.md)。
LIBERO 已完成迁移及 π0.5 完整预算验收。其余基准的迁移进度和实跑范围见
[默认评测协议迁移](../design/roadmap.md#默认评测协议迁移)。

## 操作流程

1. 在模型页安装或登记固定版本，检查其运行环境、权重和本体兼容性，再执行真实前向验证。
2. 从对应基准的任务页点击“评测方案”，编辑器会选中该基准的默认协议。选择任务范围并保存；缩短回合数等覆盖会标为 custom。
3. 在方案详情点击“选择模型并检查执行资格”。执行页列出适用且未归档的方案。选好模型后，依次点击“核验安装与方案”“冻结并创建任务”和“执行全部未开始配置”。
4. 查看逐任务进度、尝试、日志及录像。失败或取消后按该基准的整段调用单位显式重试，不拼接旧成功前缀。
5. 完整执行与资源回收后查看原生指标；使用[结果对比](protocol-result-comparison.md)核对条件和固定分母。

原生工作台的分页列表从同一数据库快照读取删除状态、各配置流的最近尝试和成绩摘要。
旧记录首次出现在列表时校验冻结证据并建立摘要。执行详情和逐案例证据继续核验原始内容。
RoboTwin 和 RoboCasa 的串行执行在详情、子运行和新生成的对比报告中分别给出注册模型
`model_id` 和上游检查点 `checkpoint_id`。历史子运行按其绑定的原始定义解析模型身份。

模型 READY 只证明相应版本的准入检查通过。实际任务成功、原生流程一致和完整预算是不同层次的证据。
评测代码、权重、环境或资产身份变化后须新建资格和冻结计划；不能修改旧摘要继续执行。

本机 ManiSkill、SimplerEnv 与 RoboDojo 默认入口可通过部署变量 `SIM_PLATFORM_RUNTIME_ROOT` 指定既有安装根，
默认使用代码目录。安装根包含 `.runtimes/` 与 `.models/`；当前代码检出目录仍提供协议、
平台实现和子进程 `PYTHONPATH`。两处身份分别冻结，权重和资产继续核验规范路径与内容摘要。
这允许隔离 worktree 复用已安装环境，不把主工作区的旧代码混入本次执行。

六个基准的前端提交、案例和录像实跑见[工作台短程验收记录](../validation/evaluation-workbench-20261120.md)。

## 模型与本体

通用模型登记支持 π0.5、GR00T N1.7、OpenVLA-OFT；ManiSkill PPO、Simpler Octo 和
RoboDojo 专用 π0.5 由各基准入口绑定。不能仅凭同名模型把权重用于其他机器人。
相机、状态、动作单位、控制频率和 chunk 消费遵循[原生策略 I/O](generic-policy-io.md)。

独立推理服务登记固定声明、版本和部署，服务端承担检查点转换。
通过 HTTP 会话管理和 V2 gRPC 检查真实观测/动作，只有当前部署与客户端身份匹配才授予准入。
服务声明的权重摘要标为 `provider_declared`，平台不声称校验过外部权重字节。
启动入口为 `python -m local_platform.external_policy.host --config <私有配置> --ready-file <私有文件>`；
凭据通过环境变量引用，不写入公开声明。会话 worker 只继承平台环境白名单，适配器需要的其他变量
（如 `HF_TOKEN`）须在 host 私有配置的 `pass_env` 列表中声明，未设置时 host 拒绝启动；
合法变量名 `base` 同样按普通变量传递，host 的认证变量始终排除。当前外部物理绑定为 LIBERO Panda OSC_POSE。
每个会话由独立监督进程持有 worker 及其后代。host 独占生命周期管道的写端；host 被强杀后，
监督进程收到 EOF 并继续回收，不依赖重启后的 host 按存档 PID 发信号。监督进程作为 Linux
subreaper 收养并等待辅助进程退出，包含另起进程组的后代；所有后代确认退出后才持久化回收凭据。
启动授权必须先落盘再放行 worker。恢复时，只有确认从未授权启动，或取得绑定会话、启动随机值、
原 host epoch 和请求摘要的有效回收凭据，才能返回终态并释放资源。凭据缺失、损坏或不匹配，
信号、等待或落盘失败，以及监督进程自身失联，均保留待清理状态与资源占用，不以 PID 消失代替证明。
旧非终态和旧版本误写的 `FAILED/host_restarted` 会话同样保持待清理；正常历史终态及旧客户端
已确认关闭的账本不追溯补证，不能将这些历史记录当作新合同下的验收证据。
选择 Kubernetes 后端后，管理员在执行 profile 中配置固定镜像及 `external_host`；模型 host、
会话 worker 和评测消费者在同一 Pod 内使用 loopback HTTP/gRPC，不连接登记时保存的工作站
endpoint。host 启动命令由平台固定，客户端不能通过任务替换程序或降低整任务资源预算。
目标镜像必须重新通过真实观测/动作检查，证明绑定 image/profile；后续检查失败会撤销旧准入。
临时 token 和私有会话配置在回收后删除，不随产物发布。控制面与 Pod 的认证、TLS、共享存储
及故障处理见[Kubernetes 执行资源池](kubernetes-execution.md)。

同 Pod 协议支持不等于已经部署所有模型。仍需提供实际 runtime 镜像、权重和管理员 host 配置，
并完成目标镜像真实检查与任务验收；软件或 CPU 容器测试不证明 GPU 模型可运行。当前外部
本体范围仍为上述 LIBERO Panda，部署变化不扩大动作协议支持。

## 执行责任

各基准的版本化执行合同决定任务顺序、reset、初态、warmup、动作执行、终止与计分。
LIBERO 使用已确认的 VLA 协议，原生环境提供物理与 BDDL 成功判断；其余入口按对应原始 evaluator 执行。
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
该固定实例模板沿用内置三个 VLA 检查点的 v1 I/O 合同，不接受外部模型的 V2 integration
合同。Kubernetes 模式在目标镜像重新冻结 Python、评估代码、模型资格和资源身份，按摘要
暂存只读资产；策略与模拟器共置一个 Pod，控制面验证 trace、图像和合同后发布结果。
历史本机计划不可通过改写路径迁移。当前支持组合及前置条件以接口返回为准，不通过补图、
补动作或替换控制器掩盖不兼容。

结果、任务和源资源按引用管理删除；取消或服务重启必须先确认旧进程退出才释放容量。
CPU/RAM/显存/临时存储预算及本机合作式记账限制见[执行容量](local-execution-capacity.md)，
跨节点部署和验收边界见[调度审计](../design/scheduling-deployment-audit.md)。
