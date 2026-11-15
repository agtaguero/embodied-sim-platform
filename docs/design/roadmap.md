# 后续工作

本页仅记录未完成范围。当前实现和验收边界见[工程状态](../status.md)。
已完成的设计与修复从待办删除，通过 Git 查询，不继续追加阶段流水账。

## 近期：新身份下全面重测

1. 核对保留的固定环境、官方源、模型及绑定输入，在新实例登记模型并重新验证前向。
2. 准备独立 LeRobot 导出环境。对每个当前合成配方执行 NATIVE_VALIDATION，核对成功轨迹、
   来源划分、官方写入/读回后登记新证据；RoboCasa MimicGen 逐项检查，不沿用旧通过状态。
3. 六个基准分别完成原生输入/动作核对、参考流程对照及完整冻结预算；检查失败、取消、回收、
   数据与录像读回。Simpler/RoboDojo 的跨进程数值差异需重新定位，不用放宽阈值代替解释。
4. 通过真实页面检查资产→计划→执行→数据/报告全链路，以及窄屏、长文本和各终态显示。
   软件回归、前向通过和短回合不能代替这些验收。

## 功能范围

| 方向 | 下一步与验收边界 |
| --- | --- |
| 资产、场景、任务 | 在现有固定版本、引用和 MuJoCo 组合基础上按真实需求扩展格式/引擎；每个组合独立做原生检查，不把目录登记当作可执行 |
| 模型评测 | 保持基准掌管任务、reset、动作、终止和计分；平台管理计划、资源、证据及对比，新增模型/本体绑定单独验证 |
| 数据合成与管理 | 只扩展有上游依据的专家、回放和官方扩增；保持源家族与划分，组合/导出不产生新的原生成功证明 |
| 在线训练对接 | 外部训练平台负责推理、优化与模型；本平台提供创建/reset/step/关闭、批量观测和动作反馈。实施前核对对方协议、奖励归属、终态与自动 reset 语义；先单机再扩展并行规模 |
| PICO 遥操 | 先明确设备型号、SDK、目标机器人、映射/标定及图像传输；头显内视觉反馈是必要范围。控制/录制/重置边界分别验证，实机验证连接、延迟、断联及完整示范；现有自动输入不代替硬件验收 |

在线训练不接管离线训练与训练算法；模型更新在训练侧完成。遥操采集分别记录设备请求、
控制命令、真实观测和人工标签，人工标记不覆盖原生结果。可选手部追踪/动捕按后续需求确定。

## 工程演进

调度与容器化按[部署差距](scheduling-deployment-audit.md)推进：可变资源声明、本地统一队列和预算、
执行器合同、Kubernetes 资源及共享作业存储。单机双卡不是通用能力上限。
CI 尚未启用；需要时配置工作流与权限。控制面可安装包在确需分发时再设计，避免改变现有多环境安装行为。

优先实现明确需求。不要为假设故障增加兼容层、隐式降级或重复重试；必要回退必须对应实际支持场景，
有清楚的失败结果和验证。迁移完成后移除旧入口与临时恢复路径。

## 代码整理（2026-11-15 评审）

现行身份均待全面重测，修改受执行身份约束的代码此时不增加验收成本；以下第一组应在正式重测开始前完成，
否则重测后会再次冻结。执行清单的 native 闭包已自动绑定并有测试，下列为剩余事项。

重测开始前：

1. **Provider 身份影响面**：78 个 provider 中 73 个的 sources 绑定其他 provider 的模块
   （`robocasa_mimicgen` 被 41 个引用，`native_maniskill` 27 个，`native_ppo_ee` 7 个）；
   11 个 PPO、12 个回放 provider 各共用一个 `config/generation/maniskill-*-profiles.json`。
   共享代码移入明确的共享包，参数表按 provider 拆分，增加测试禁止 provider 互相引用，
   使[登记与执行身份](../guides/generation-providers.md)的隔离要求成立。
2. **ManiSkill 家族收敛**：回放与 PPO 的 24 个包仍有 8,999 行；回放 runtime 的控制器类型检查已分叉
   （5 个比较类对象，6 个只比较类名）。统一到 `generation/maniskill_shared/` 与参数表。
   MimicGen 冻结源 Git 校验仍有 3 份（`robocasa_mimicgen_runtime.py`、`robocasa_mimicgen_drawers/runtime.py`、
   `robocasa_mimicgen_tasks_runtime.py`）。
3. **执行清单全闭包**：非 native 依赖仍由各清单手写。需先定边界：分派模块的函数内导入使全闭包对每个
   provider 都过度近似；RoboCasa 模型清单通配 `robocasa_execution/*.py`，LIBERO 绑定 `models/control.py`
   等控制面文件；串行 preflight 依赖模型资格覆盖策略代码；资源评估、场景组合、组合任务与资产检查 worker
   的清单尚未纳入闭包测试。
4. **容量上限**：`cpu_slots` 的 SQLite CHECK 只允许 1/2，GPU 最多 2 张，空闲显存门槛固定 2048 MiB；
   按[部署差距](scheduling-deployment-audit.md)改为配置，宜在新实例建库前完成以免迁移。
5. **代码卫生**：per-file-ignores 隐藏 81 个未用导入与 2 个未用变量（如 `native/policy_protocol.py`；
   `generation_control/display.py` 计算的 `expired` 未使用，需确认 TTL 是否只标记 stale）；
   21 处 4 行以上连续空行；`runners/maniskill.py` 的无效 noqa。`JsonPolicyTransport` 的子类契约应显式声明，
   通用层报错不写死 Pi05，`close()` 在 SIGKILL 后等待超时不应覆盖原始异常。

之后：

- **依赖方向**：顶层仍有 6 组双向导入（benchmarks↔integration、benchmarks↔runners、
  data_assets↔resource_evaluation、evaluation↔runs、models↔vla、native↔runs），全库 525 处函数内项目导入。
  先把 `MediaRecorder` 下沉解除 native→runs；`native/execution_api.py` 是 HTTP 路由，移出执行核心。
- **生成分派**：`generation/catalog.py` 按 provider 硬编码分支取源/资产身份（151 处函数内导入），
  改由登记声明入口，新增 provider 不再修改 catalog。
- **租约收尾**：`ExecutionCapacity` 仍保留线程锁兼容接口（`acquire/release/__enter__/scope` 及 `legacy` 兜底），
  只有测试和两个验证脚本的 `locked()` 使用，删除并改用 `snapshot()`。
- **历史读取**：RoboTwin 历史 JSON 动作块、integration v1 计划、评测媒体无归属候选、数据资产旧缺列仍有兼容路径。
  新实例不读旧库则删除；保留须写明对应数据。需用户决定。
- **服务装配**：`app/factory.py` 通过给 manager 挂属性互相注入，逐步改为显式构造参数。
- **测试与前端**：启用 CI；前端测试加载器对未映射的相对导入应直接报错而非替换为空组件，评估
  Testing Library 或 Playwright 冒烟替代手工页面检查，加入 ESLint react-hooks；前端引入 Prettier
  （947 行超过 200 字符）、按路由懒加载（主包 815 KB）、由 OpenAPI 生成接口类型，版本号只保留一处来源。
  `test_native_policy_rpc` 等待就绪时应暴露服务异常，避免长临时路径触发 Unix socket 108 字节限制时只表现为超时。
- **部署前安全**：认证与授权；子进程环境变量改为白名单；Python 依赖锁加入 hash。
