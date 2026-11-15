# 原生数据合成

当前按 [G2 交接](../records/2026-11/native-synthesis-handoff.md) 改造，仅保留 benchmark 原生专家脚本／策略、
示范回放、示范扩增三类能力。改造与验收进度见 [独立进度](../progress/native-synthesis-progress.md)。
官方提供能力、平台已接入、当前环境已验证是三个独立状态；注册配方不等于通过原生验收。
六基准完整能力矩阵和前端统一验收尚在推进，不能把历史报告当作本次通过结论。

## 范围与退役边界

- ManiSkill 保留官方规划器、官方策略与示范回放；RoboTwin 保留原生专家。
- RoboCasa 保留官方回放和 MimicGen，43 项 MimicGen 需要全部重新验收。
- LIBERO 保留官方示范回放；SimplerEnv、RoboDojo 的原生方法仍需核实锁定版本。
- 本版不做跨引擎合成。已移除跨引擎移植、自研对象参考系扩增、自研 YCB 几何专家及
  portable 自动生成／扩增。自定义资源专家合成也已移除，模型合成入口仍在清理。

Portable 的简化 Panda 任务、运动学与 MuJoCo 引擎仍由手动采集、资源评测和场景编辑
共享使用。手动采集使用独立条目 `portable.panda_push_cube.mujoco.capture.v1` 及独立门禁，
不属于 benchmark 原生合成。环境说明见 [手动采集环境](../../config/runtime-specs/capture-mujoco/README.md)。
旧环境、缓存与用户数据保留；旧合成报告仅作 [历史记录](../validation/validation-retired-portable-generation-20261024.json)。

## 配置、生成与发布

选择原生任务、机器人、方法和后端，设置成功轨迹目标、候选次数、时间、步数及容量预算。
预检通过后冻结执行计划；worker 按冻结身份生成、读回质检，只有合格轨迹进入数据集。
成功数、任务失败数、执行异常分别统计，异常不冒充任务失败。
示范回放使用固定来源并重新判定原生成功，不产生新的独立示范；MimicGen 使用已冻结的官方源池。
手动数据导入与格式导出独立于合成方法，不自动使原生配方获得准入。

数据达到目标时为 `READY`，不足目标但有合格轨迹时为 `PARTIAL`，没有合格轨迹时为
`REJECTED`。服务重启验证完成记录与计划摘要，不能仅凭 READY 数据集把未知退出作业
恢复为成功。导入格式成功而资产关联失败时显示关联错误，原数据保留并可重试关联。

配方准入读取 [当前能力门禁](../../config/generation/capability-gate.json)，并检查当前执行身份；
[历史能力索引](../validation/validation-generation-capabilities.json) 不作为当前写入目标。
每项证据绑定任务、方法、后端、机器人、控制方式、实现、解释器与依赖；身份变化须重验。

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

源示范与全部派生样本继承同一个 `source_family_id` 和 TRAIN / DEV 划分；TEST 禁止扩增。
导出后改名重导入也按内容识别同源，不能将同一家族放到不同划分。
业务数据不随评测运行记录删除。数据集支持原样 HDF5、受约束的 robomimic 布局及官方 LeRobot v3 导出，
并提供固定保留、保留策略预览及带引用保护的单版本删除；默认不会自动删除数据。
格式边界、动作映射与删除范围见[数据导出与保留管理](../design/generation-data-management.md)。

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

使用当前 worktree 的独立环境与数据根，明确设置 `SIM_PLATFORM_DATA`、runtime home、
日志和输出路径。不同数据根的计算租约不自动互斥，GPU 验收须协调资源，不能假设两个
服务会自行避让。不得修改其他任务的环境、数据库、队列或进度文件。

`scripts/validation/validate_generation_native.py` 检查原生专家轨迹；
`validate_generation_capability.py` 检查冻结计划、worker、候选账本与发布。
开发期 CPU 单元／接口检查不代替原生验收。G2 最终验证需通过前端统一提交真实任务，
逐项产出成功数据、通过质检，再经 [官方 LeRobot v3 写入与读回](../lerobot-export.md)。
真实浏览器还需检查不同尺寸、缩放、长文本及运行／失败／完成状态。

Git 仅保存实现、规格和精简证据。测试 fixture 在记录逐文件清单后清理；安装缓存、
官方原始数据、权重和资产保留。旧用户数据的永久删除仍需具体范围确认，目前未获此授权。
