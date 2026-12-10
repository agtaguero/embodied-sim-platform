# 基准目录与入口

任务目录、依赖可用、模型准入和完整评测分别管理。六个基准使用自身任务、机器人与原生引擎，
不能从统一界面推断它们支持任意跨引擎运行。

六个基准的新默认评测范围、种子、初始化、步数、计分及并行约定见
[已确认默认协议](default-evaluation-protocols.md)。六个默认协议均可从各自的任务页进入。
各基准的实跑范围和完整预算验收进度见[迁移清单](../design/roadmap.md#默认评测协议迁移)。

| 基准 | 原生范围与说明 | 配置 |
| --- | --- | --- |
| [LIBERO](libero.md) | 五套件、Panda、MuJoCo | [规格](../../config/runtime-specs/libero/) |
| [RoboTwin](robotwin.md) | 双臂任务、clean/randomized、SAPIEN | [规格](../../config/runtime-specs/robotwin/) |
| [RoboCasa](robocasa.md) | 厨房任务、PandaOmron、MuJoCo | [规格](../../config/runtime-specs/robocasa/) |
| [ManiSkill](maniskill.md) | 多机器人原生任务、SAPIEN | [规格](../../config/runtime-specs/maniskill/) |
| [SimplerEnv](simpler.md) | Visual Matching，Google Robot 与 WidowX | [规格](../../config/runtime-specs/simpler/) |
| [RoboDojo](robodojo.md) | ARX-X5 双臂仿真与匹配策略 | [规格](../../config/runtime-specs/robodojo/) |

安装入口见[运行环境](../guides/runtime-layout.md)。以各规格中的 tasks.json、source.json、
协议文件和当前依赖检查为准，不在文档重复维护逐任务清单及文件摘要。
缺资源时显示实际原因，依赖检查通过不等于完成 rollout 或评分复现。

## 环境检查

`POST /api/runs` 按 benchmark_id/task_id/backend_id 创建环境检查，
`POST /api/batches` 对选定套件/任务批量提交，推荐使用 Idempotency-Key。
请求按任务原生选项限制机器人、控制模式、初态和预设；提交前检查全部成员。
默认使用任务清单的原生时长，显式缩短只能作为自定义检查。

工作台在 Benchmark 目录所选基准的任务列表发起整套检查。「运行记录」使用 `GET /api/runs?group_batches=true` 按批次聚合后再筛选、分页；检索具体任务名或运行 ID 可定位子运行。普通运行查询继续返回逐条运行。批次可查询、取消，覆盖率保留完整计划分母。random/zero 策略或短步检查不能作为模型成绩。
原生开发检查可使用 `scripts/validation/validate_benchmark_tasks.py`，输出到本次独占新目录。
模型评分从[固定评测方案](../guides/model-evaluation.md)进入。

## 生成与采集

当前仅接入有明确原生依据的专家、回放和官方扩增，见[数据合成](../guides/data-generation.md)。
目录空缺表示尚未确认/未接入，不推断上游绝无该能力。
在「数据合成 → 新建生成」选择「遥操采集」可录制示范。采集准入使用独立证据，见[示范采集](../guides/data-capture.md)。
