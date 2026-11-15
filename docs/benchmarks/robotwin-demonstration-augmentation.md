# RoboTwin 原生示范扩增

`robotwin.stack_blocks_two.clean.augment.v1` 注册 Aloha AgileX 双臂、SAPIEN、
`stack_blocks_two` clean 的源轨迹扩增。它复用隔离 worker、冻结身份、计算锁、
预算、取消和完整数据集发布；只有当前 provider 身份的正式原生验收能开启门禁。
当前实现不代表其他 RoboTwin 任务、randomized 配置或跨机器人迁移已经支持。

## 来源与初态

只接受同任务、同绑定、同安装身份且平台标记 `native_success_verified: true` 的
`robotwin_expert` clean 数据集。源必须保留全部 38 个关节的 drive position、
drive velocity、feedforward force，以及每个 250 Hz 物理子步的有效掩码。
每个记录窗口含 15 个子步，仅末尾可部分填充。旧源缺字段、时间不符、来源身份
改变或递归扩增均拒绝；TRAIN/DEV 继承源家族和划分，TEST 禁止扩增。

已有原生源没有记录物体速度或语义对象句柄，因此这里明确采用固定源 seed 重建
原生初始化，而不声称从旧数据恢复了这些缺失字段。新初始化的关节位置/速度、
全部 actor 位姿、机器人基座位姿必须与源首帧匹配，再通过注册任务的
`env.block1/2` 原生对象句柄绑定语义。初态不匹配时拒绝，不能猜测重名 box。

同一 live scene 内用 PhysX pack/unpack 恢复 FK 校验前状态；另外显式恢复全部
drive 请求/qf、夹爪缓存和任务计数、路径及成功标记。恢复后的物体速度、关节、
actor、驱动及夹爪缓存逐项核对。该检查是本次场景的 checkpoint 恢复，不是旧源
提供了完整物理 checkpoint 的证明。输出新增物体速度、对象/TCP/堆叠参考位姿、
驱动状态与恢复证据，源初始化 seed 与新场景 seed 分别记录。

## 真实扩增路径

1. 从全部源驱动请求做原生 articulation FK。记录原生 end-link 到 RoboTwin TCP
   的变换：基座、关节子坐标系、`global_trans_matrix @ delta_matrix` 和
   `gripper_bias`。在三个非零源姿态与原生 TCP API 对照，拒绝坐标转换不一致。
2. 根据两臂真实夹爪请求的闭合区间划分五段：第一物体接近、第一夹爪闭合、
   第二物体接近、第二夹爪闭合、释放撤回。这些是源指令阶段，不是接触传感标签。
3. 对两个初始物体和堆叠参考统一采样每轴 ±1.2 cm XY 平移，最小位移 5 mm，
   姿态保持源值。源 TCP 从 home 到对象平滑接入该平移，回 home 时平滑退出。
4. 在机器人基座坐标做局部 IK，掩码只开放相应的六个手臂关节。验证非目标关节
   不变、关节限位、连续性、速度和 FK 目标误差。保留每个源物理步，不重新规划
   路径；夹爪、轮子及其他非手臂关节的 position/velocity 请求逐值继承源。
5. 双臂速度是源速度加重定向修正的一阶差分；实际 feedforward force 根据新状态
   重算原生重力/科氏被动力，并同时完整保留源 force 证据。执行所有物理步并采集
   真实 RGB、状态、实际命令、原始请求、源步号、FK/TCP 目标、阶段和变换权重。
6. 仅接受 `plan_success AND check_success AND planned_joints_legal` 的完整轨迹。
   执行器不调用 `play_once`、任务专家或运动路径规划函数；原生初始化仍创建其
   默认规划器。输出明确标记 `task_expert_executed: false`。

当前仅覆盖共同 XY 平移；没有验证对象独立旋转、缩放、跨引擎、跨机器人或真实
人工/手柄/VR 操作。旧源 seed 重建成功与新场景扩增成功在证据中分别记录。

## 验证

先使用 `scripts/validation/validate_generation_capability.py` 的配方及
`--source-dataset-id` 运行隔离原生生成，再独立审计：

```bash
.venv/bin/python scripts/validation/validate_robotwin_augmentation.py \
  --report <原生生成报告.json> \
  --source-directory <只读源数据集目录> \
  --output <扩增审计报告.json>
```

审计核对真实物体位移、完整子步及时间、原始请求逐值保留、非手臂命令不变、
双臂命令实际变化、速度修正差分、显式 TCP 变换、阶段、原生成功和家族/split。

2026-10-24 的最终身份完成 20/20 个新场景，零拒绝；独立审计全部通过。
每条完整保留源的 4,128 物理步，形成 276 个观测窗口，末窗口为 **3 个**有效子步。
合计 82,560 个物理步、5,520 个窗口和 22,160 个相机观测；使用一个真实源回合，
20 条输出继承同一个 TRAIN 家族。源初态核对与 live checkpoint 恢复最大误差
均为零，TCP/FK 最大误差 `2.44e-7`，IK/FK 姿态校验残差最大 `2.02e-5`，
最大真实关节请求变化 `0.0981 rad`。这些指标中的姿态残差包含位置与旋转，
不当作纯位置米制误差。完整平台回归 907 项通过、零跳过。

较早一批因输出结束条件文字沿用专家元数据，在第 14 条完成后正常取消；
全部完整原始轨迹和旧报告保留，未用于当前门禁。修正元数据后重新冻结身份并
运行上述完整 20 条。详见[最终验收](../validation/validation-robotwin-augmentation-20261024.json)
和[历史中断说明](../validation/validation-robotwin-augmentation-interrupted-20261024.json)。
原始 RGB、NPZ 与完整日志只保留本机验证目录。
