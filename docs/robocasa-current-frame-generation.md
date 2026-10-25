# RoboCasa 同帧采样修复（进行中，2026-10-25）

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
