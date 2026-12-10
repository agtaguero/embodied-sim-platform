# 保留的验收证据

本目录只保留仍被当前配置、程序或回归测试引用的历史 JSON 及其依赖。
它们是特定版本的输入/证据，不是当前能力列表；现行状态见[工程状态](../status.md)。

主要消费者包括 `config/generation/capability-gate.json`、采集能力索引、
生成展示及历史身份/资产回归测试。JSON 内的原始哈希、状态和路径不因文档整理而改写。
历史运行负载已退役，其中数组、录像与数据库路径可能不存在，不能据此声称当前读回通过。

本机工作台的 π0.5 权重、前向验证和评测记录见[本机评测与可迁移绑定](workbench-pi05-portable-bindings-20261209.md)。

RoboDojo 准备耗时、单回合录像读回和 LIBERO 版本选择见[本机评测准备验收](evaluation-preparation-20261210.md)。

2026-12-06 的[平台联合代码评审验收](platform-review-fixes-20261206.md)记录了 86 项修复、数据库升级和原生执行验证。

2026-11-28 的[训练入口移除及七项审查修复](platform-review-fixes-20261128.md)记录了工作站和 PostgreSQL 双副本的验收结果。

正式站六项评测的输入版本、只读挂载覆盖、公网会员回合与首动作耗时见[单机正式评测的素材覆盖](single-node-evaluation-assets-20261202.md)。

第二轮上线验收的精简记录：

- [第二轮工作站交付](workstation-launch-20261127.md)：最终候选、正式原生/导出/训练、恢复与仍受限范围。
- [导出回执切换与真实包下载](export-download-20261127.md)：R-151、R-156 的隔离代码与 Chrome 阶段证据，后续正式大包见交付表。
- [LIBERO 回放镜像干净构建](libero-clean-build-20261127.md)：固定源码冷构建、发布和 K3s 拉取，后续同digest正式原生回放见交付表。

新增原生证据优先保存在实际运行实例中；需随源码保留的精简结果遵循[文档约定](../README.md#维护约定)。
删除前同时检查配置、程序、测试及保留证据之间的引用；`tests/fixtures/validation-legacy-files.json`
只是命名例外名单，不是永久保留清单。无消费者的旧报告通过 Git 追溯。
