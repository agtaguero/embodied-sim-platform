# 原生示范扩增

`maniskill.PushCube-v1.augment.v1` 与 `maniskill.PickCube-v1.augment.v1`
从已发布的同任务 Panda 示范生成新的原生 SAPIEN 轨迹。它们沿用生成计划、隔离
worker、计算锁、候选数/时间/步数/字节预算、取消与完整轨迹发布流程；配方仍须
通过当前代码和运行身份的原生验收才能进入网页可执行列表。

## 真实数据路径

1. 验证源 manifest、episode 摘要、任务、原生版本、机器人、控制模式、关节顺序、
   状态形状与夹爪阶段。当前适配器接受固定 ManiSkill 3.0.1 原生专家或本适配器
   的完整成功轨迹，且 manifest 必须具有平台原生执行产生的
   `native_success_verified: true`；导入的自声明成功标签不足以通过此门禁。
   任意旧导入轨迹缺少可验证语义时明确拒绝。
   Panda 夹爪命令保持源的 `[-1, 1]` 归一化值，由原生 mimic controller
   映射至 `[-0.01, 0.04] m`；适配器不另算或截断夹爪关节目标。
2. 从真实源 `command__environment_action` 的七个绝对关节位置，通过固定 Panda
   模型的 FK 派生 `panda_hand_tcp` 世界目标。数据明确标注为 FK 派生目标，
   不把测量关节位置当作命令，也不声称源曾记录不存在的 TCP 指令。
3. 用新候选 seed 初始化原生场景，再按实时原生状态树中的完整路径恢复源的
   初始 actor/articulation 状态。`BaseEnv.set_state_dict` 不恢复 controller，
   因而显式执行 controller reset，并恢复非空 controller state；逐叶核对误差。
   状态路径保存在 profile 中，不根据下划线猜测层级。
4. 对初始方块采样 ±2.5 cm 的 XY 平移；PushCube 的目标与方块同移，PickCube
   目标可在该位移基础上再独立平移 ±1 cm。该版本只覆盖平移子群，保持姿态、
   尺寸、机器人与相机配置；不支持旋转、缩放或跨引擎迁移。
5. PushCube 根据源中物体开始移动的位置划分接近/推动；PickCube 根据源夹爪
   闭合与随后关节开始移动划分接近/抓取/运输。接近阶段平滑接入对象平移，
   运输阶段平滑接入目标平移。保留每个源帧、夹爪命令和连续阶段标签。
6. 对变换后的源 TCP 目标做局部 IK，限制关节跃变和动作范围，再调用真实
   `env.step`。记录实际 RGB、qpos/qvel、完整原生状态、对象/目标/TCP 姿态、
   实际关节请求、源 FK 目标、新 TCP 目标、阶段和源帧号。最多在末尾追加
   20 个原生控制周期以稳定；成功仍由原生 `evaluate/info.success` 决定。

执行器不导入或调用任务 `solve`。因此扩增结果来自源的动作序列与对象参考系
变换，而非重新运行任务专家。原生 motion-planning 模块仅提供 Panda 模型与
FK/IK；每条轨迹注明 `task_expert_executed: false`。

## 家族和划分

候选 provenance 冻结源数据集 ID/摘要、源回合 ID/摘要、家族与 split。发布时
逐项检查其属于计划中的原始 manifest，再写入正式顶层 `source_family_id`；
TRAIN/DEV 必须继承，TEST 不可扩增。更换源身份、划分或配方适配器会被拒绝。

## 验证方法与范围

先运行现有 `scripts/validation/validate_generation_capability.py`，选择扩增配方、
隔离数据目录及 `--source-dataset-id`，再运行：

```bash
.venv/bin/python scripts/validation/validate_native_augmentation.py \
  --report <原生生成验收报告.json> \
  --source-directory <只读源数据集目录> \
  --output <独立扩增审计报告.json>
```

第二层审计检查真实初态位移、源初始关节恢复、完整源帧映射、夹爪继承、
源目标和新目标差异、实际关节命令变化、phase 完整、原生成功，以及家族/划分。
它不会开启线上门禁。原始 NPZ、RGB 与完整日志留在 `.local-data/validation/`，
Git 只保留代码、测试及精简验收记录。

当前验收使用已有原生专家轨迹作为示范，不能据此声称真实人工、实物手柄或
VR 操作已经采集通过；人工采集入口与设备验收范围见 [data-capture.md](data-capture.md)。
本实现不代表其余 ManiSkill 任务的扩增已完成。RoboTwin 使用独立的
[逐物理步扩增适配器](../benchmarks/robotwin-demonstration-augmentation.md)，支持范围与验收分别记录。

2026-10-24 的最终注册机制下，PushCube 与 PickCube 分别完成 20/20 个新场景，
没有拒绝候选；合计 2,886 个真实控制周期，来源/变换审计全部通过。
状态恢复最大误差为 `1.49e-8`，IK 位置最大误差小于 `1.02e-5 m`。
平台完整回归为 853 项通过、零跳过。固定代码、运行版本、源/输出摘要与完整
本机报告路径见[精简验收记录](../validation/validation-native-augmentation-20261024.json)。
