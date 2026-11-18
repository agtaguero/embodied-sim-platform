# 原生策略 I/O

按具体 checkpoint、机器人、观测和动作语义登记组合。当前资格见[工程状态](../status.md)。

## 原生评测职责

```mermaid
flowchart LR
    E[锁定版本的原生 evaluator] --> B[对应 Benchmark 的策略接口]
    B --> T[独立进程通信]
    T --> P[匹配 checkpoint 的原生策略与预处理]
    P --> T
    T --> B
    B --> E
    E --> R[原生结果、案例与录像]
```

原生evaluator负责任务顺序、初态、reset、warmup、控制频率、动作执行、终止、成功判定和统计。
平台负责方案冻结、检查点与任务兼容性、进程监督、预算、取消恢复以及结果/案例证据关联。
策略调用接口保留各基准的原始语义，新增适配围绕算法侧和基准侧分别实现。

共享实现包括：

- [policy_rpc.py](../../local_platform/native/policy_rpc.py)：LIBERO/Simpler使用的有界数组传输、
  身份与请求序号校验。传输保留dtype、shape和数组字节；通信层没有图像缩放、额外reset或模型warmup。
  调用结果不明确时关闭连接，不在原RNG流上自动重发。
- [rpc_invocation.py](../../local_platform/native/rpc_invocation.py)：LIBERO/Simpler的独立策略与
  原生进程监督，包括启动握手、取消和退出清理。
- [policy_invocation.py](../../local_platform/native/policy_invocation.py)：RoboTwin/RoboCasa
  原生worker的嵌套策略生命周期。各基准保留自己的IO合同、官方策略包装与结果采集。
- ManiSkill直接调用原版PPO入口；RoboDojo调用锁定原生入口及匹配的策略运行时。
  当前没有强行将六个基准改为同一种策略方法签名。

## 当前登记的组合

下表说明接入边界。安装、READY、单次前向、完整执行、读回、原生流程等价和官方成绩可比
分别保存证据；任一项通过不会自动授予其余资格。具体任务/机器人/控制模式以冻结配置为准。

| 基准 | 匹配策略范围 | 观测与动作边界 |
| --- | --- | --- |
| LIBERO | π0.5-LIBERO登记五套件；OFT/GR00T仅LIBERO-10 | 原生metric的两路相机与Panda状态、七维原生动作；保存初态与原版warmup/评分循环。基准默认图像配置与模型作者配方分别核对 |
| RoboTwin | 对应Aloha-AgileX的原生π0.5检查点 | 头部、左腕、右腕三相机；左臂6维/左夹爪/右臂6维/右夹爪。观测关节字段是原生drive target，不能改称实测qpos；动作是原生绝对关节目标 |
| RoboCasa | 对应PandaOmron的原生π0.5检查点 | 三相机、16维状态；12维动作包含末端、夹爪、底盘、躯干及控制模式。target迁移测试不冒充target微调检查点成绩 |
| ManiSkill | [七任务默认方案](../benchmarks/maniskill.md#默认视觉评测)选择已登记的视觉模型，按任务声明覆盖范围。PPO 另有专用参考方案 | 原生传感器 RGB、本体及允许的目标字段。动作按任务的原生控制器和维度执行，模型单独声明动作映射。PPO 参考方案沿用原生扁平 state |
| SimplerEnv | 部署登记的视觉策略，Google Robot 与 WidowX | 接收原生 RGB 和任务语言，适配器转换对应机器人的动作。原生 evaluator 执行控制周期、子任务推进与终止 |
| RoboDojo | ARX-X5 双臂 π0.5，三个评测 seed 共用所选检查点 | 原生三相机、双臂14维关节语义与action chunk；每个配置与 seed 独立启动策略进程，回合内和回合间连续消费该 seed 的随机流 |

输入字段、单位、坐标系、夹爪方向及chunk消费时序必须使用对应基准合同。
例如RoboTwin的14维关节目标不能复用LIBERO七维末端增量，RoboCasa的底盘/躯干不能补零后宣称等价。
原生控制器自身的裁剪、饱和或目标保持行为属于原生流程；平台不另造未声明的动作变换。

相机缺失、机器人或控制模式不匹配时拒绝该组合，不补黑图、不用另一相机冒充必需视角。
官方策略自身定义的resize、归一化、padding和后处理应保留其原始顺序，并在适配验证中核对。
reset、RNG作用域、action chunk与重试规则由各原生合同锁定，不用统一的“每回合重设seed”代替。

可直接核对的实现入口：

- [LIBERO合同](../../local_platform/libero_execution/contract.py)与[原生metric桥](../../local_platform/libero_execution/reference.py)。
- [RoboTwin IO](../../local_platform/robotwin_execution/io.py)及[原生双臂执行](../benchmarks/robotwin.md)。
- [RoboCasa IO](../../local_platform/robocasa_execution/io.py)及[原生执行](../benchmarks/robocasa.md)。
- [ManiSkill原生PPO](../benchmarks/maniskill.md)、[Simpler Visual Matching](../benchmarks/simpler.md)。
- [RoboDojo合同](../../local_platform/robodojo/contract.py)、[原生入口](../../local_platform/robodojo/native.py)
  与[接入边界](../benchmarks/robodojo.md)。

## 仍由其他功能使用的共享语义

`integration/schema.py`、`integration/wire.py`、`integration/bindings.py`、
`integration/checkpoint_mapping.py`及`models/policy_runtime.py`还承担资源固定实例评估、共享策略调用与历史记录等职责。
[资源评估服务](../../local_platform/resource_evaluation/service.py)仍通过现有队列和策略会话执行，
因此不能仅因旧Benchmark新建入口退役就删除这些共享依赖。

这些接口中的`robot-observation.v1`、`robot-action.v1`和gRPC `PolicyInferenceV2`
保留自己的单位、参考坐标、身份与动作序号检查；其可表达范围不自动扩展新版原生兼容矩阵。
当前方案版本、官方/自定义差异与统计口径见[协议目录](model-evaluation.md)。
不得静默修改上游RoboDojo脚本或相机实现来取得通过；不兼容、未运行和失败证据应保留真实状态。
