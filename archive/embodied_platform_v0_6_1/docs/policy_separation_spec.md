# 首版强制策略／引擎分离｜执行规范 0.6.1

日期：2026-10-22。本文是主设计的详细接口说明。HTTP/JSON 字段以 `models.py` 及生成的 OpenAPI 为准；策略 RPC 以 `contracts/policy.proto` 为准。示例和 Mock 不表示真实模型或集群已经实现。

## 1. 不可回退的架构决定

所有被评测策略从首版起均通过独立策略运行时执行。环境镜像不打包被评测算法实现、用户检查点或算法专用预处理；不保留 `IN_PROCESS` 生产模式，不在 RPC 失败时回退到本地策略。引擎原生框架本身依赖 PyTorch 不违反此边界，禁止的是被评测模型的耦合，而不是某个通用库名。

默认拓扑为一个环境 Job 和一个专用策略 Pod；二者作为同一平台 attempt 的工作负载对管理。环境 Pod 内保留 EvaluationRunner，它只调用轻量 PolicyClient。PolicyServer 在独立 Python/CUDA/JAX/PyTorch 环境中加载模型。一台机器上可以运行这两个 Pod，节点放置和设备分配按 profile 验证。首版不提供跨项目共享常驻模型服务，也不引入第三个逐步协调服务。

每次生成作业／训练会话仍固定一个引擎，恢复不更换。原生评测不移植引擎。训练时推理和参数更新仍归训练平台；不创建本方案的评测 PolicyServer。数据合成仍用注册专家脚本、规划器、示范扩增器；它们和任务控制器不等于“被评测策略”，本次不强制把这些工具也拆成网络服务。

## 2. 谁拥有哪一段处理

| 组件 | 唯一职责 | 禁止事项 |
|---|---|---|
| EnvironmentAdapter | 原生观测到固定 IOProfile：字段、相机方向、坐标、单位；原生 reset/step | 不能做模型专用 resize/tokenize/归一化，不读取检查点 |
| EvaluationRunner | 驱动 episode，发送逐控制步观测，检查动作，单次 env.step，记录/判分/提交 | 不缓存预测 chunk，不对返回动作再次模型反归一化 |
| PolicyServer | 加载固定模型；每 episode 状态、模型预处理、历史、推理、chunk 调度、输出转换 | 不访问隐藏目标/成功真值，不推进物理，不更新模型参数 |
| Remote PolicyClient | TLS、身份握手、序列、超时查询与原请求重放 | 不把重试响应解释为第二个动作，不自动更换服务器身份 |
| Controller | 解析兼容配对、资源预算、创建/停止两个负载、颁发受限连接身份 | 不转发逐步观测，不把“Pod Running”直接当作模型可用 |

Engine → Policy 的观测是 IOProfile 规定的原始张量，图像默认原始 UINT8，无有损压缩；只做环境规范化，不做模型处理。服务侧返回的是一个控制周期的 `ENVIRONMENT_COMMAND`，为 IOProfile.action 指定的 FLOAT32 数组。模型反归一化只在策略侧执行一次；原生环境控制器仍按其已注册语义缩放一次。

通过 `Act` 每个控制周期传一帧，即使该周期只是消费上一次预测的 chunk。这样策略侧历史不会漏掉中间观测。模型可以预测 H 步、只执行前 K 步；K 步以后用最新完整历史重规划。批量预测优化是后续内部优化，不改变逐 episode 的顺序合同；0.6 线协议每个 Act 只包含一个环境，不假装已经支持动态 batching。

## 3. 发布对象与准入

新增目录对象：

- `PolicyRuntimeRelease`：固定策略镜像 digest、软件版本、RPC 版本和允许的策略适配器。
- `EvaluationExecutionProfile`：绑定一个环境 CompatibilityProfile、一个 PolicyAdapterRelease、策略运行时、策略资源和 IO；另规定放置、启动及推理预算。
- `RemotePolicyBinding`：在环境 RunSpec 中冻结配对、模型 ID／manifest 摘要和 policy_epoch；不包含模型文件引用。
- `PolicyWorkerSpec`：策略侧工作规格，包含检查点、配置与归一化的 ArtifactRef，并绑定环境 RunSpec 原始字节摘要。
- `PolicyResultIdentity`：正式 episode 结果携带模型、策略镜像、算法适配器、配对与 epoch。提交服务与冻结计划核对。

环境 `RuntimeBundleRelease.policy_adapter_ids` 删除。算法兼容关系不再塞进引擎镜像。控制面根据“环境 profile＋模型适配器”找到唯一的已发布配对；缺失返回 `POLICY_EXECUTION_NOT_REGISTERED`，多个候选返回 `POLICY_EXECUTION_AMBIGUOUS`。不能随意挑 latest。相同模型覆盖一个套件的全部成员后才能创建评测。

新增一种算法只需发布策略镜像、适配器、模型验证和各环境 IO 配对证据；不因算法新增而强制重建所有环境镜像。但线协议一致不等于机器人/相机/动作兼容，配对验证仍必须执行。

## 4. 内部管理 API

外部 `POST /v1/projects/{project_id}/evaluations` 仍只提交 `benchmark_release_id` 与 `model_id`。新增内部路由：

| 路由 | 调用身份 | 语义 |
|---|---|---|
| GET `/internal/v1/attempts/{id}/run-spec` | 环境执行端 | 只返回环境规格与远程模型身份，不返回检查点引用 |
| GET `/internal/v1/attempts/{id}/policy-spec` | 策略工作负载 | 返回该 attempt 的 PolicyWorkerSpec |
| POST `/internal/v1/attempts/{id}/policy:connection` | 已领取有效 fence 的环境端 | 返回 endpoint、TLS 名称、短期令牌、policy 身份和环境规格摘要 |
| POST `/internal/v1/attempts/{id}/policy/artifacts/{artifact_id}:authorize-download` | 策略工作负载 | 只授权本工作模型的 weights/config/normalization/schema；拒绝案例、隐藏状态和其他项目产物 |

连接请求使用 `fence_token`。生产令牌由受验证 workload identity 换取，绑定 project/run/attempt/shard/policy_epoch、环境 instance_id 和 lease_generation，过期不晚于实例租约。服务在接受变更前验证当前 scope 与租约代次；不能仅检查静态 bearer 字符串。Controller 必须拒绝未就绪、已取消、已终态、旧 epoch 的授权。Mock 中 `dev-policy-worker` 与 `dev-policy` 仅是本机替身，没有模拟完整 workload identity、TLS 和凭证刷新。

长期保存的 spec 不包含短期 token 或预签名 URL。配置分成两个独立 ConfigMap／artifact，分别挂载到两个 Pod，环境侧没有策略侧挂载或检查点读权限。目录的可信模型配置 Schema 与用户实际模型配置不是同一份文件。

## 5. gRPC 策略协议

服务：`embodiedpolicy.v1.PolicyInference`；协议 `1.0.0`。不修改环境的 `embodiedsim.v1.SimulationDataPlane` 四个 RPC。

| RPC | 必要输入 | 返回与时序 |
|---|---|---|
| Describe | scope：project/run/attempt/shard/policy_epoch | 固定模型/manifest、runtime、adapter、IO、execution profile、消息/上下文上限；与预期逐项一致后才能开 episode |
| OpenEpisode | scope、env_id、episode_id、policy_seed | context_id 和当前 next_inference_seq；同 key 同 seed 不重复清空；不同 seed 冲突；已关闭 key 不复活 |
| Act | context_id、episode、inference_seq、control_step、白名单观测、语言上下文 | 当前周期的环境命令，原请求摘要、绑定身份、chunk_id/offset；也可能返回 IN_PROGRESS 或确定业务错误 |
| GetActionResult | scope、context、episode、inference_seq | NOT_SEEN / IN_PROGRESS / COMPLETED / EXPIRED，不进行推理或物理操作 |
| CloseEpisode | scope、context、episode | 清理历史/chunk/隐藏状态；重复关闭幂等；在途 Act 时先返回 BUSY |

Tensor 使用小端、C 连续、BOOL/UINT8/INT32/INT64/FLOAT32/FLOAT64。BOOL 是每元素 1 字节 0/1，不允许 object/pickle；数组维度、字节数、dtype、字段名全按 IOProfile 验证；最大整个报文 32 MiB（可由配对资源上限降低）。它不携带环境的 raw info、奖励、success 或私有状态。两个 proto 采用独立 Tensor 类型但相同字节布局，避免强迫策略框架依赖环境 RPC 包。

首个 scored observation 的 control_step=0、inference_seq=1；此后 seq=control_step+1。warmup 在打开策略 episode 之前由冻结协议执行；没有声明的 warmup 禁止擅自添加。失败／结束观测归旧 episode；若不再产生动作，不调用额外 Act。

### 请求身份与重放

一个 context 只允许一个在途 Act，不为第二个命令排队。提交前校验全部输入；失败不消耗序号。接收后记摘要和 IN_PROGRESS，历史更新、RNG、chunk 消费属于一个逻辑命令。

指纹规则：复制 ActRequest、清空 header.request_id，按 observation.name 排序，保留其他全部字段（包括 scope、episode、语言版本），按 Protobuf deterministic serialization 计算 SHA256。request_id 只追踪。重复名称拒绝。

同序号同指纹返回缓存或 pending，不再次调用模型、不再次消费 chunk；同序号不同指纹返回 `INFERENCE_SEQUENCE_CONFLICT`。至少缓存最近一个完成响应，直到下一个命令被接受；旧序号保留摘要账本直到 epoch/episode 结束，受 max_episode_commands 限制。缓存过期不重新预测旧帧。

采样 RNG、历史和隐藏状态按 episode 隔离；同 case 的计划 seed 不因 attempt 次数改变。重放返回原动作，不是凭 seed 重新执行一次模型。独立 episode 的相同种子仅保证配置相同，不承诺所有 GPU 实现位级一致。

### 客户端断线与策略故障

| 情况 | 环境端必须做什么 |
|---|---|
| Act deadline 超过 | 保留原请求与序号，暂停物理推进，GetActionResult 查询 |
| COMPLETED | 校验身份和形状后只应用一次动作；重放响应不二次 step |
| NOT_SEEN，scope/epoch 仍相同 | 仅重发相同原请求 |
| EXPIRED 或 policy_epoch 改变 | 中断当前未完成 episode，不猜测动作，不接续原状态 |
| 确定模型异常／非法动作 | 标为 POLICY_ERROR 的有效失败，不通过基础设施重试刷成功 |
| Policy Pod/环境 Pod 丢失 | 停止配对并换 attempt、policy_epoch；保留已提交结果，未完成案例重新 reset |
| 网络／GPU 状态不明 | 记基础设施中断，按协议有界重试；不能立即算策略失败 |

不使用 gRPC hedging；禁用应用透明重试，按命令合同恢复。gRPC deadline 不保证已经开始的工作回滚，服务必须自己维护被接受的工作生命周期和缓存。[S06][S11]

## 6. 预处理与动作序列的唯一归属

策略服务在首个 Act 把 reset 首帧填满 H_obs 历史；以后每个成功接受的 Act 追加一次当前帧。预测 `[H, Da]` 后服务保留队列，每周期返回其中一个已变换的环境命令；预测只在队列执行 K 步后或上下文变化时触发。环境 Runner 既不保存预测队列，也不自行再推理。

language.context_version 变化时按固定 PolicyIO 清空历史与剩余 chunk；指令文本变化而版本不变拒绝。关闭／重置后不能复用旧队列。模拟器原生控制器内部的缩放与模型训练归一化是两种不同变换，必须各在登记的位置执行一次。

吞吐优化不得改变这些语义。首版故意牺牲一部分 RPC 带宽以保证任意历史策略都能收到所有控制帧；后续若支持 PredictChunk，必须另定义观测回补、调用时刻和 chunk 确认，而不能静默跳过中间帧。

## 7. 配对调度、资源和结束

生产 Reconciler 的确定流程：

1. 校验全套成员与唯一配对，固定两个镜像 digest、模型 digest、IO、计算预算；在同一数据库事务中预留两侧总资源并写 outbox。
2. 使用稳定名称创建 Policy Pod、精确 selector 的 Service、NetworkPolicy 与两侧独立配置。Policy Pod 完成受限权重加载和独立预热后 ready，不读取正式测试案例预热。
3. 创建环境 Job 或先创建后等待 ready。环境领取唯一实例租约，然后取得短期策略连接授权，Describe 核对身份；所有条件满足才进入 scored episode。
4. 运行期间分别观测模型加载/计算/排队、通信、物理/渲染时长。默认 lockstep：等待动作时仿真时间不推进，禁止上一动作/零动作兜底。真实时间延迟评测属于另一个协议。
5. 每条 episode 由环境端唯一评分并提交 PolicyResultIdentity。Policy Pod 不写成绩或任务成功判断。
6. 完成／取消／任一侧不可恢复失败：关闭上下文，终止两侧，删除 Service/短期 Secret，释放预留。Reconciler 周期清扫孤立策略 Pod，不能只依赖 Job TTL。

`render_pair.py` 生成环境 Job、策略 Pod、两个 ConfigMap、一个 Service 和一个 ingress NetworkPolicy。它不实现上述 Controller。默认 `PREFER_SAME_NODE` 是偏好，不是必须；`REQUIRE_SAME_NODE` 在资源不足时只能排队或失败，禁止悄悄改变 profile。Service 绑定本 attempt/policy_epoch 的专属 Pod，不随机路由多个有状态服务器。

普通 K8s 调度不提供本设计两个工作负载的原子分配保证。本方案的配额预留只是控制面账本，仍要处理只调度成功一侧的情况；启动预算耗尽后清理双方，避免占着显存永久等待。以后可接入集群已有批调度能力，但不作为首版新依赖。

两侧 GPU 按独立 ResourceProfile 申请。若环境申请1张、策略申请1张，普通独占模式的配额合计为2张，不是两个容器自动共用1张。[S15] 只有经验证的 CPU 环境 profile 或共享设备 profile 才能改变资源形式；禁止临时 CPU fallback。GPU time-slicing 不提供显存和故障隔离，不能把它当作免费的隔离方案。[S16]

模型加载/编译不计入正式推理预算；ready 前必须完成协议规定的预热并重置随机和上下文状态。`rpc_wait_timeout_ms` 是单次等待时间，`max_prediction_compute_ms` 是模型计算约束，`recovery_deadline_ms` 是未知结果的恢复窗口，三者不可混用。当前 CPU Mock 未实现真实 GPU 计算 watchdog 或集群资源预留。

## 8. 原生基准不被改变

LIBERO 继续在环境侧调用原生 OffScreenRenderEnv、固定初态、控制器、成功判定；只把原先本地 policy.predict 换成远程 Act。原生 done 的版本特定映射和 horizon 不因分离改变。ManiSkill 和 Isaac Lab 也遵守这一原则。

公开 OpenPI LIBERO 示例把 runtime 和 openpi_server 分开，说明分离依赖环境是一条实际使用的路线。[S17][S18] 本平台使用自己的 gRPC/episode/retry 合同，不声称直接兼容 OpenPI 的 websocket；POL 负责将算法的原生推理接口包装成 PolicyServer，且通过相同 IO golden 测试。

## 9. 安全和状态归属

环境端有案例／资产和结果写权限，策略端有该检查点读权限；两者不共享项目全桶凭据。双方 TLS 校验身份。请求授权不只靠可猜测的 run_id；scope 错误首先拒绝，不回报 NOT_SEEN 误导客户端重放。正式资源绑定身份由控制面和实际 Pod spec/status 共同核验，不信任服务自报的 image 字符串。

PolicyPod 任意重启必须换 epoch；不透明重载到原 URL 后继续旧上下文。旧服务器即使仍运行也没有新 attempt 的 token 和有效提交租约。环境 Job 的重复 Pod 必须先竞争唯一 claim；没有有效实例租约不能 OpenEpisode。每个请求的租约授权验证由生产服务实现，Mock 明确仅有静态 loopback 测试令牌。

## 10. 开发完成门

| 门 | 独立验收 |
|---|---|
| SP01 | 两个独立进程/镜像，环境没有被评测算法模块或权重读取权限 |
| SP02 | 新算法只更改策略发布物及配对目录，环境镜像 digest 保持不变 |
| SP03 | Describe 检测错误模型/IO/runtime/epoch；两侧规格摘要不一致立即失败 |
| SP04 | 同一 episode 的 Act 重试不重复更新历史、消耗 RNG/chunk，环境不重复 step |
| SP05 | 每步收到观测；history/chunk/语言版本在多 episode 中互不污染 |
| SP06 | 策略/环境崩溃、响应丢失、重复 Job、过期租约、取消竞争不重复评分 |
| SP07 | 两资源预算、GPU独占或共享配置、启动超时和孤立 Pod 清理在目标 K8s 验证 |
| SP08 | 原生参考 runner 和远程路径的固定 IO/动作/指标对照，容差和随机设置明确 |
| SP09 | 实际模型加载、预热、GPU看门狗、TLS/OIDC/工作负载身份独立验收 |
| SP10 | 原生评测、可移植合成、训练会话全部回归；训练不创建 PolicyPod |

CPU Mock 可以覆盖 SP03/SP04/SP05 的协议部分及 SP01 的本机不同进程演示；不能替代真实镜像、集群、策略或安全验收。


## 11. 来源定位

[S06][S11] 为 gRPC deadline/retry 官方说明；[S15] 为 Kubernetes GPU 调度；[S16] 为 NVIDIA GPU time-slicing；[S17][S18] 为 OpenPI LIBERO compose 和 remote inference。完整链接在主文档第16章。它们支持基础行为与既有实践，不表示本平台已完成兼容认证。
