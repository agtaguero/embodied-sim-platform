# ManiSkill 原生 PPO 评测接入

本页记录当前接入边界，不授予正式评测资格。原生执行和证据采集已有小规模验证；
版本化协议和调用合同已接入；完整预检、队列恢复和前端执行入口尚待接入，全部代码完成后才提交正式回归。

## 固定输入与调用

[`ppo-checkpoints.json`](../config/runtime-specs/maniskill/ppo-checkpoints.json) 登记11个任务、
26组 checkpoint/机器人/原生控制模式候选组合。权重来自固定的
`haosulab/ManiSkill_Demonstrations` revision
`d674485bbffdd533914e52d272fdda34c0515608`；每项绑定权重、元数据摘要、观测和动作维度、
任务源码摘要及原生 horizon。登记不表示26组均已通过原生闭环。

执行入口为未经修改的 ManiSkill v3.0.1 `examples/baselines/ppo/ppo.py`。
上游 tag 对应 Git revision `a4a4f9272ad64b1564035874b605ceb687b63ed8`，本地源文件单独绑定 SHA256。
[`native.py`](../local_platform/maniskill_execution/native.py) 只准备命令、独立输出和权重副本，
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

[`results.py`](../local_platform/maniskill_execution/results.py) 保留上游打印的统计并用原生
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

这些是开发阶段的小规模冒烟，未通过前端创建，不是正式全量验收。
其余25组组合、真实动作语义/机器人接口预检、生命周期、
前端执行及正式回归仍待完成。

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
