# RoboTwin 原版资产跨引擎重放

当前实现 `robotwin.stack_blocks_two.clean.mujoco.port_replay.v1`：使用固定
RoboTwin `ea8b21121ebb3cd201ff5b3fe361944ac94eda3f` 的 Aloha URDF、原始
碰撞网格、视觉网格、实际原生质量/惯量和任务成功判据，在 MuJoCo 中重放
已验证原生扩增数据集的全部驱动请求。它属于 `SOURCE_REPLAY`，明确声明
`source_kind=dataset`；没有执行原生 cuRobo 专家，也不是官方 SAPIEN 成绩。

## 接入与数据边界

选择同任务 READY、平台原生执行验证过的源数据集，冻结计划后提交。当前只接受
`robotwin_native_augmentation` 的 clean 源，要求完整对象位姿及线/角速度、固定
基座位姿、38 关节测量状态、全部 250 Hz 位置/速度/原被动力请求及有效子步掩码。
老专家数据缺少完整对象速度，导入数据的自声明成功，以及其它机器人/任务均不能
复用此适配器。源驱动顺序、物理单位、实际 kp1000/kd200/FLT_MAX force 模式逐项核对。

种子确定源列表起点，每候选使用一条不同的源；候选预算不得超过源数量，重试仍沿用
同一候选索引。仅恢复初始物理状态一次；随后只施加驱动，不能用源的中间或最终状态
纠正目标仿真。原始位置/速度请求及 dtype 不变，原 SAPIEN 被动力单独保存且不施加；
目标引擎的重力/Coriolis 补偿由当前物理状态逐子步重算。

源家族、源回合摘要、数据集摘要和 TRAIN/DEV 划分在计划、执行和发布时检查，不能
跨划分生成。同一源家族中的多个平移示范仍属于同一家族。此方法不增加源场景数量，
源在目标引擎失败时会保留拒绝记录，不修改成功阈值或重复源来凑目标数。

## 物理与视觉范围

- 38 个原始驱动关节和全部原始碰撞网格；质量、COM、主惯量、关节帧和原生实际驱动
  参数通过无渲染的 SAPIEN CPU 物理实例提取。原生初始化覆盖了 URDF 的 100 N·m
  effort 限幅，因此目标引擎使用原生实际无限驱动力域；夹爪负闭合驱动目标仍保留。
- 每个 4 ms 源驱动周期执行 8 个 0.5 ms MuJoCo 物理子步。每观察窗口最多 15 个源驱动，
  最后一窗按掩码执行。日志分别记源驱动数和目标物理步数；源 float32 步长与目标精确
  4 ms 之间的微小差异不隐藏为逐位时间等价。
- 相邻 URDF 链接按 PhysX articulation 行为排除自碰撞；源 SRDF 只保留为规划元数据。
  原生地面滑动摩擦来自 loader 默认 0.3，任务桌面/积木为 0.5。MuJoCo 的软接触、
  恢复系数语义、摩擦锥与 PhysX 不同，动力学结果分别验收。
- 保存实际测量关节状态、两个对象位姿/世界速度、双臂 TCP 和 320×240 头部 RGB。
  渲染不推进物理。原 D435 头部外参和 37° 垂直视角保留。
- DAE 场景变换烘焙到 OBJ，有源 UV 的纹理保留 `vt` 和 face 索引。完整机器人中 12 个
  唯一视觉 mesh 在源文件中声明图像却没有 UV：保留图像摘要，明确只应用原 baseColor，
  不虚构纹理投射、不声称像素一致；精确名单写入每条轨迹 provenance。

资产快照安装到 `.runtimes/assets/generation-native-ports/robotwin-aloha-stack-v6`，
538 个文件、45 个原始输入、557 个视觉实例。安装器只允许干净固定源码，检查资源闭包，
不下载、不覆盖已有快照；原型 v1–v5 仍保留为开发历史，其中 v4/v5 是失败的未完成转换。

```bash
.runtimes/robotwin/bin/python scripts/setup/prepare_robotwin_native_port.py \
  --source .runtimes/robotwin-source \
  --destination .runtimes/assets/generation-native-ports/robotwin-aloha-stack-v6
```

目标目录已存在时无需重装。门禁绑定实际资产摘要，改变资产或 provider 后必须重新验收。

## 验收与剩余项

当前版本两条完整轨迹已经通过服务计划/worker/发布链路和独立审计，每条包含
4,128 个原始驱动、33,024 个 MuJoCo 物理子步、276 个观察窗口及 277 帧真实 RGB。
实际渲染器是 CPU llvmpipe，未占用原生批次的 GPU。初态最大误差低于 2e-6，源驱动
逐值及 dtype 保留，目标仿真末态满足原生严格积木位置和夹爪请求判据。

首轮无 RGB 开发诊断对旧 20 条源只有 14 条成功，该结果未作为门禁；小批通过不能
替代每配方最低 20 条扩验。已安排独立生成 50 条新原生扩增源，再做有限源 20 条正式
目标引擎验证。RoboTwin Isaac Sim 绑定正在独立分支实现，尚未开放门禁。

Isaac 当前实现复用同一冻结资产做 USD 作者转换，保留 54 个刚体、38 个有符号关节轴、
固定 footprint 根、原生质量/COM/惯量与 kp1000/kd200/FLT_MAX 驱动；不推进解析用的
MuJoCo。每个 250 Hz 源请求计划执行一个 PhysX 物理步，位置及速度目标原样提交，
每步重新计算目标 PhysX 重力/Coriolis 补偿，源 SAPIEN 被动力仅作为证据保留。
运行时要求真实固定根、关节顺序、驱动单位、质量/旋转惯量、重力标记和测量链接/FK
一致，并检查渲染没有推进物理；这些运行断言尚待真实 GPU 轨迹验证。

当前 985 项完整 CPU 回归和前端构建通过，包括实际 Isaac 随附 USD/PhysxSchema 的资产作者
验证、所有关节坐标/纹理绑定、补偿力排序与物理时序。独立审查修正了 PhysX 惯量已处于刚体坐标系而不能再次旋转的问题，并新增各向异性惯量和四元数符号等价测试。此结果不是完整任务成功证据，见 [CPU 验收记录](validation/validation-robotwin-isaac-port-cpu-20261024.json)。
待办仍为真实 PhysX/RTX 初态及驱动诊断、2 条小批、20 条正式批与独立源/末态审计；
完成前该分支不得作为验收通过的功能合入主线。

原始记录和精简结果见 [验收说明](validation/validation-robotwin-native-port-mujoco-20261024.json)。
独立回读工具 `scripts/validation/validate_robotwin_task_port.py` 检查真实源身份、无重复、
全部请求、初态、时间/物理步、RGB 及目标引擎末态，不能修改门禁或原始数据。

## 当前身份 20 条批量

冻结执行树 `9c9452c` 使用新 50 条原生扩增源，在 29 个候选内完成 20 条成功，
共 82,560 个原始驱动、660,480 个 MuJoCo 物理子步、5,520 个控制窗口和
5,540 帧 RGB。全部驱动数值与 dtype、初态、源选择、T+1、实际时间和最终积木
位置判据经两次独立读回核对；9 条候选因目标引擎末态判据失败被拒绝，未调整判据。
原生夹爪成功条件检查的是缓存请求 fraction > 0.8，与固定上游一致；测量开口另记为诊断。
20 个源 episode 不重复，但全部来自同一个 TRAIN 家族，不代表 20 个独立原始示范。
旧两条小批和失败候选原样保留，当前门禁更新为本次 20 条；见
[正式批量验收](validation/validation-robotwin-native-port-mujoco-batch20-20261024.json)。
