# 五套机器人基准 · 0.11

本版本把工作台的活动目录收敛为 RoboCasa、LIBERO、RoboTwin、ManiSkill、SimplerEnv。基准固定到原生运行时与上游发布内容；同一入口不表示任务能够任意跨物理引擎运行。

## 目录与范围

| ID | 上游与固定任务范围 | 本地运行时 | 默认后端 |
|---|---|---|---|
| `robocasa` | RoboCasa365；365 个注册任务 | `.runtimes/robocasa` | MuJoCo |
| `libero` | Spatial / Object / Goal / 90 / 10，130 个任务 | `.runtimes/libero` | 固定 robosuite 1.4.0 / MuJoCo 2.3.7 |
| `robotwin` | RoboTwin 2.0，50 个双臂任务 | `.runtimes/robotwin` | SAPIEN |
| `maniskill` | ManiSkill 3.0.1，53 个正式任务 | `.runtimes/maniskill` | SAPIEN；按任务及安装能力使用 CPU / CUDA |
| `simpler` | 25 个官方便捷别名及 47 个原生场景条目 | `.runtimes/simpler` | SAPIEN / ManiSkill2 real2sim |

每份 `config/runtime-specs/<id>/tasks.json` 是可审查的目录：记录任务原生名称、套件、horizon、上游版本或源码 revision。清单摘要在提交时冻结，排队期间改变清单会使旧运行失败而不是换任务执行。

LIBERO-10 原有任务 ID 保持兼容；其他四套件使用 `suite/native_id`，避免同名任务混淆。各任务使用官方 BDDL、初态文件和原生成功判据。

ManiSkill 从官方注册表剔除控制单元测试、Empty、自由绘画和无成功判据的场景浏览模板；排除项及理由保留在 manifest。任务使用原生合法机器人、动作结构、控制模式及奖励模式，不再统一强制 Panda。数字孪生视觉任务和需要渲染材质的任务分别检查 CUDA / 渲染条件。ManiSkill 2 软体任务单独标为范围外。

RoboCasa 包含完整原子及复合任务目录，但固定上游的 dataset registry 对其中 48 项没有正式 horizon 映射；这些条目的默认时长仅用于环境检查，不能用于宣称官方评分复现。RoboTwin 暴露 clean / randomized 配置，并分别检查对象、机器人及背景资产。

Simpler 的便捷预设与底层变体分组展示，另从固定源码的 21 份官方脚本提取了 437 个去重环境参数预设：visual matching 256、variant aggregation 177、Bridge 4。`protocol-presets.json` 保留脚本摘要、相机、光照、场景和初始化网格。预设只绑定其原生任务，不接受任意环境参数；环境检查按回合种子选择网格位置并记录索引，短检查不代表已执行完整参数矩阵或复现论文得分。预设内容也计入冻结清单摘要。

## 安装

```bash
./scripts/setup/setup_benchmarks.sh all
# 或单独安装：
./scripts/setup/setup_benchmarks.sh libero
./scripts/setup/setup_benchmarks.sh maniskill
```

运行资产与源码置于项目 `.runtimes/`、`.cache/`，不提交 Git。安装器不下载示范数据、不覆盖其他 conda 环境、不静默重置不同源码 revision。RoboTwin 的运动规划依赖需要兼容 CUDA toolkit；安装脚本检查实际 `nvcc`。RoboCasa 可用 `ROBOCASA_ASSET_SOURCE` 指定已有资产以只读链接复用，仍须符合目标版本运行需要。

`all` 安装在某套基准失败后仍继续其他独立基准，最后汇总未完成项并返回非零状态；大型资产下载不会被标成安装成功。RoboTwin 的完整对象包与背景包分别约 3.74 GB 和 10.97 GB，缺少背景时不会开放 randomized 配置。

2026-10-23 资产更新后，本机 RoboTwin 对象、背景、机器人包均已完整，clean/randomized 各 50/50 项通过资产准入。已有原生短检查分别完成 46/50、44/50，其余是固定种子的初始物体不稳定，不是缺文件；模型真实短闭环复查及具体限制见[资产更新验收](../validation/validation-model-benchmark-assets-refresh.json)。资产到齐不保证每个随机初态都能成功初始化。模型评测页面可点击“刷新模型评测”立即重探测，新建计划会使用当前资产状态，旧计划不会自动扩容。

2026-10-23 从 [CenterGrasp 备份](https://github.com/robot-learning-freiburg/CenterGrasp)补齐 PickClutterYCB 配置（与官方 SHA-256 一致），从 [THU-VCLab 研究项目备份](https://github.com/THU-VCLab/Part-Guided-3D-RL-for-Sim2Real-Articulated-Object-Manipulation)补齐 57 个柜体、60 个水龙头模型，ManiSkill 资产准入提升为 **52/53**。全部 117 个模型的 127 个任务/模型组合均通过原生两步检查；PartNet 官方未提供校验值，不能保证备用包与 UCSD 原包逐字节一致。来源、校验值及验收范围见[镜像资产验收记录](../validation/validation-maniskill-asset-mirrors.json)。资产保存在 `.runtimes/assets/maniskill/data/`，下载包保存在 `.cache/downloads/maniskill/mirrors/`，现有运行环境和构建缓存保持不变。

柜门、抽屉任务初始化需要把手的渲染网格。现有执行器在 `state` 观测且 `capture_mode=none` 时关闭渲染器，会触发原生 `generate_mesh(...)[0]` 错误；运行这两项时使用现有 `capture_mode=preview` 或 `video`，其中 preview 已验证通过。本轮只补资产，未修改执行器或环境。唯一仍缺少资源的任务是 AssemblingKits，尚未找到可核验的镜像；上游恢复后可用 `PYTHONDONTWRITEBYTECODE=1 ./scripts/setup/setup_maniskill.sh --assets-only --assets AssemblingKits-v1` 重试，`--assets-only` 保证跳过依赖安装。

单项脚本也可直接调用，具体参数见脚本与其 `config/runtime-specs/`。例如：

```bash
./scripts/setup/setup_maniskill.sh --cuda --assets all
./scripts/setup/setup_robotwin.sh assets
./scripts/setup/setup_robocasa.sh assets
./scripts/setup/setup_simpler.sh
```

“本机环境”页面只配置这五套登记运行时的 Python 与源码路径。任务运行请求不能提交任意 Python 路径、模块或命令。控制面不导入仿真器；探针和任务在所选独立解释器中运行。依赖检查不代表全任务 rollout 已通过，真实验收报告独立保存。

## 单任务与套件

单任务继续使用 `POST /api/runs`，通过 `benchmark_id/task_id/backend_id` 指定原生绑定。可选字段按基准限制：

- LIBERO：`init_state_index` 为 0–49，环境检查各回合固定使用该初态。
- RoboCasa：`dataset_split=pretrain|target`；机器人使用原生默认。
- RoboTwin：`robotwin_task_config=clean|randomized`；原生 qpos 控制。
- ManiSkill：`robot_id`、`control_mode`、`observation_mode` 可选，缺省使用任务合法默认；`simulation_backend` 为 CPU 或 CUDA。
- SimplerEnv：`simpler_preset` 可选官方环境配置 ID；留空使用原生便捷预设。预设固定机器人、相机和控制模式，可选项由对应任务目录返回。

套件提交示例：

```json
{
  "benchmark_id": "libero",
  "suite": "libero_spatial",
  "episodes": 1,
  "seed": 42,
  "policy_id": "zero",
  "capture_mode": "none"
}
```

发往 `POST /api/batches`，建议带 `Idempotency-Key`。省略 `suite` 表示该基准全部任务；`task_ids` 可显式限定同一套件内的任务，重复或跨套件 ID 会被拒绝。省略 `max_steps` 使用各任务清单中的原生时长；显式填写则是自定义环境检查时长。

提交前核验全部成员，任一选定任务未就绪时整个批次拒绝，且不会留下部分运行。通过后全部任务与解释器身份在同一 SQLite 事务中保存，随后进入现有执行队列。`GET /api/batches`、`GET /api/batches/{id}` 返回完整成员状态；`POST /api/batches/{id}/cancel` 取消全部尚未结束的成员，已完成结果保留。

覆盖率是已成功执行任务数除以计划任务数。完整成功率只在所有任务执行完成且每回合都有原生成功判据时提供；失败、中断或取消不会被从计划中删除。批次用途明确为环境检查，`eligible_for_comparison=false`。

可用通用原生验收脚本逐项执行并保存证据；输出目录必须不存在，避免覆盖旧报告：

```bash
.venv/bin/python scripts/validation/validate_benchmark_tasks.py \
  --benchmark libero --steps 2 --workers 2 \
  --output .local-data/benchmark-validation/libero-new
```

该脚本每项启动独立执行器，验证真实退出码、来源身份和实际步数，并保留失败日志。单任务可用 `--task` 限定；显式 `--python` 与 `--source` 可选择已登记的本地运行环境。任务执行通过与机器人完成任务是两项不同结果。

RoboTwin 可加 `--robotwin-task-config clean` 或 `--robotwin-task-config randomized` 分别验收两套配置；后者需要完整背景与物体资产。报告会记录配置、任务清单摘要及实际物理推进步数，不会以动作调用次数代替物理执行。

## 模型与旧入口

已有三种公开 VLA 检查点继续按 LIBERO-10 固定协议评测。环境清单扩展不自动把这些权重标成兼容其他机器人或任务套件；不同输入、控制频率和动作空间需要相应的模型适配及验证。

Classic Control、MuJoCo Locomotion、独立 robosuite 四任务、Physics Lab、Isaac Cartpole 均不再接收新运行。旧倒立摆训练与模型上传返回 HTTP 410。历史运行、录像、模型下载和训练记录保留。2026-10-23 按当前依赖清理了旧 Isaac Sim 环境及 Cartpole 资产，保留 OFT 需要的 IsaacLab 环境、全部构建缓存和历史验收文件，详见[退役功能文件清理](../records/2026-11/project-layout-history.md#退役功能文件清理)。
