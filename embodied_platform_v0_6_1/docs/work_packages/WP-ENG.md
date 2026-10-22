# WP-ENG｜原生基准与环境执行

**责任边界：** 建立三个运行时族；TaskRuntime 为进程内接口，Worker 为协议边界；每个 Step 只能有一个物理推进 owner。

**本地阶段：** 原生benchmark固定自身运行时绑定，可移植任务只开放已验证组合。Isaac Sim目标为6.2.0，runtime版本与PhysX/Newton物理后端分别登记；旧6.1环境不覆盖。首版采用单环境TaskRuntime池，原生向量batch另经ADR与conformance。评测warmup不计max_control_steps，计分从预热后的obs[0]开始；随机/脚本动作只作为环境检查。详见主设计00.1、7章和8.1。

负责人：由工程负责人指派。接口审阅方：契约负责人＋相关调用方。

## 输入与输出

输入：主文档、机器契约、对应 Mock 与 fixtures。输出：生产实现、模块单测、契约测试记录、已锁版本与部署说明；不以本文的 Mock 代替生产实现。

## 可直接分配的开发任务

| 任务ID | 必须实现 | 依赖契约 | 完成条件 |
|---|---|---|---|
| ENG01 | 实现 Worker evaluate/generate/serve/describe/verify；先校验 RunSpec、证据、摘要，再加载资产。 | runtime_interfaces.py；RunSpec；第07章 | serve 无训练策略；资产缺失/摘要错为配置错误。 |
| ENG02 | 封装 LIBERO discovery、稳定任务键、BDDL 和固定初态，明确源码 commit；避免导入时交互配置。 | LiberoBenchmarkAdapter；第08章 | 同镜像两个任务；reset/观测/指令与参考 runner 对照 G04。 |
| ENG03 | 实现 NativeTransition、终止适配与 recorder 调用；注册 done、warmup、horizon、动作缩放。 | TaskRuntime.step；EvaluationProtocol | 外部一步只调用 native env.step 一次；不额外 sim.step。 |
| ENG04 | ManiSkill 与 Isaac Lab 保留原生初始化/控制/观测；分别声明 reset 能力。 | 共同 TaskRuntime；G05 | 三个后端各至少一真实任务，Vulkan/Kit 与 EGL 不混同。 |
| ENG05 | 实现 per-shard Actor、Protobuf 编解码、完整 batch 准入、命令账本与终态缓存。 | simulation.proto；embodied_mock/data.py 行为参考 | 所有 gRPC conformance 测试可替换 mocklookup 执行；部分副作用即 poison。 |
| ENG06 | 构建已锁依赖镜像和健康检查，GPU/驱动/图形资源由 profile 绑定；生产依赖不照搬合同 venv。 | deploy/Dockerfile.runtime；第12章 | 镜像 digest、SBOM、lock、资产清单和验证报告同时交付。 |

## 独立开发和自测

tests/test_data.py 适配真实服务＋G04/G05；CPU toy 不代表原生引擎通过。

## 联调交接包

提交所实现的接口版本、endpoint/启动命令、成功与失败样例、测试命令与结果、日志/trace 示例、仍受限的能力及其错误码。调用方用同一批 golden 样例验收；不得通过私聊约定未入库的字段。

## 变更处理

需求超出冻结契约时：提 ADR → 双方确认 → 修改规范源 → 重新导出 → 更新 Mock/fixtures/test → 双方升级。禁止只改实现或只改文档。


## Python 与原生 ABI 的交付要求

本包 Pydantic/FastAPI/测试版本属于合同工具环境，不能安装进旧版原生仿真环境。原生运行时只需遵循 wire/JSON 合同与轻量 runtime_interfaces.py；使用适合该 Python 的 gRPC/Protobuf 编译版本，并完成 G02 互通。出现无法共存的依赖时，应发布明确的新 RuntimeBundle（已验证升级，或经过独立契约评审的进程隔离变体），不得把安装冲突留给联调现场解决。


## 0.5 可移植任务增量（必须与原任务一起交付）

| 任务ID | 新工作 | 通过条件 |
|---|---|---|
| ENG-P01 | 实现共用任务核心及每后端的资产、状态、初始化和控制绑定；保持原生基准不变。 | 同一TaskRelease分别在目标三个后端通过P01–P04/P08；只有BackendAdapter推进物理。 |

输入：`docs/portability_spec.md`、`docs/migration_0_4_to_0_5.md`、`models.py`、`portability.py`、`runtime_interfaces.py`、`tests/test_portability.py`。本需求不包括多引擎联合运行或混合训练。共享任务逻辑、单次绑定和每后端证据三项均不能省略。


## 0.6 强制策略分离增量（取代旧的同容器策略假设）

| 任务ID | 必须实现 | 完成条件 |
|---|---|---|
| ENG-R01 | 移除被评测算法导入/权重读取，EvaluationRunner只用PolicyClient | 环境镜像可独立构建；新增算法无需重建它 |
| ENG-R02 | Describe/Open/Act/查询/Close与lockstep；响应身份、有限值、shape校验 | 缓存响应不重复step；错误epoch中断；原生成功规则不变 |

共同输入：`docs/policy_separation_spec.md`、`docs/migration_0_5_to_0_6.md`、`contracts/policy.proto`、双规格Schema、`tests/test_policy_separation.py`。先运行 `make policy-demo`；真实GPU/权限/协调器仍按验收门实现，不能把本机替身直接发布。


## 0.6.1打包规范增量

|任务|交付|验收|
|---|---|---|
| ENG-PKG01 | 选装生成包、依赖锁、构建/启动清单守卫 | 纯评测无插件，缺包错版提前失败 |
| ENG-PKG02 | create工厂与现有接口整合、只加载所选插件 | 无运行时安装，唯一物理推进 |

共同输入：generator_packaging_spec.md、generator_packages.py、两份新增Schema和tests/test_generator_packaging.py。
