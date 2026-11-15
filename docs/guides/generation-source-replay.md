# 官方示范重放

`SOURCE_REPLAY` 在当前原生环境中执行固定官方示范的动作，重新采集每步 RGB、机器人观测、特权状态和当前任务的成功判定。只在开始时恢复一次源初始状态；执行期间不强制写回录制状态。它是有限源示范重放，不是新场景合成、跨机器人转换或示范扩增。

新增 LIBERO goal、object、10、90 各一个官方来源采用独立的软件渲染 provider，
已完成当前身份 80 条／81 候选与 8,882 条原始命令审计；见
[跨 suite 来源、安装与验收](../benchmarks/generation-libero-suite-replay.md)。以下八源保留既有身份和历史证据。

## 来源与准备

允许的任务、固定版本 URL、压缩包及解包文件大小与 SHA-256 在
[`config/generation/official-sources.json`](../../config/generation/official-sources.json)。
HTTP 请求、生成计划和作业均不能提供任意 URL、Python 模块或模型权重。

| 源 | 原始下载量 | 当前绑定 |
|---|---:|---|
| ManiSkill PokeCube-v1 | 22,891,027 B | Panda / pd_ee_delta_pos，761 条源轨迹 |
| ManiSkill RollBall-v1 | 16,730,968 B | Panda / pd_joint_delta_pos，830 条源轨迹 |
| ManiSkill AnymalC-Reach-v1 | 38,479,977 B | Anymal C / pd_joint_delta_pos，1,022 条源轨迹 |
| ManiSkill PushT-v1 | 35,715,188 B | Panda Stick / pd_joint_delta_pos，999 条源轨迹 |
| ManiSkill TwoRobotPickCube-v1 | 25,812,836 B | 双 Panda Wristcam / pd_joint_delta_pos，983 条源轨迹 |
| ManiSkill TwoRobotStackCube-v1 | 28,189,423 B | 双 Panda Wristcam / pd_joint_delta_pos，1,007 条源轨迹 |
| LIBERO spatial：bowl on cookie box | 507,189,857 B | Panda / OSC_POSE，50 条源轨迹 |
| LIBERO spatial：bowl between plate and ramekin | 508,779,600 B | Panda / OSC_POSE，50 条源轨迹 |

首批两个 ManiSkill 包共 39,621,995 B；新增四个包共 128,197,424 B，加上选定 HDF5/JSON 安装文件共 323,512,236 B。两个 LIBERO 文件共 1,015,969,457 B。ManiSkill 包含的 `.pt` 策略权重和视频不解包、不加载；仅提取登记的 HDF5/JSON 文件。LIBERO 使用官方人类示范 HDF5 的动作、初始状态和模型 XML；不把源文件自带的成功标签当作本次成功证据。

官方来源为 [ManiSkill Demonstrations](https://huggingface.co/datasets/haosulab/ManiSkill_Demonstrations/tree/d674485bbffdd533914e52d272fdda34c0515608/demos) 和 [LIBERO datasets](https://huggingface.co/datasets/yifengzhu-hf/LIBERO-datasets/tree/f13aa24a3da8c43c7225569f28c562979fa0e35a/libero_spatial)。源集合规模不是当前原生回放成功率。

这两份 LIBERO 文件没有嵌入 BDDL 文本：顶层元数据使用正式任务名，旧 `env_args` 和模型仍包含采集时的 `chiliocosm` 路径。登记表逐份冻结正式任务名、旧任务路径、语言描述和当前原生 BDDL 摘要；不把旧路径交给环境构造器。模型仅将已知资产后缀映射到固定 LIBERO/robosuite 资产树，并规范化在绝对资产路径下不生效的编译器搜索目录，保留源模型的动力学参数。当前任务的 BDDL 成功谓词必须实际通过。

从工程根目录显式准备一个来源：

```bash
.venv/bin/python scripts/setup/prepare_generation_sources.py maniskill-PokeCube-v1
.venv/bin/python scripts/setup/prepare_generation_sources.py maniskill-RollBall-v1-joint
.venv/bin/python scripts/setup/prepare_generation_sources.py maniskill-AnymalC-Reach-v1-joint
.venv/bin/python scripts/setup/prepare_generation_sources.py maniskill-PushT-v1-joint
.venv/bin/python scripts/setup/prepare_generation_sources.py maniskill-TwoRobotPickCube-v1-joint
.venv/bin/python scripts/setup/prepare_generation_sources.py maniskill-TwoRobotStackCube-v1-joint
.venv/bin/python scripts/setup/prepare_generation_sources.py libero-spatial-on_the_cookie_box
.venv/bin/python scripts/setup/prepare_generation_sources.py libero-spatial-between_the_plate_and_the_ramekin
```

离线可追加 `--archive <已下载文件>`，仍须通过登记摘要。独立 worktree 使用 `--runtime-root /绝对路径/主工程`。归档放在 `.cache/downloads/source-replay/`，完整核验后的数据源放在 `.local-data/source-replay/<source_id>/`；这些路径被 Git 忽略。准备过程保留既有来源，不覆盖内容不符的目录。下载有大小、时间和重试上限；分段响应检查范围，最终完整文件检查大小和摘要。截断、缺失或被替换的文件不会进入可用目录。

原生作业不联网安装资源。ManiSkill 复用专用 `generation-maniskill` 环境及项目中已安装的 PhysX GPU 库。LIBERO 的 h5py 依赖可以通过只读基础环境的独立 overlay 准备，不修改评测环境：

```bash
.venv/bin/python scripts/setup/setup_generation_libero.py \
  --h5py-wheel .cache/wheels/simpler/h5py-3.11.0-cp310-cp310-manylinux_2_17_x86_64.manylinux2014_x86_64.whl
```

该命令只接受固定摘要的 Python 3.10 h5py 3.11.0 wheel，创建 `.runtimes/generation-libero/`；不升级已有 NumPy、MuJoCo、robosuite 或 LIBERO 源码。
两个重放提供者均将各自运行环境的 h5py 版本纳入执行身份。
ManiSkill 重放还冻结所绑定机器人的完整资产树：Panda 包内资产或 Anymal C 独立资产，包含 URDF、网格与材质依赖文件。新增、删除、替换或链接到树外的资产均不能复用原执行身份；worker 在启动环境前重新核验，原生包的实际资产路径也必须一致。此检查仅属于官方源重放，不改变规划器或示范扩增的运行身份。

## 计划、成功和划分

网页选择目录与“官方示范重放”，或通过现有 `/api/generation-plans` 使用 catalog 返回的 `recipe_id`。不填写 `source_dataset_id`，来源由已验证的配方固定。请求仍使用目标回合、候选数、控制步、时间、数据容量和 TRAIN/DEV 预算。

种子确定源列表中的起点。候选索引顺序选择不同源轨迹；候选数不可超过已准备的源轨迹数量，不循环复制源数据来凑目标数。失败轨迹保留在候选账本，只有当前原生任务成功且含完整终态观测的轨迹才发布。失败预算耗尽可以没有数据集，不能声称生成成功。

同一个官方包、任务和源 episode 的家族身份不随计划、种子、生成器版本或输出图像变化而改变。已有 TRAIN 家族不能进入 DEV，反向同理；创建计划、提交和发布均检查这条约束。重试复用候选账本，继续遵守原来源及预算。

计划冻结本地文件摘要、官方任务及控制模式、源模型/重置约束、原生运行身份和提供者源码。工作进程再次校验源内容与 episode 索引。HDF5 外部/软链接、虚拟数据集及外部原始存储被拒绝；JSON 解析有大小上限。LIBERO 只将官方模型中的资产路径重定位到校验过的原生资产树，不执行源 metadata 中的任意构造代码。

## 动作与训练限制

所有发布轨迹维持 `T` 条命令和 `T+1` 帧观察。`command__environment_action` 是实际提交给 `env.step` 的原始源命令，不是测量关节状态，也不是内部裁剪后的物理目标。部分 ManiSkill RL 源命令超过 `[-1,1]`；固定原生控制器按自身规则裁剪和缩放。profile 明确输入单位为 `normalized_requested`、字段顺序和内部处理方式，provenance 记录源及实际回放后端。

动作维度随机器人与控制器绑定：PokeCube 的 Panda 末端位置增量为 4 维；RollBall 的 Panda 关节增量为 8 维；PushT 的 Panda Stick 为 7 维且没有夹爪；Anymal C 为 12 维且没有夹爪；双 Panda Wristcam 为固定顺序的 16 维（`panda_wristcam-0` 的 7 关节与夹爪，然后 `panda_wristcam-1` 的 7 关节与夹爪）。双臂通过上游原生 `FlattenActionSpaceWrapper` 展开，不裁剪、重排或改变源动作 dtype；展开前校验原生 agent 顺序、各 8 维形状和输入范围。Anymal 关节增量缩放范围为 ±0.225 rad，Panda 为 ±0.1 rad。LIBERO 的 OSC_POSE 是 7 维接口。

这些数据不能无条件混成同一模型动作头，也不等同于任意机器人可直接训练。现有 HDF5 导出可以保留数据；robomimic 布局导出仍需明确动作范围和观测选择，只承诺离线布局，不承诺原生环境 rollout 或训练收敛。见[数据管理与导出](../design/generation-data-management.md)。

新增四项源逐份冻结采集版本、环境参数与每条控制器声明，校验 7/12/16 维 float32 动作和完整 T+1 原生状态。Anymal 源有两条同时带 `success=true`、`fail=true` 的历史标签；这些标签不参与发布成功判定。实际结果始终使用当前原生谓词：Anymal 距目标小于 0.35 m 且未跌倒；PushT 的 T 形覆盖率至少 0.90；双臂 Pick 到达 0.025 m 目标范围且右臂静止；双臂 Stack 满足堆叠几何、底块距目标小于 0.06 m 且双方释放。不得以旧注释或源标签替代当前实际执行。

## 验收边界

首批四个组合各完成 20 条原生成功轨迹，共 80 个独立源家族、4,657 步原始命令；当时完整回归 882 项通过。cookie-box 首批在 120 秒预算内完成 19 条，保留失败报告后通过现有重试流程仅补采一条，19 条既有轨迹的摘要保持一致。历史证据见[首批验收记录](../validation/validation-generation-source-replay-20261024.json)。这些计数只覆盖当时冻结源与控制模式，新增布局及资产身份不继承旧门禁证据。

新增四项及原有四项已在本轮源码、运行环境和机器人资产身份下各重新完成 20 条原生成功轨迹，共 160 个独立源家族、7,172 步原始命令。全部通过原命令 dtype／逐值、T+1、当前原生成功、源家族及划分审计；[本轮验收记录](../validation/validation-generation-source-expansion-20261024.json) 保留报告摘要与所有失败候选的记录位置。

| 当前绑定 | 正式成功／尝试候选 | 原始命令数 |
|---|---:|---:|
| AnymalC-Reach | 20 / 20 | 1,169 |
| PushT | 20 / 51 | 597 |
| TwoRobotPickCube | 20 / 25 | 578 |
| TwoRobotStackCube | 20 / 21 | 337 |
| PokeCube | 20 / 26 | 316 |
| RollBall | 20 / 20 | 905 |
| LIBERO cookie box | 20 / 20 | 1,697 |
| LIBERO between plate and ramekin | 20 / 21 | 1,573 |

PushT 首次小批为 0 / 6，原报告保留。单例诊断发现初态匹配，但接触后状态逐渐偏离源轨迹；最高覆盖率约 0.519，未达到当前原生 0.90 阈值。尚不能据此确定唯一原因。上游回放工具也提示 GPU PushT 对轨迹漂移敏感，建议匹配并行环境数；官方源使用 1,024 个环境，本实现逐条使用 1 个。随后从 seed 48 的有限起点完成 2 / 2 小批，再以独立输出完成 20 / 51 正式批。全程未改写命令、降低阈值或中途强制状态。通过门禁只说明当前绑定能够产生经过成功检查的完整轨迹，不保证每条官方示范都能重放成功；前期小批不能和正式批累加为更多独立源家族。

来源成功标签、安装完成、接口注册均不会自动开放配方。每个任务／控制模式／当前代码及运行身份必须有真实成功轨迹证据才能通过 catalog 门禁。源的旧收集版本与当前安装版本不同，可能发生动力学或控制差异；这种失败不能用逐帧强制状态或改写动作掩盖。

真实验收使用 `scripts/validation/validate_generation_capability.py`，独立输出报告和 evidence JSON，审核后再纳入能力门禁。开发诊断失败及后续最终验收分别保存，不修改旧报告。

独立验收数据集还执行源动作逐值审计，验证命令 dtype、每个数值、规范源家族、划分和 T+1 观察。该审计使用新建的验收目录；历史导入别名需另外核对其家族账本。

```bash
.venv/bin/python scripts/validation/validate_source_replay.py \
  /绝对路径/验收目录/datasets/dataset-gen-... \
  --report /绝对路径/验收目录/source-audit.json
```
