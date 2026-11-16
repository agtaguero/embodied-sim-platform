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

调度与容器化的当前合同见[部署审计](scheduling-deployment-audit.md)。本机多维预留、
Kubernetes executor、跨节点输入/结果封存和故障回收已实现。部署前仍需提供实际 GPU
资源池、共享 PVC、目标 runtime/外部模型镜像与启动配置，按各完整任务的实测峰值制定
CPU/RAM/显存/临时空间 profile，并完成目标镜像资格、原生并发闭环和官方导出读回。
本地隔离集群 CPU 验收不代替这些原生资格；现阶段单控制面，不支持多副本高可用。
CI 尚未启用；需要时配置工作流与权限。控制面可安装包在确需分发时再设计，避免改变现有多环境安装行为。

优先实现明确需求。不要为假设故障增加兼容层、隐式降级或重复重试；必要回退必须对应实际支持场景，
有清楚的失败结果和验证。迁移完成后移除旧入口与临时恢复路径。

## 代码整理（2026-11-15 评审）

现行身份均待全面重测。以下为剩余整理范围；涉及执行代码的改动须在正式重测前完成，
或在变更后重新验证相应身份。

- **依赖方向**：原有五组双向导入已拆除，布局测试按清单守护。新增 `cluster_execution` 与
  data_assets、generation、generation_control、resource_evaluation、runs 及顶层 `worker_resources.py`
  互相导入：领域服务使用其 runner/artifacts/models，而 capture、handlers、catalog、evaluation、preview、
  model_qualification 又导入各领域；需把远程执行核心与领域适配拆成上下两层。
  `native/resource_requirements.py` 读取 `vla.catalog` 形成 native↔vla。另有更长的环
  `generation → data_assets → resource_evaluation → scene_composition → generation`
  （`data_assets/rollout_dataset.py` 校验 `resource_evaluation.contract`、`scene_composition/worker.py`
  读取 `generation.portable.task`）及 `native → worker_resources → execution_capacity → native`。
- **历史服务**：`robotwin_execution` 与 `robocasa_execution` 的 v2 服务已无生产代码写入候选/尝试账本，
  现仅读取旧库（含评测对比、组合评测来源与案例媒体）。新实例不读旧库时可整体移除，涉及前端页面，需用户决定。
- **服务装配**：执行后端（`cluster_execution`）已在工厂中先于其他服务构造，并作为 `Manager`、
  `ExecutionCapacity` 的构造参数传入。运行管理器仍以属性形式持有评测执行服务、`resource_evaluation`
  及模型注册表（`manager.models.legacy.*_registry`），因为这些服务构造时需要管理器的存储与队列；
  下一步把运行分派改为显式的处理器登记，再移除这些属性。
- **测试与前端**：启用 CI（软件回归已不依赖宿主 CPU/GPU 与驱动，普通 runner 可用 `-m "not egl"` 运行；
  前端加入 build、test、lint、format:check）。逐处复核 34 处 exhaustive-deps 警告，修正后下调
  `--max-warnings`。页面检查采用 Playwright 冒烟（构建产物 + 临时数据根 + 令牌登录 → 各工作区加载），
  不引入 Testing Library：现有组件测试已覆盖交互与请求；冒烟需在提供浏览器的 runner 上运行，
  不随 `npm install` 下载浏览器。OpenAPI 现有 351 个操作，仅 98 个请求体有类型、成功响应均无类型，
  暂不生成前端类型；为接口补 `response_model` 后再由 OpenAPI 生成并替换 `shared/api.ts` 手写类型。
- **部署前安全**：已提供单一角色的访问令牌与浏览器会话；多用户、角色划分和审计按实际需求再设计。

2026-11-16 复审新增：

- **目标镜像模型资格**：云端已使用绑定 image/profile 的内容证明；RoboTwin/RoboCasa 的本机
  stat 快照继续用于原机器竞争检测，不能转换为云端 READY。部署目标镜像后须重做真实前向和
  完整任务验证；外部模型镜像及固定 host 配置尚待部署方提供。
- **家族总表**：`config/runtime-specs/robocasa/tasks.json`（365 个任务）被 36 个 MimicGen provider 共同绑定，
  修改任一任务条目会使全部失效；上游目录少变，按需拆分。
- **偶发失败**：`test_legacy_execution_capacity.py::test_gpu_worker_inherits_owner_and_holds_lease_through_cleanup[oft-libero10]`
  在一次完整回归中失败，单独、整文件及四核满载下各重复均通过；测试以 3 秒等待线程结束，需在复现时记录线程状态再定位。
- **历史准入记录**：`config/generation/capability-gate.json` 现有条目的 `report` 等字段仍是旧机器绝对路径，
  且指纹已随本轮身份更新失效；重测后整体替换，不回写旧记录。
