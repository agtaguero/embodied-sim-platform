# 数据合成与示范扩增

目标是让已有任务逐步具备脚本生成和人工示范扩增能力，并允许同一任务绑定多个引擎。
本轮交付统一的数据与作业链路、两个原生专家适配器，以及 MuJoCo / Isaac Sim 的同任务验证入口。
**已有任务可以评测，不表示已经支持生成；已实现适配器，不表示每个任务已经通过生成验收。**
工作台的「已有任务的合成覆盖」和 `/api/generation-recipes` 显示这三种状态的实际差别。

## 本轮范围

| 任务族 | 已实现生成方式 | 引擎 | 边界 |
|---|---|---|---|
| ManiSkill | 12 个官方 Panda 规划器的统一录制适配 | SAPIEN / PhysX | 各任务、机器人和资产分别验收；不使用评测通过状态开放生成 |
| RoboTwin | 50 个原生双臂专家，clean / randomized 各自登记 | SAPIEN / PhysX | 记录实际驱动命令；规划失败和任务失败保留为拒绝候选 |
| Portable Panda PushCube | 脚本与对象参考系示范扩增 | MuJoCo、Isaac Sim | 同一独立任务的双引擎实现，机器人采用明确的简化碰撞几何与惯性 |
| RoboCasa、LIBERO、Simpler 及其余 ManiSkill 任务 | 待逐任务接入 | 原生引擎及后续绑定 | 保留原评测入口；目前不提供未验证的合成配方 |

本轮开放 8 个组合：ManiSkill 的 PickCube、PushCube、StackCube 脚本，RoboTwin 的 clean
stack_blocks_two 脚本，以及 Portable 推方块在两个引擎上的脚本与扩增。原生批量验收和
冻结作业链路分别保存证据，不能把历史批次的代码身份替换成新版本。

公开可提交组合以 [当前能力证据](../config/generation/capability-gate.json) 为准。
迁移前索引保留为[历史记录](validation/validation-generation-capabilities.json)，不再作为当前准入写入目标。
每项证据绑定任务、方法、后端、机器人、控制方式、实现摘要、解释器与依赖版本。
变化后配方会回到待验证状态；用户不能通过提交任意 Python 模块或脚本路径绕过登记。
真实轨迹数量及验收范围见 [本轮验收记录](validation/validation-data-generation.json)。

Portable 任务 ID 为 `portable_panda_push_cube_v1`，机器人为
`panda_7dof_primitive_pusher_v1`。两个引擎共享运动链、几何、质量、增益、采样与成功条件，
分别执行原生物理和渲染。这不是原有 Benchmark 的批量跨引擎移植，也不是官方 Panda
资产的等价认证。具体动力学约定见 [任务规格](../config/runtime-specs/generation-portable/README.md)。

## 使用流程

1. 打开工作台「数据合成」，选择任务目录、方法和已经验收的配方。
2. 设置目标合格轨迹数、候选次数、时间、单轨迹步数及容量预算，检查并冻结计划，再开始生成。
3. 页面分别显示目标、合格数、拒绝数和实际尝试次数；可查看日志、停止和重试。
4. 进入「数据集」查看已发布版本，逐帧回放真实 RGB、选择相机，或下载 ZIP。
5. 扩增时选择同任务的 READY 源数据集；源可以来自生成，也可以由人工采集后按下述格式导入。

可移植任务的扩增会改变物体 XY 和 yaw，把源示范中的末端目标转换到新的物体参考系，
重新求解 IK 并完整执行物理。当前要求同任务规格、同引擎、同机器人和同控制语义。
它不会直接复用源关节命令，也没有实现任意任务的自动分段、接触识别或通用 MimicGen。
已提供示范导入、扩增以及 Portable MuJoCo 的键鼠/手柄采集界面；详见
[原生示范采集](data-capture.md)。外部设备协议已实现，VR 与真机硬件实连仍待验收。

达到目标后数据集为 `READY`；用尽预算但已有合格轨迹时为 `PARTIAL`，没有合格轨迹为
`REJECTED`。失败候选不混入训练数据。取消保留完整候选和已发布结果。
服务重启不自动重跑失联仿真；作业会标为中断，显式重试沿用原计划、种子和已完成候选边界，
生成一个新作业及新数据集版本。重试不保证不同引擎的浮点轨迹逐帧一致。

生成和评测共用本机计算锁，避免同时占用单块 GPU。开发与 CPU 检查可以并行，
原生 GPU 验收串行执行；本轮没有实现多 GPU / 多节点生成调度。

## 数据合同与人工示范导入

每个数据集包含 `manifest.json` 与 `episodes/<candidate_id>.json/.npz`。
JSON 保存数据规格、来源、质量结果、源家族、划分和数组摘要；NPZ 使用无损压缩。
读取时禁止 pickle，校验字段、类型、大小、路径和 SHA256。

| 数组 | 长度 | 语义 |
|---|---:|---|
| `obs__*` | T+1 | 实际采集的 RGB 与本体状态，供策略使用 |
| `state__*` | T+1 | 仿真特权状态，默认不进入训练读取器的策略观测 |
| `command__*` | T | 实际提交的控制命令，和测量关节状态分开 |
| `rewards` | T | 环境奖励或明确说明的任务奖励 |
| `terminated`、`truncated` | T | 布尔终止标记，仅最后一个转换可为真 |
| `sim_time_ns` | T+1 | int64 仿真时间，从 0 开始严格递增 |

`profile` 必须明确关节顺序、控制含义、单位、坐标系、四元数顺序、相机与频率；不同机器人
不靠数组长度猜测语义。RoboTwin 每个观测区间包含最多 15 个物理子步的真实位置/速度驱动
目标和前馈力；`command__valid_substeps` 标记末尾不足 15 步的有效部分。它的原生
`joint_action` 字段是测量状态，不能冒充实际动作。

人工示范转换器可以调用仓库已有读写接口，输出同一合同：

```python
from local_platform.generation.dataset import write_episode, publish_dataset, export_dataset

# arrays 来自真实采集；metadata 包含 task_id/profile/provenance/quality/split/source_family_id。
episode = write_episode(staging_dir, "demo_0001", arrays, metadata)
manifest = publish_dataset(staging_dir, dataset_root, {
    "id": "human-demo-v1", "task_id": metadata["task_id"], "status": "READY",
}, [episode])
export_dataset(dataset_root / manifest["id"], zip_path)
```

在「数据集」上传原始 ZIP，或 `POST /api/datasets/import`，Content-Type 为
`application/zip`。上传与展开均受 512 MiB 限制，校验在有 CPU / 内存 / 时间上限的独立进程
执行。单条轨迹最多 512 MiB 未压缩数组；网页回放解码上限为 128 MiB，较大轨迹可下载读取。
导入通过只证明格式与完整性，`native_success_verified=false`，不把用户填写的成功声明
当作平台完成过仿真重放。扩增产物仍必须通过新场景中的原生任务成功和数据质量检查。

Portable 扩增源还需要 `command__ee_target_world_m`、`obs__joint_position_rad`、
`state__cube_position_m`、`state__tcp_position_m`，以及匹配的 `provenance.scene`、
`backend_id`、`robot_id`、`control_mode`、`task_spec_sha256`。缺字段时在计划阶段拒绝，
不会占用 GPU 后再猜测参考系。

源示范与全部派生样本继承同一个 `source_family_id` 和 TRAIN / DEV 划分；TEST 禁止扩增。
导出后改名重导入也按内容识别同源，不能将同一家族放到不同划分。
业务数据不随评测运行记录删除。数据集支持原样 HDF5 和受约束的 robomimic 离线布局导出，
并提供固定保留、保留策略预览及带引用保护的单版本删除；默认不会自动删除数据。
格式边界、动作映射与删除范围见[数据导出与保留管理](generation-data-management.md)。

官方轨迹可以通过独立 `SOURCE_REPLAY` 方法在当前原生环境中重放并重新采集 T+1 观察。
它不扩增场景，也不能用源成功标签替代当前环境成功判定；允许的固定来源、准备命令和
有限候选／同源划分门禁见[官方示范重放](generation-source-replay.md)。

训练侧直接读取结构化数据，不从 MP4 反解观测：

```python
from local_platform.generation.dataset import iter_transitions

for transition in iter_transitions(dataset_directory):
    # 返回观测、实际命令、奖励、终止和后继观测；state__* 默认不暴露给策略。
    consume(transition)
```

## 环境与验收

ManiSkill 评测环境的 NumPy 2.x 与现有 mplib 0.1.1 组合可运行环境，却会在原生
ArticulatedModel 规划初始化时崩溃。因此生成使用独立 `.runtimes/generation-maniskill/`：
NumPy 1.26.4、SciPy 1.15.3，其他 ManiSkill 固定依赖通过只读 `.pth` 复用。
安装过程不会升级或降级原评测环境：

```bash
python3 scripts/setup/setup_generation_maniskill.py
# 离线可额外传 --numpy-source 和 --scipy-source，指向已展开且版本匹配的 wheel 目录。
```

MuJoCo 本机复用 `.venv/bin/python`，Isaac Sim 复用保留的 `.runtimes/isaaclab/bin/python`。
新机器的独立安装入口为 `scripts/setup/setup_generation_portable.sh`。
运行时路径可以在工作台「本机环境」的三项数据合成环境中配置，也可以通过设置文件的 `runtimes.generation-maniskill`、`generation-mujoco`、
`generation-isaacsim` 的 `python` 覆盖。更改路径与依赖后需要新验收。
独立 worktree 通过 `SIM_PLATFORM_RUNTIME_ROOT` 指向实际环境所在工程，运行数据仍由
`SIM_PLATFORM_DATA` 或验收脚本的 `--data-dir` 单独隔离。

`scripts/validation/validate_generation_native.py` 和 `validate_generation_portable.py`
检查专家与完整轨迹；`validate_generation_capability.py` 进一步走冻结计划、独立 worker、
候选账本和数据发布，生成可审查的能力证据。生产 API 没有「跳过验收」开关。

原始日志、图像和数据保留在 `.local-data/validation/` 等本机输出目录；Git 只跟踪实现、
测试、规格和精简证据。作业状态在 `.local-data/generation/`，发布数据在 `.local-data/datasets/`。

## 后续覆盖顺序与完成条件

1. 扩大 ManiSkill 12 个现有规划器和 RoboTwin 50 个专家的逐任务批量验收；缺资产项单独补齐。
2. 为 RoboCasa、LIBERO、Simpler 及其余任务补专家或人工示范采集转换器，登记物体、末端、
   分段、接触和成功判据；缺少可靠专家的任务以示范扩增优先。
3. 先为抓取、堆叠、放置等已有任务实现对象参考系扩增及重试，再覆盖长时序与双臂接触任务。
4. 为每个需要多引擎执行的任务新增独立 BackendBinding，明确资产、接触、控制和成功语义，
   分别验收 MuJoCo 与 Isaac Sim；不能仅替换引擎名称便声称迁移完成。
5. 补硬件/VR 示范采集、更多训练格式导出及多 GPU 调度。

每个新增任务/方法/后端组合的最低完成条件：完整原生成功轨迹、真实动作与 T+1 终态对齐、
RGB 与原始状态可读回、预算内批量产出与失败统计、源家族不跨划分、版本身份可复核，
并将真实证据写入能力门禁。最终「全部已有任务可合成」以覆盖表达到全量为准。
