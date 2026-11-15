# ManiSkill 原生 PPO 评测接入

本页记录当前接入边界，不授予官方成绩可比资格。版本化协议、输入冻结、队列恢复和
前端执行入口已接入；2026-11-09已完成前端提交的26组绑定、520回合自定义完整回归，
轨迹和录像均已读回。原生流程资格与发布成绩比较的边界见下节；后文保留开发过程。

## 当前完整回归证据

前端创建方案 `pp-1a10e174f2574bcb841227b25d8840bc`、执行
`msk-2769319175304e0ca0831a5bc22ae6e2`，覆盖11任务、26组
checkpoint/机器人/控制模式，每组20回合。26次原生调用全部完成，零执行异常、
原生退出码均为0，资源回收完成。该范围是自定义覆盖方案，不能称为官方统一榜单。

520条HDF5轨迹已核对字段维度、T/T+1关系、有限数值、原生episode seed、逐步成功、
回报及原生日志统计；520段录像摘要匹配并完整解码，共36,320帧，分辨率512×512，
各录像均为原生步数+1帧。汇总中 `success_once` 为404例，`success_at_end` 为189例；
两者分别保留，不混成一种成功率，也不将跨任务合计冒充官方成绩。

证据位于 `.local-data/maintenance/native-modules-20261108/` 的
`g1-maniskill-full-readback.json`、同名脚本和日志，完成页截图为
`g1-maniskill-full-completed.png`。读回是外部审计，没有改写已封存结果中的
`video_decode_verified` 或 `reference_pipeline_conformance=NOT_VERIFIED`。

执行直接调用固定版本、未经修改的原生PPO入口。此前有限对照已补齐为全部26组的
真实观测动作核对和独立原版CLI完整重跑。当前锁定配置下的逐步轨迹等价证据见下文；
仍没有同身份的固定官方发布成绩可比较。

2026-11-13补充真实观测对照：复用全部520条已读回轨迹，按每个动作之前的原始
obs逐步输入固定检查点。在CPU、batch=1下，未经修改的ppo.py和ppo_fast.py Actor
对26组绑定、35,800个观测输出逐值一致；不再仅依赖人工state。
与原GPU闭环保存的动作相比，仅27个完整动作向量逐值相同，最大绝对差
1.2516975402832031e-6；未设容差将其判为精确通过。这仍不证明两个评测循环等价，
不提升官方成绩资格。检查点、源码、轨迹摘要及T/T+1均核对；未生成数据副本或占用GPU。
详见[全部真实观测Actor对照](../validation/validation-maniskill-recorded-actors-20261113.json)。

同日随后在GPU0进行同设备核对，Torch分配限制为卡容量的8%，不启动模拟器。
26个检查点独立重载；两份官方Actor在全部35,800个真实观测上的输出相同，
且每一步均与已保存原生GPU动作逐值相同，最大差0。没有人为裁剪、补齐或使用容差。
这补齐全部保留组合的实际动作输出对照，仍不是独立reset/物理轨迹重演或官方成绩复现。
原CPU差异记录保留。证据见[全轨迹GPU动作核对](../validation/validation-maniskill-recorded-gpu-actions-20261113.json)。

2026-11-13独立原生完整重跑已完成：直接调用未经修改的原版CLI，不经过平台Python
命令构造、桥接或结果解析器；仅复用工程shell环境配置，每项使用独立HOME与原生输出。
全部26绑定、520回合、35,800步的5,320个数组、4,662,260个值逐值相同，无容差。
初态/reset及episode元数据、完整物理状态、动作、观测、成功/终止/截断和原生统计均相同。
全部HDF5整文件摘要相同；520段录像与此前完整解码的原录像逐字节相同，共36,320帧。
前后完整预检均与原冻结输入一致；25项新调用加已完成PushCube参考全部退出0，
串行批次约26分15秒，宿主内存峰值4.1G、swap峰值0B，使用GPU0。
这证明当前保留组合在相同冻结配置下的完整原生流程对照，不扩大为其他配置或官方发布成绩。
旧结果和资格字段不回写，新增外部证据见[完整独立原生对照](../validation/validation-maniskill-independent-native-full-20261113.json)。
已核对572个可恢复重复文件、114,355,922字节，原模型和正式结果保留副本摘要一致。
因两个同用户系统进程的引用不可读，清理暂未执行，逐文件计划及阻塞原因已保存。

工作台支持一次核验后批量派发所有未尝试配置，以及停止全部当前尝试；已有失败或取消
必须显式重试，不自动覆盖结果。2026-11-09通过前端新建双臂两案例方案，验证批量派发、
停止、显式重试与结果刷新，两项各100步，录像各101帧完整读回；仍是开发冒烟。
任务列表使用活动配置计数轮询，不依赖列表已省略的配置详情。证据及执行ID见
[模块进度](../progress/native-modules-progress.md)的“原生配置批量派发”记录。

## 固定输入与调用

[`ppo-checkpoints.json`](../../config/runtime-specs/maniskill/ppo-checkpoints.json) 登记11个任务、
26组 checkpoint/机器人/原生控制模式候选组合。权重来自固定的
`haosulab/ManiSkill_Demonstrations` revision
`d674485bbffdd533914e52d272fdda34c0515608`；每项绑定权重、元数据摘要、观测和动作维度、
任务源码摘要及原生 horizon。登记本身不授予准入；当前26组闭环证据见上述完整回归。

执行入口为未经修改的 ManiSkill v3.0.1 `examples/baselines/ppo/ppo.py`。
上游 tag 对应 Git revision `a4a4f9272ad64b1564035874b605ceb687b63ed8`，本地源文件单独绑定 SHA256。
[`native.py`](../../local_platform/maniskill_execution/native.py) 只准备命令、独立输出和权重副本，
不替代 reset、RNG、控制器、终止或统计。原生 `FlattenActionSpaceWrapper` 负责双机器人动作，
平台不拼接、补齐或转换动作。观测使用原生扁平 state，不为这些 state PPO 权重补图像。

SAPIEN 的公开 loader 从私有输出 home 的 `.sapien/physx` 读取固定本地物理库，
该路径绑定独立资产目录；不改 SAPIEN 源码，不引用其他 Python 环境。
`test_videos` 写入作业目录，原始 `.models` 权重目录保持只读。

## 官方示例与自定义预算

[固定版本 README](https://github.com/mani-skill/ManiSkill/blob/a4a4f9272ad64b1564035874b605ceb687b63ed8/examples/baselines/ppo/README.md)
给出的评测示例是 PushCube、1个 eval 环境、1,000步；脚本默认 seed=1、
`pd_joint_delta_pos`，任务原生 horizon=50，因此为20个完整回合。
这是官方调用示例，不能推广成全部任务的官方统一预算或该 checkpoint 的发布成绩。

候选组合的自定义参考预算为每项20回合，步数按各自原生 horizon 计算。
例如 RollBall 的 horizon=80，20回合应为1,600步；1,000步会留下半个回合。
不通过覆盖任务 horizon 来凑相同次数。当前没有可比较的固定官方成绩。

目录中分别提供 `maniskill-ppo-readme-example.v1`（1任务/1配置/20回合）和
`maniskill-ppo-checkpoints.v1`（11任务/26配置/520回合，自定义范围）。
19个 evaluator、wrapper、任务、SimConfig/BaseEnv 源文件已逐字节对照固定 Git revision。
原生控制20Hz、物理100Hz；上游录像30fps另行标明，不混用仿真时间和视频播放时间。
只允许任务配置选择、回合数和seed调整，不能改机器人、控制模式、horizon或等待动作。
规划器和前端均约束这项白名单。每个 checkpoint/配置/seed 单独启动一次原生进程，
重试从该流首例开始，不能跳过已执行片段而改变 RNG 序列。

## 统计与证据

原生评测设置 `ignore_terminations=True`，运行至任务截断边界，分别输出
`success_once` 和 `success_at_end`。`RecordEpisode` JSON 的 `success` 是末步值，
不能代替 `success_once`，也不能因此把短暂成功后离开目标的案例改写为执行异常。

[`results.py`](../../local_platform/maniskill_execution/results.py) 保留上游打印的统计并用原生
HDF5核对：动作T、观测T+1、固定维度、有限数值、完整原生 horizon、逐步成功、截断、
回报和末步成功。记录原生 episode seed，不使用 `base_seed + episode_index` 冒充。
每例绑定 `traj_i` 和原生 `i.mp4` 摘要。非零退出、traceback、缺失案例、部分轨迹或统计
不一致均拒绝生成完整结果；不会计成任务自身失败。普通采集不冒称录像已完整解码。

## 安装及本次验证

已有 CUDA 环境只补装评测入口的导入依赖：

```bash
bash scripts/setup/setup_maniskill.sh --assets-only --ppo-evaluation
```

安装优先缓存；只缺失包联网。固定 TensorBoard 2.20.0 及其依赖，保留现有
grpcio 1.62.3 / protobuf 4.25.8 / Torch 2.9.0+cu128。`wandb` 仅用于训练分支，无需安装。

2026-11-09 的证据位于
`.local-data/maintenance/native-modules-20261108/maniskill-native/`：

- 26组权重使用原始 `ppo_fast.py` 与 `ppo.py` Agent，在每组17个人工 state 上逐值一致。
  这只证明 actor 兼容性，不能证明两种评测循环等价。
- 原始 CLI `--help` 通过；安装仅新增4个包。
- PushCube `pd_joint_delta_pos`、seed=1，先1回合、再2个连续回合均正常退出。
  两回合的原生 `success_once=1.0`、`success_at_end=0.0`；轨迹核对一致。
  两个实际 episode seed 为1791095845、2135392491。
- 两个案例录像各51帧、512×512、30fps，均完整解码；保留两回合产物用于后续API/前端关联验证。
- 调用/安装测试57 passed；结果测试10 passed；最终调用/结果组24 passed，为重叠覆盖，不相加。
  临时fixture已检查无引用、保存逐文件清单后清理。

上述是开发阶段的小规模冒烟，未通过前端创建，不是正式全量验收；当时尚未覆盖其余
25组、接口预检、生命周期和前端。后续实现过程见下文，当前完整回归证据见本页开头。

协议/规划器/API/合同定向组 **122 passed**，另有最终合同7项（重叠）；前端编辑器16项、
协议状态6项及 production build 通过。首次沙箱组在 TestClient 启动卡住，限时复现堆栈
位于 `api-diagnosis.log`；宿主单项0.20秒通过后，整组宿主复测6.44秒通过。
没有把中断的沙箱组记作通过。Node测试首次新增断言把preview请求误读为嵌套selection而失败，
修正测试对真实请求结构的读取后通过，产品请求结构未因此修改。

真实浏览器已看到两个新协议及官方示例的1配置/1任务/20回合说明；另发现原编辑器把
无执行入口等同于历史协议，已分离 `canCreatePlan` 与执行导航能力。
验证期间旧临时标签页的离页确认框使IAB鼠标/键盘操作超时；新标签可读取/选择协议，
点击下一步仍未生效，未保存新方案。截图 `protocol-visible-browser.jpg`。
恢复浏览器后仍需验证保存、窄窗口/缩放及失败状态，不能把该项记作完整浏览器验收。

2026-11-09 补齐输入冻结与单流进程监督：

- 预检验证独立解释器、导入路径、依赖元数据、固定协议文件、权重、PhysX、
  原生包内资产及所选机器人的外部资产；绑定当前已加载 NVIDIA 驱动与平台执行文件。
  身份范围明确记录在 `native-evaluation.json`，不宣称覆盖整个操作系统或所有依赖文件。
- 当前26组候选均通过输入预检（`preflight-all-candidates.json`）；原生包合计2001个文件，
  ANYmal C另有48个资产文件。只表示输入存在且固定，不是26组闭环准入。
- 原始 PPO 进程经现有 OwnedProcesses 管理；取消、墙钟超时、日志预算、非零退出
  均保留执行异常，不能转换成任务失败。清理错误向外传播以保留容量租约。
- `test_maniskill_native_preflight.py` 与 `test_maniskill_native_process.py` 最终 **14 passed**
  （1.85秒，`supervision-final.log/xml`）。覆盖资产内容变化但mtime恢复、目录链接、
  跨环境导入、取消时序及清理失败。临时fixture清单与清理结果记录于
  `maniskill-supervision-completed-tests-*`。这一组只验证监督器与输入冻结，不是正式评测验收。

原生服务和队列接入（2026-11-09）：

- `/api/maniskill-executions` 提供预检、幂等创建、逐配置/seed入队、取消、从首例重试、
  历史尝试和案例录像。模型由协议内checkpoint绑定决定，不接受任意替换模型。
- 与RoboDojo共享原生执行账本和HTTP路由；各自保留原生调用、预检、指标与相机语义。
  两者都使用现有计算容量租约与OwnedProcesses，不新增独立调度器。
- 删除子运行须先删除所属评测，保护未完成恢复和录像关联；慢输入检查仍在控制锁之外。
  读取结果校验摘要、方案、运行及案例范围；仅有成功状态但缺少封存结果不算完成，
  可显式重试，不能在恢复时误报成功。ManiSkill的两个成功指标分别显示，不换算成一项成功率。
- 最终服务/生命周期/两基准预检定向组 **118 passed**（20.58秒，`ledger-final.log/xml`）；
  此前19、102项是重叠验证，不相加。全部为合成控制面fixture，不能授予原生准入。
  当前26组再次完成输入冻结（`preflight-service-all-candidates.json`）；仍待真实队列闭环和前端。
- 三轮临时fixture已核验无进程引用并清理1886文件、131,227,648字节，
  逐文件清单见 `native-ledger-completed-tests-*`；真实两回合录像和轨迹继续保留。

前端创建与真实队列冒烟（2026-11-09）：

- 真实浏览器从新版方案编辑器创建 `pp-a90b4d9faf414db4bd2ed62b741b39ab`，
  基于官方调用示例明确改为两回合自定义条件；再冻结执行
  `msk-99c5e559afc546caa0fb499f060da904`，前端提交运行 `092c3af6f4a5433e`。
- 原始PPO完成2×50步，执行异常0；全部打印指标及两个episode seed
  与此前相同配置的独立原生冒烟一致，见 `frontend-native-smoke-comparison.json`。
  不据此宣称其余25组或完整协议通过。
- 页面经轮询自动由初始化变为完成；实际点击两个案例录像均取得512×512媒体、
  readyState=4，API为按案例范围请求；另外完整解码各51帧，见
  `frontend-video-browser.json`、`frontend-video-decode.json`。解码报告单独保存，
  不重写已封存的原始结果或将其 `video_decode_verified` 标志伪改为true。
- 默认桌面与390×844窄窗口观察无文字重叠；窄屏检查无横向溢出。截图
  `frontend-summary.jpg`、`frontend-narrow.jpg`。缩放快捷键未改变实际缩放，
  因此缩放测试尚未通过；完整错误状态、多配置等浏览器覆盖留待阶段统一验收。
- 前端共享任务界面、保留两基准不同指标与相机语义；输入预检在全局刷新后失效，
  离页后迟到响应不触发导航。32项定向前端测试及production build通过，
  仍有既有大chunk警告。首次测试中的两个新断言误读刷新计数/空格，修正后通过；
  清除仍测试已删除旧快速执行组件的过期用例，其他导航行为保留。
- 原生进程退出及容量释放已只读核验，见 `frontend-cleanup-capacity.json`。
  本次小规模产物保留用于后续证据展示与正式验收对照；不是全量回归。

候选接口冒烟与双臂采集修复（2026-11-09）：

- 从前端创建26组各1回合自定义方案 `pp-93396ecf68304ca7b18dbbb898509e2b`、
  执行 `msk-ee5f78270be547318677582d3d36ba34`，逐项从前端入队。
  24组完整结束，两个双臂配置原生退出0但平台采集失败；不是26组全部通过。
  页面原样呈现两个执行异常，未将其计入任务失败。
  当前证据：`frontend-candidates-results.json`、`frontend-candidates-terminal.json/jpg`。
- 双臂原生 `MultiAgent.control_mode` 返回按机器人uid及序号键控的映射；
  环境构造参数仍是共同的字符串控制模式。原采集器误把两处都按字符串校验。
  现对多机器人按固定 `robot_ids` 顺序构造原生映射并严格比较；不放宽单臂或动作维度检查。
  原PPO本身先调用上游FlattenActionSpaceWrapper再记录轨迹，平台未拼接或重排双臂动作。
- 定向结果/进程组 **21 passed**（1.86秒，`multi-agent-results.log/xml`），
  覆盖缺臂、错误控制模式、错误机器人拒绝。两份旧失败的原始轨迹用修复后的采集器
  只读诊断均可完整采集，见 `multi-agent-diagnostic-readback.json`；没有修改旧失败记录。
  原生执行身份随采集器代码改变，下一步必须创建新冻结执行并重跑两个双臂配置，
  不能直接把诊断结果转换为原运行成功。fixture已按清单清理，真实失败输入保留。

双臂修复后的新身份重验（2026-11-09）：

- 隔离服务重启到提交 `78373f7` 后，真实浏览器新建方案
  `pp-5fe171949ed84e0ab2ed97b7a0185684` 与执行
  `msk-369b1267248946cda4eca8a366bfc545`，两个双臂配置各1回合、seed=1、原生100步。
  两项均完成，原生 success_once / success_at_end 均为1，执行异常0；旧失败记录保持原样。
- `candidates-completed-readback.json` 汇总此前24项完成与本次2项完成，覆盖26个唯一绑定。
  每例校验封存结果、HDF5维度和录像SHA，并完整解码合计1816帧，每例均为原生步数+1帧。
  记录实际运行/案例/预检/结果摘要、episode seed、指标和录像维度。
- 这是跨两个采集器执行身份的每配置单回合开发冒烟，不能视为统一最终身份的26项正式准入，
  也不能代替20例官方调用示例或520例自定义完整回归。截图 `frontend-dual-recheck.jpg`。
