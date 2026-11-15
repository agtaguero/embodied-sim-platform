# 评测改造暂停交接（2026-11-13）

用户要求迅速收尾后暂停，等待自行 review。本轮停止新增修改、验证和重试，
不将未完成工作标为通过。现有正式长测服务保留运行，未取消其任务或修改冻结记录。

## Git 与 review 入口

- 分支：`codex/native-evaluation`；暂停前 HEAD：`dfb4c56`。
- `main` 仍为 `237c458`，未合入、未推送；暂停检查时工作区干净。
- 本文件是唯一新增的收尾文档，单独提交。没有新增产品代码改动。
- 全部需求、未完成项：[验收清单](../../guides/native-evaluation-acceptance.md)。
- 分阶段实现、测试、执行身份及在途记录：[模块进度](../../progress/native-modules-progress.md)。
- 当前完整平台回归：8184通过、0失败、1个控制环境无Torch的收集跳过；
  跳过模块的独立环境补验边界见既有回归记录，不声称本轮重新执行。
- ManiSkill完整独立对照：[26绑定/520例证据](../../validation/validation-maniskill-independent-native-full-20261113.json)。
- RoboCasa仍有数值差异：[实际GPU编译差异](../../validation/validation-robocasa-gpu-compiler-divergence-20261113.json)。
  固定同一autotune结果的控制实验未执行；第三原生进程因显存门禁未启动。

## 暂停时在途状态

正式服务 `sim-platform-g1-server.service`、PID1219787仍active。
ManiSkill独立批次和RoboCasa编译诊断均已退出，没有遗留这两项诊断进程。
以下为暂停检查时API快照，后续实际状态以服务为准：

| 执行 | 状态 |
| --- | --- |
| RoboTwin `rws-1e7929a553e3463894c0e930808c9041` | 3配置完成、1失败、1运行、95排队 |
| RoboDojo `rdj-eccba66f3d8c4099aff7773cbabc30a8` | 162配置排队 |
| RoboCasa `rcs-fe65e9ec05e14eb6a395fc9dd4b1f9a0` | pretrain 2500例排队 |
| RoboCasa `rcs-4a072a6e976847d8b6225f0d93463db5` | target迁移2500例排队 |

RoboTwin新增失败为 `beat_block_hammer:hard`，run `9eb256446d344068`：
原生身份预检在读取资产摘要时超过时间预算，尚未进入评测。未重试，不计任务失败率；
是否与并行诊断产生的资源竞争有关尚未核实。当前运行的是
`blocks_ranking_rgb:easy`，run `5c7952f085bd436f`。
这些状态不代表全量验收完成。既有只读结果/录像监测服务仍在运行。

## 保留与限制

- 原始正式结果、录像、冻结记录、失败日志、模型、环境及安装缓存保留。
- ManiSkill约109MiB重复参考副本已列清单；因PID3098/3100文件引用不可读，未删除。
- 历史正式数据的永久删除范围未获确认，未执行。
- 不自动开始新的诊断、修复、重试或合入；等待用户review后明确恢复。
