# RoboCasa 原生执行与恢复边界

RoboCasa原生平台已完成本轮有界本地验收并在main启用。`c09e5a2` 下run5的新资格、
真实取消/重启/恢复、完整计划定义、组合比较和页面检查通过；两个完成案例均为
450步正常失败，5步取消历史独立保留。重放374步实际触发一次同状态图像重读，
最终仍满足整条transition严格相等。

完整回归7468项通过、3项跳过，2项源码补测通过。main使用长期binding配置，新
资格 `f70a706d965e41a8` 为READY；9库旧schema/行及4个旧READY保留核对、页面
21次GET检查通过。READY只代表原生输入与真实前向通过，不代表任务成功或全量成绩。
run3历史成功、run4严格恢复失败及修复前资格保持原样，不复用旧身份替代当前验收。
当前证据见[平台验收](validation/validation-robocasa-platform-acceptance-20261102.json)，
首批范围与后续阶段见[总体收口](validation/validation-first-three-local-closeout-20261102.json)。

## 固定执行条件

`robocasa-target50-pretrain.v2` 和 `robocasa-target50-target.v2` 各包含 50 项任务、
每项 50 个原生 reset 位置，共 2500 个案例。每个执行种子独立成流，流内严格按
官方任务顺序和连续 slot 前缀执行。horizon 使用固定的官方注册值，不缩短失败
回合来加快验收；耗尽时间或动作预算属于中断，保留同一个未完成案例。

本体为 PandaOmron，控制频率 20 Hz，保留移动底座与升降轴的全部 12 维控制。
输入保留原生 16 维状态、三路 256×256 RGB 和任务指令；Gym 已调整图像朝向，
平台不再翻转。π0.5 每次预测 50 个动作，只执行前 5 个，再读取当前观察重新预测。
成功立即结束；未成功须执行到官方 horizon 才计为普通任务失败。

每个种子只在首任务构造前初始化一次全局 NumPy 随机流；每个任务仍使用该种子
构造自身环境随机流。Gym 构造时的第一次 reset 丢弃，slot 0 使用随后显式 reset。
原生 reset 内的十个控制周期属于原生 settling，不额外添加等待动作或占用评测
horizon。模型初始 JAX key 为 0，跨回合和任务连续推进，episode reset 不重新播种。

评测的场景/物体 split 与训练示范是否发布相互独立。官方未见任务即使只有 target
示范，也允许在 pretrain 场景评测；不能用 `dataset_splits` 拦截。实际安装上的
两套 50 任务元数据预检查，以及 `ArrangeBreadBasket/pretrain` 的原生建场景和
五步边界验证已通过，见[拆分修复验证](validation/validation-robocasa-scene-splits-20261102.json)。
此拆分探针本身不代表完整计划或官方 checkpoint 回合已经执行；有界真实回合另行记录。

固定公开权重是 pretrain multitask checkpoint；不能将其在 target 场景上的迁移
测试称为官方 foundation finetuning 成绩。参考管线一致性保持 `NOT_VERIFIED`，
直至取得适用的完整对照证据。

## 持久化与中断恢复

`RoboCasaLedger` 将执行 ID、种子、完整计划/协议、模型和运行时摘要绑定为不可变流。
事务只允许领取当前案例；token 包含 owner、epoch 和独立 nonce，旧回调不能推进
新尝试。相同请求幂等返回，改动同一幂等键的内容会被拒绝。

每次尝试的初态、连续动作、最终状态使用独立 JSON/JSONL 文件。文件先刷盘，
再将相对路径、长度和 SHA256 写入账本。已存在文件不覆盖；读取时先核验整份
字节摘要。每步证据包含输入/输出观察、实际执行动作、推理 chunk/RNG、物理状态
和环境随机流摘要。成功与正常失败才推进案例；取消、运行异常和预算耗尽保留游标。
原生调用已发出但未返回时，分别记录尝试次数和已返回步骤，不假定动作未生效。

恢复按以下顺序进行：

1. worker 取得账本旁的流锁和产物根锁，两把锁均继承给策略子进程。旧进程仍持锁
   时拒绝恢复。首次绑定的产物根不可通过更换目录绕过。数据库状态或等待超时不作为
   进程退出证明。
2. 对未结束尝试，只有显式 `resume` 才撤销旧 token。磁盘上的孤儿结果不自动记为
   完成；同一案例会在状态重建后重新执行。
3. 新原生进程从该种子流起点开始，逐个重放所有已完成回合的实际动作。每次 reset
   和每步返回的观察、物理状态及 RNG 都与原证据严格核对。仅动作后已知三相机SHA
   为唯一差异时可按下述规则有限重读；其他差异立即阻止继续。
   不采用只 reset 跳过前缀，也不声称 XML/平坦状态可以恢复中途控制器或接触状态。
4. 前缀一致后才启动全新策略进程，恢复最后一个已完成回合的模型 RNG，并从未完成
   案例边界继续。已完成回合不重复调用模型推理，也不重复计分。

重放计入本次 worker 时间和动作预算。若重放已耗尽预算，不启动模型或领取下一
案例。长流重建可能较慢；在获得等价性证据前，不以未经验证的快照捷径替换它。

EGL 无头硬重置使用 `robocasa-egl-hard-reset-cleanup.v1` 生命周期适配：在官方
重置创建新模拟器前，先关闭旧 viewer、绑定旧渲染上下文并调用已有销毁入口。
弱引用确认旧 renderer 已释放，否则停止 worker，避免旧上下文延迟析构破坏
新上下文的渲染资源。此适配只作用于固定版本的 `mjviewer` 无头硬重置路径；
种子、动作、相机、控制频率与官方 settling 步数不变，适配版本及源码计入身份。
重放动作后的严格比较失败时，结果额外记录 `reconstruction_error`：案例、步数、
首个差异的 JSON Pointer、叶子类型及规范 JSON 摘要，最多 2 KiB，不复制观测数组。
旧失败与因果诊断见[生命周期验证记录](validation/validation-robocasa-render-lifetime-20261102.json)；
修复前的 READY 和运行结果不能作为修复后身份的验收。

渲染身份保存有效默认值：缺省 `MUJOCO_GL` 为 `egl`；EGL 模式中缺省或空串
`PYOPENGL_PLATFORM` 按固定上游行为记为 `egl`。请求仍保留原始环境值，非空的
显式选择不被覆盖。这样首次 EGL 导入补全环境变量后，同一 worker 切换任务仍能
匹配预先冻结的身份。两任务同进程原生检查见[身份验证](validation/validation-robocasa-renderer-identity-20261102.json)。

动作重放后仅有三路已知相机的 SHA 不一致时，允许最多两轮原地 RGB 读回。
每轮复用当前上下文，不推进仿真、不更新原生观测缓存、不调用模型；完整积分状态、
物理状态、随机流、控制器目标/插值器、计数和上下文身份须在每路渲染前后完全相同，
异常路径也检查。相机集合、尺寸、类型或任何其他字段不同均不适用。
最终仍要求整条 transition 严格相等，否则停止恢复；正常执行、reset 和动作前
观察不使用此路径。读回受取消及墙钟预算约束，不增加原生动作数；结果记录实际
次数、前 32 条诊断及完整事件摘要链。实现与版本计入新资格身份，不修改旧证据。

## 独立 worker 与后续部署

内部入口为 `python -m local_platform.robocasa_execution.worker --request <文件>`。
请求使用 `robocasa-stream-request.v1`，只接受已有账本绑定、固定模型/运行时及
有界预算，不能提交任意命令、模块或工厂。worker 本身不授予 READY。
模型仅通过固定的独立策略模块运行；模型进程启动前持久化 gate，启动后记录
PID、启动时间、boot ID 和独立 session，清理仅针对明确归属本次执行的进程。

结果和进程登记保存在产物根的 `.worker-invocations/<id>/`，案例证据引用使用相对
路径。每次队列运行还保存自己的 `processes.json` 监督指针和不可覆盖的结果指针，
外层进程据此回收原生、模型和待启动 gate，确认退出后才释放计算容量。
运行时、权重、账本及产物目录由服务端配置，代码目录不承担业务持久化。
环境解释器允许虚拟环境 `bin/python` 的最终符号链接，保留虚拟环境路径确定
`sys.prefix`，同时核对真实可执行文件摘要；其他证据路径拒绝符号链接和越界。

本地锁与 SQLite 要求同一可正确执行文件锁的持久化文件系统。它们为单机独立
worker 和恢复提供边界，不等同于已实现 Kubernetes 多节点协调。后续容器化仍需
挂载持久卷、部署外层资源协调和进程监督；迁移运行时路径后须重新冻结与验证身份，
不能改写旧摘要继续使用旧资格。worker 内时间预算是协作式检查；平台外层监督
按硬期限终止阻塞的引擎调用，回收后再释放容量。

## 模型资格和平台入口

服务端 `settings.json` 的 `robocasa_execution` 配置明确指定 `binding_path`、
`native_python`、`model_python`、`native_source`；可设置 30–3600 秒的
`validation_timeout`。不通过 HTTP 接收解释器、模块或权重路径。
资格流程在共享计算租约内先读取新鲜原生三相机和 16 维状态，关闭环境，再执行
官方 checkpoint 的真实 50×12 前向。READY 只代表该前向及输入身份通过，
不代表已经完成原生控制回合或取得 benchmark 成绩。

API 前缀为 `/api/robocasa-executions`：

- `GET /options` 与 `GET /` 读取模型、协议计划和已有执行，不构造引擎。
- `POST /models/validate` 提交资格验证；`GET /models/{id}` 读取状态，
  `POST /models/{id}/cancel` 取消验证。
- `POST /preview` 检查冻结计划和模型，独立解释器只检查原生安装元数据；
  `POST /` 固定执行定义，支持 `Idempotency-Key`。
- `POST /{id}/streams/{stream_id}/execute`、`resume`、`cancel` 排队、显式恢复
  或取消种子流。请求预算分别为 `case_budget`、`action_budget`、`wall_seconds`，
  默认 1 个新案例、20000 次原生动作、1800 秒。重放也消耗动作和时间预算。
- `GET /{id}/streams/{stream_id}/attempts` 分页展示全部尝试；详情展示核验后的
  初末状态、逐步摘要和可选的六张首末相机图。原始图像从实际观测保存，不生成替代图。

元数据预检查冻结 `preconstruction` 身份；worker 在构造前重新核对，并在构造后
验证实际机器人、控制器、相机及拆分条件。预检查不会赋予原生资格。
模型仍属于 `pi05-libero` 算法，使用 `robocasa-pandaomron-pi05.v1` 专属执行身份；
通用单臂推理、固定实例和数据生产选项排除此身份，防止把 12 维移动机械臂动作
送进七维单臂适配器。前端仍只有 π0.5、GR00T N1.7 和 OpenVLA-OFT 三个算法入口。
