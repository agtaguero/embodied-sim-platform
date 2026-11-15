# 原生 benchmark 示范采集

本入口只登记 ManiSkill `PushCube-v1`、`PickCube-v1` 的 Panda，以及 RoboTwin
`stack_blocks_two.clean` 的 Aloha AgileX。其余任务不会按名称自动开放。
每项的可用性由 `docs/validation/validation-capture-capabilities.json` 中匹配当前身份的证据决定。
实现登记、CPU 检查和前端构建均不能代替原生成功验收。

2026-10-24 当前三项原生绑定均完成独立的 2 条小批和 20 条正式验收，
正式共 60 条、22,354 个控制窗口、236,260 个物理子步。原始输入和完整数据保存在独立验收目录，
精简记录见[本轮采集验收](../validation/validation-native-capture-20261024.json)。
Portable MuJoCo 不在本轮通过范围，仍等待同帧状态修复合入后的新身份 2→20 验收。

| 任务 | 小批 / 正式 | 正式控制窗口 | 正式物理子步 |
|---|---:|---:|---:|
| ManiSkill PushCube-v1 / Panda | 2 / 20 | 4,386 | 21,930 |
| ManiSkill PickCube-v1 / Panda | 2 / 20 | 5,519 | 27,595 |
| RoboTwin stack_blocks_two.clean / Aloha | 2 / 20 | 12,449 | 186,735 |

采集与专家生成是独立执行路径。原生采集复用固定解释器、Python/包版本、安装源码、
任务绑定和资产预检，但不要求专家脚本生成门禁，也不会执行任务专家。
Portable MuJoCo 保留原生成前置，并同样要求独立采集验收。现有生成门禁没有被放宽。

## 输入与执行

原生 benchmark 使用 `local-capture-input.v2`；Portable 保留 [v1](data-capture.md)。
创建会话、凭证、连续序号、心跳、取消和发布约定保持一致。示例：

```json
{
  "protocol": "local-capture-input.v2",
  "sequence": 1,
  "deadman": true,
  "arm": "single",
  "frame": "world",
  "velocity_m_s": [0.06, 0, 0],
  "angular_velocity_rad_s": [0, 0, 0],
  "gripper": 1
}
```

- `arm`：Panda 只允许 `single`；Aloha 只允许 `left` 或 `right`。无 `both`，一次包只控制一臂。
- `frame` 只允许 `world`，即当前原生任务的世界坐标、右手 Z 向上。外部设备自行完成标定和参考系转换。
- 平移速度每轴不超过 0.1 m/s，合速度不超过 0.15 m/s。角速度每轴不超过 0.5 rad/s、合速度不超过 0.75 rad/s。
- `gripper` 是 [-1,1] 的目标，-1 闭合、1 张开；它不是测量状态。未按启用时不会写入驱动或推进物理。
- 最近一包完全相同的重试只返回状态；跳序或内容不同的重复包拒绝。客户端串行等待应答。

ManiSkill 使用实际 `control_timestep`：世界速度乘时间后，旋转到原生机器人根坐标系，
再按原生 `pd_ee_delta_pos` 的 ±0.1 m 归一化。第四维直接提交原生夹爪控制器，其每指范围
为 [-0.01,0.04] m。该控制器只支持平移，所有非零角速度在推进物理前拒绝。
不把 `pd_ee_delta_pose` 的 Euler XYZ 参数冒充轴角，也不使用 Portable 的固定时间常量。

RoboTwin 每个有效包预计算全部 15 个物理子步的有界 IK。TCP 到原生 end-link、世界到 articulation
base 的转换复用已核对的原生运动学。世界角速度通过四元数左乘积分，四元数为 wxyz，
每次积分后重新单位化，避免 SAPIEN float32 连乘的范数漂移破坏刚体变换。
IK mask 只开放所选臂，另一臂、底座和非所选夹爪保持命令目标；检查有限值、原生关节限位、
5 rad/s 手臂速度上限和 FK 残差。夹爪读取原生比例和 mimic 映射，目标变化按 0.2 m/s 限制。原生驱动域为 [-0.01,0.045] m，
其中负目标用于在物理零位限位处施加夹持力；实际测量关节仍由原生物理限位约束。
臂目标按 URDF 限位，夹爪目标按原生 scale/mimic 驱动域检查，不混用二者。
原生 continuous 关节保持无界；数据 profile 的 `drive_target_limits` 用 `null` 表示无界端点
（下端为负无穷，上端为正无穷），避免非标准 JSON 的 Infinity。执行时仍检查原始原生限位。
不调用 `take_action`、TOPP 长循环或任务 `play_once`。所有 38 关节的实际 position/velocity drive
和 qf 在每次 `scene.step` 前读取；每个观测窗口保存 15 行及全真有效掩码。
`command__ik_residual` 保存复用运动学返回的综合最大值：原生 IK 残差在执行时要求
不超过 2e-5，独立 TCP FK 位置距离要求不超过 3e-5 m；存储审计按综合值的 3e-5 上界检查。

在进入原生调用前标记不可恢复区。原生调用即使已推进物理却在返回观测前抛错，也终止会话，
不会将错误作为可重试输入而遗漏已发生的物理步。纯输入和 IK 预检失败仍可修正后重试。

## 数据与验收边界

会话仅做一次原生 reset/setup；无专家调用、源状态恢复或自动二次 reset。
记录 T 条实际环境动作/完整驱动窗口，T+1 帧真实 RGB、测量关节、原生状态树/actor 状态，
以及显式对象语义、世界 TCP、目标、设备序号、速度、角速度、夹爪和手臂代码。
设备请求、控制命令和真实测量分别保存。保存时重新读取当前 native success，不能使用曾经成功的锁存值。
RoboTwin 的原生成功判据只检查两块的位置差与夹爪命令 cache，不额外保证接触、姿态或稳定性。
该环境没有独立原生 done；数据末步的 `terminated=true` 表示操作者结束并导出完整示范，
允许较早观测帧已满足成功条件。ManiSkill 则在原生成功终止后停止发送输入。
Portable 保留引擎实测值和实际提交命令的原生 dtype；不会为了统一格式转成 float32，
因为即使很小的关节目标量化也可能改变接触动力学。ManiSkill / RoboTwin 继续保留各自原生控制接口的 dtype。

每项 capture identity 包含自己的适配器、通用采集入口、复用的原生辅助代码、数据写入器和任务规格。
Panda 冻结真实加载的 `panda_v2.urdf`、包内 54 个资源，拒绝外链 DAE/GLB 或未登记格式；
Aloha 冻结当前 URDF 可达资源、SRDF 和控制配置共 42 个文件，并核对实际加载路径。
任一运行身份变化需要重做相应原生验收。共享生成 provider 的源码保持原样。

自动 HTTP 输入验收统一标记 `EXTERNAL_DEVICE_INPUT`，`hardware_validated=[]`。
网页键鼠交互检查证明 UI 事件传到控制接口；这两类证据均不证明真实人工操作者、实物手柄或 VR 硬件已验收。
`HUMAN_TELEOPERATION` 是所选键鼠/手柄输入通道标签，不是操作者身份认证。
源 family、TRAIN/DEV、计算锁、8 秒失联、取消清理和发布失败保留路径沿用 [采集生命周期](data-capture.md)。
原生采集数据是否可用于扩增，仍由对应来源适配器独立校验，不能仅凭“采集成功”承诺兼容。

离线原生验收使用 `scripts/validation/validate_native_capture.py`，只在独立数据目录启动局部验证服务；
其临时准入仅跳过尚不存在的采集证据，保留全部依赖与运行身份检查。生产 HTTP 没有绕过门禁的参数。

`scripts/validation/validate_capture_batch.py` 将逐条完整采集与独立数据审计串联，先运行 2 条小批，
再用不同种子运行 20 条正式批次。参数包括 `--task`、`--count`、`--seed-start` 和全新的
`--directory`；每会话最多 1200 控制步、600 秒、128 MiB，批次默认最多 2400 秒、2 GiB。
脚本不会自动重试失败种子，也不会写入门禁。批次目录的 `STOP` 文件使其在当前候选正常退出后停止，
已完成数据、失败报告和诊断日志均保留；批次记录还冻结验收输入策略自身的文件摘要。

RoboTwin 验收器使用手写外部反馈策略：先将红块移到中央工作区，再将绿块叠放其上；
逐包读取真实对象位置和 TCP，发送与设备相同的单臂速度、角速度和夹爪请求。
这验证协议和原生闭环，不执行原任务专家，也不代表人类操作者的任务成功率。
