# 保留的验收证据

本目录保留配置、程序、回归测试读取的历史证据，以及部署或复验仍需要的交接记录。
各项结果对应记录中的版本。现行状态见[工程状态](../status.md)。

主要消费者包括 `config/generation/capability-gate.json`、采集能力索引、
生成展示及历史身份/资产回归测试。JSON 内的原始哈希、状态和路径不因文档整理而改写。
历史运行负载已退役，其中数组、录像与数据库路径可能不存在，不能据此声称当前读回通过。

## 本机与平台

[单人工作站基线复核](local-workstation-audit-20261220.md)记录旧实现分类、独立配方缺口与备份抽查的适用范围。

本机工作台的 π0.5 权重、前向验证和评测记录见[本机评测与可迁移绑定](workbench-pi05-portable-bindings-20261209.md)。

RoboDojo 准备耗时、单回合录像读回和 LIBERO 版本选择见[本机评测准备验收](evaluation-preparation-20261210.md)。

2026-12-10 的[平台联合评审](platform-review-fixes-20261210.md)涵盖运行进度、模型目录与报告、遥操来源和历史测试整理。

2026-12-06 的[平台联合代码评审验收](platform-review-fixes-20261206.md)记录了 86 项修复、数据库升级和原生执行验证。

2026-11-28 的[训练入口移除及七项审查修复](platform-review-fixes-20261128.md)记录了工作站和 PostgreSQL 双副本的验收结果。

## 原双卡工作站

各条仅证明对应站点、版本与时间窗口。新站的空库、GPU 组合和恢复资格须重新取得。
同一业务从隔离项目进入正式站时，先对照正式发布回执。

- [首轮恢复点](single-node-step0-20261128.md)、[etcd 与运行时盘迁移](single-node-k3s-etcd-20261129.md)、
  [原版本恢复和应用回退](single-node-deployment-gaps-20261129.md)。
- [资产与场景](single-node-assets-20261128.md)、[注册和授权](single-node-registration-20261128.md)、
  [会员试用](single-node-member-demo-20261128.md)、[登录迁接](single-node-login-handoff-20261130.md)、
  [公网试用问题](single-node-public-trial-20261130.md)及[正式公网升级](single-node-formal-public-20261130.md)。
- 双容器实跑及回收见 [LIBERO](single-node-paired-libero-20261128.md)、[RoboTwin](single-node-robotwin-20261128.md)、
  [SimplerEnv](single-node-simpler-octo-20261129.md)、[RoboCasa](single-node-robocasa-20261129.md)、
  [RoboDojo](single-node-robodojo-20261129.md) 和 ManiSkill 的
  [ANYmal-C](single-node-maniskill-ppo-20261129.md)、[末端控制](single-node-maniskill-peg-20261129.md)、
  [关节控制](single-node-maniskill-peg-joint-20261129.md)。
- [正式评测及录像](single-node-formal-evaluations-20261130.md)、[准备和启动](single-node-formal-evaluation-startup-20261201.md)、
  [生成、导出及恢复](single-node-prepared-generation-20261130.md)和[素材覆盖](single-node-evaluation-assets-20261202.md)。

第二轮上线验收的精简记录：

- [第二轮工作站交付](workstation-launch-20261127.md)：最终候选、正式原生/导出/训练、恢复与仍受限范围。
- [导出回执切换与真实包下载](export-download-20261127.md)：R-151、R-156 的隔离代码与 Chrome 阶段证据，后续正式大包见交付表。
- [LIBERO 回放镜像干净构建](libero-clean-build-20261127.md)：固定源码冷构建、发布和 K3s 拉取，后续同digest正式原生回放见交付表。

新增原生证据优先保存在实际运行实例中；需随源码保留的精简结果遵循[文档约定](../README.md#维护约定)。
删除前同时检查配置、程序、测试及保留证据之间的引用；`tests/fixtures/validation-legacy-files.json`
只是命名例外名单，不是永久保留清单。无消费者的旧报告通过 Git 追溯。
