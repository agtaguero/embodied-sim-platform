# RoboCasa 同帧采样与控制器原点修复

2026-10-26：冻结提交 `60afb74` 的 12 来源重新验收已全部完成，小批 24 条、正式
240 条；16 次原始动作耗尽拒绝保留。全部数组、来源绑定、初末任务条件与八项
本体观测检查通过，实际进程 exit 0。最新集成状态见
[正式验收报告](../validation/validation-generation-robocasa-origin-formal-20261026.json)。
以下保留问题定位与验收前的阶段记录，不将历史等待状态作为当前状态。

此前 4 条已开放配方与后续 8 个固定源共用的采样路径，在 native step
返回后直接保存缓存观测。独立检查 `PickPlaceCounterToCabinet` 的已保存
episode_000079 第 309 帧发现：记录关节位置与同帧 qpos 最大相差
0.0035295143326621314 rad，EEF 与当前世界 site 最大相差
0.0012196430814443993 m。初帧逐值一致；八个传感器都没有 filter、corruption
或 delay，清缓存后再次采样不改变结果，因而不能解释为历史观测或坐标系差异。
旧证据保留，旧准入已由独立主线变更关闭；本修改尚未获得新的原生准入。

两个 provider 继续各提交一次原始 float64 命令的固定列置换。每次 native step
（含原生 fixture update）后执行 forward，再强制读取当前观测、成功判据和
奖励，不增加物理步或中途恢复状态。只对 `PickPlaceCounterToDrawer` 刷新原生
Drawer 的 interior 元数据，绑定原类和方法；不重复调用可能移动关节或改变
家电状态的全场 update_state。状态和控制字段在刷新前后必须保持不变。

保存态审计仍只检查初末帧，不声称重放轨迹或复验 RGB。它从原生 qpos/qvel、
EEF site/body 和 base site 的直接表达式重算八项本体观测，要求 shape、dtype
及全部字节一致；在既有 11 个任务之外纳入早已接入的 CounterToSink，使用其
原生 center-only、零容差 basin 判据。Sink provider 同时补齐 episode metadata、
fixture refs 和语义资产摘要绑定。官方 reset 会在源状态恢复前初始化和稳定场景；
不能将无源动作回放审计描述为整个进程零物理步。

当前定向回归 122 项通过，独立审查 80 项通过。待合基后进行平台完整回归和
前端构建；冻结代码、源码及源摘要后，先执行 CounterToDrawer episode_000000
单例诊断：321 条原命令，上限 400 条、300 秒、256 MiB，无渲染/GPU、无发布，
逐帧核对状态与八项本体观测。该诊断不能代替每个固定源的新 2 条和 20 条正式批次。
正式批次、预算和门禁须另行冻结，不能继承旧身份的通过结论。

原始证据位于主工作区被忽略的目录：

- `.local-data/validation/robocasa-capture-independent-20261025/inspect-observations-v3.json`
  SHA256 `11e60232cbe14051d3ea3b7c2355fe28b9caea58417e8c7c7f04d31d1af6c6ed`。
- `.local-data/validation/robocasa-current-frame-20261025/`：本次新计划、诊断与后续结果；
  不覆盖旧 `generation-expansion-20261024/robocasa-registry-v1/` 报告。

实现沿用 `codex/generation-robocasa-wave2` 的独占工作区。其已提交父依赖包括
`f9c6b8e` 审计扩展；当前修复阶段不改写或删除该父分支，线性集成与后续安全清理由
根任务串行协调。本记录不表示原生验收、主线合入或远程推送已完成。

## 源状态恢复后的控制器原点（2026-10-25）

首轮新同帧批次有 11 来源完成小 2 条和正式 20 条，但 CloseDrawer 未通过
移动覆盖：唯一含底盘命令的 episode_000100 完整 460 命令后失败，另一个
episode_000101 在中途短暂成功、完整 124 命令后仍失败。旧计划和结果不改写，
11 来源的通过也不能代替以下新执行身份的验收。

固定原生 wheeled robot 在控制时跳过 composite.update_state。官方 reset_to
恢复 qpos 并 forward 后，OSC origin 仍可能指向初始化场景；episode_000100
原点与当前 robot0_right_center 的世界位置最大相差 28.51692732799881 米。
只增加一次原生 composite.update_state 的独立 CPU 对照中，初态、原动作、
20 Hz 控制频率和全部 14,600 物理子步保持不变：100 在第 444 步首次成功且
完整 460 步后仍成功，101 完整执行后仍按原判据拒绝。该无渲染诊断不替代
正式 RGB、完整数据集及来源覆盖验收。

两个 provider 共用初始原点刷新 helper：在唯一一次官方源状态恢复之后、
首个命令之前，限定原生 HybridMobileBase、单 right OSC arm 及三个实际绑定
方法，只同步当前 arm-base site 的世界位置与旋转。无需额外 forward，
不调用 reset_goal、gripper、nullspace 或控制器 reset。刷新前后逐字节核对
时间、qpos/qvel 与七项控制字段；记录原点前后值和调用次数。不匹配的类型、
绑定实例、方法或仿真实例明确拒绝。两个 profile/provenance 均说明该语义。

原冻结 `c974346` 由注释检查点
`checkpoint/2026-10-25-before-robocasa-origin` 保留。A/B 对照报告
`close-drawer-origin-comparison-v1.json` 的 SHA256 为
`5bdea1b33e07e7556e11ba9e7afe34a3283bc8b61a50015a0f25d2b00d393a12`，
位于上述被忽略的 current-frame 目录。共用 helper 改动影响全部 12 来源，
必须按原预声明种子和移动覆盖要求重新进行每来源 2→20 及完整数组、来源绑定、
初末状态成功谓词与八项本体观测审计；不拆 provider 避免重新验收。
