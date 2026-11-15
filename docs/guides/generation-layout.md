# 生成模块局部整理（2026-11-13）

基点 `main@fa90146`。用户授权先完成影响清单、控制面迁移，再做 adjust_bottle
原生模块试点；每阶段局部验证通过后快进合入 main，不运行全量测试。
本轮不改变公共身份计算规则、模型适配、数据格式和原生录制逻辑。

## 阶段 1：影响清单

[源码身份基线](../validation/generation-layout-baseline-20261113.json) 保存 78 个 provider、
3 个采集后端、生成 worker、运行适配和外部策略消费者的实际摘要；列出以下七个
文件的源码摘要、provider 依赖和导入方。历史生成/采集证据另保存原字节摘要。
检查点 `checkpoint/2026-11-13-before-generation-layout` 保存已提交源码基点。

| 阶段 | 旧位置（相对 local_platform） | 新位置 | 配方资格影响 |
|---|---|---|---|
| 2 | generation/models.py | generation_control/models.py | 无 provider 覆盖 |
| 2 | generation/outcomes.py | generation_control/outcomes.py | 无 provider 覆盖 |
| 2 | generation/lifecycle.py | generation_control/dataset_lifecycle.py | 无 provider 覆盖 |
| 2 | generation/preview.py | generation_control/preview.py | 无 provider 覆盖 |
| 2 | generation/source_downloads.py | data_assets/transfers.py | 无 provider 覆盖 |
| 3 | generation/native_robotwin_adjust.py | generation/native_robotwin_adjust/__init__.py | 仅 robotwin_adjust_bottle_expert |
| 3 | generation/robotwin_adjust_assets.py | generation/native_robotwin_adjust/assets.py | 同上 |

阶段 2 只移动实现并更新导入及测试替身，不改变请求、存储和状态语义。阶段 3
保留 provider ID、module 名与现有文件/包加载规则，更新该 provider 的源码清单，
不改公共加载器；clean、randomized 两个配方需要新证据，其余 77 个 provider
的摘要必须不变。共享 native_robotwin 录制器与三份受校验的资产保持不变。

生成 worker 摘要覆盖整个 generation 目录，两个迁移阶段都会改变该摘要。
旧计划保持可查，提交时应被拒绝并提示重建；新计划重新冻结。不得重写旧计划
摘要或历史资格。阶段 1 对现行 8080 服务数据根的只读检查发现生成计划 0 个，
运行及排队任务均为 0；这不是对全部历史维护目录的扫描或清理授权。

## 验证范围与合入门槛

- 阶段 1：清单中的文件和引用核对、基线可重复计算、文档链接与差异检查。
- 阶段 2：请求/计划、旧计划拒绝、新计划执行、结果统计、数据集删除保护、预览、
  下载续传及官方获取相关局部测试。78 个 provider、3 个采集后端、运行适配与
  外部消费者摘要不变；完整 OpenAPI 不变。合后只补少量冒烟。
- 阶段 3：注册分发、语义资产防篡改、候选边界、冻结计划相关局部测试；每个
  adjust_bottle 变体以正式 NATIVE_VALIDATION 流程验证 1 条完整成功轨迹和官方
  LeRobot 导出/读回。每个变体最多 3 个候选、600 秒原生执行，顺序运行，不自动
  扩大范围或反复换 seed。若不能在预算内通过，试点保留分支，不合入 main。
- 原生试点只证明新代码的局部功能闭环；不冒充原先 20 条成绩、不覆盖旧证据。
  当前准入需要的新数据/导出必须保留；无用测试产物按逐文件清单清理。
- 本地原生试点从独立工作区运行，运行环境与资产使用既有工程绝对路径；不复制
  安装、不修改真实服务数据库。试点通过后核对主线实际代码/环境身份，再迁入
  可由现行服务读取的新证据；身份不一致或证据不可读回时不宣布恢复准入。

实际命令和结果见[验收记录](../validation/validation-generation-layout-20261113.json)。

## 阶段 2 结果

5 个模块按表迁移，导入及测试替身同步更新；归一化导入后的 AST 主体一致。
114 项相关测试通过；307 条路径的完整 OpenAPI、78 个 provider、3 个采集后端、
运行适配与外部消费者摘要不变，历史资格文件原字节保留。实际旧 worker 摘要被
拒绝，当前摘要通过核验。两个资产关联测试沿用了已退役的 GET 自动重试假设，
已在原 main 复现并按现有显式关联语义修正，仅改变测试、不恢复旧业务行为。

## adjust_bottle 试点结果

147 项注册、资产防篡改、候选边界与 worker 局部测试通过。包内资产校验代码
字节未变，包装函数除导入外 AST 一致；77 个无关 provider、3 个采集后端、运行
适配和外部消费者身份不变。公共加载器、worker 与原生录制器源码均未改动。

clean、randomized 在各自 3 候选／600 秒预算内各完成 1 条原生成功轨迹，官方
LeRobot 0.4.4 写入和逐帧读回分别为 127、122 帧，新身份下准入核验通过。
仅 GPU 1 串行运行，未重跑整套基准。既有专用导出目录不存在，本次通过支持的
SIM_PLATFORM_LEROBOT_PYTHON 配置复用 policy-robodojo-pi05 环境中的官方 0.4.4；
实际依赖版本写入验收记录，不声称使用了未安装的独立 CPU 导出锁。没有安装或
修改环境、模型和资产；旧 20 条成绩及历史 gate 原字节保留。

## 合入、证据迁入与清理

阶段 1、2、3 分别由 `f067122`、`de7ef0f`、`3dc48e9` 快进合入 main；阶段 2、3
各补做 4 项合后冒烟，全部通过。工作区和主线的 provider 摘要一致，用现行服务
配置重算的两个试点身份一致；新证据迁入后两个配方均恢复当前准入。

按保存的 38 文件清单，将两份新计划、作业、完整数据、导出和验收记录迁入原
服务数据根 `.local-data/maintenance/native-modules-20261108/robodojo-live`，不覆盖
旧文件。冻结计划、manifest 和验收记录保持原字节；仅清空新迁入作业的可变资产
引用，由现有启动登记流程重建目标数据库中的关联，独立试点数据库没有搬入。

原 systemd 临时单元在停止后自动释放，已根据工程保存的启动环境记录重建同名
单元，保持原入口、数据根、GPU 0、DISPLAY、库路径和日志。恢复后健康状态、
两份数据关联、1,142 条原有运行记录和完整 OpenAPI 均通过复核。

逐文件摘要与宿主进程引用核验后，删除本轮 CPU 临时数据、独立试点数据根和
两处与保留数据完全一致的发布暂存。现行服务中的完整数据集、官方 ZIP、不可变
验收记录、原始候选和精简日志保留。审计清单和命令日志位于本机忽略目录
`.local-data/maintenance/generation-layout-20261113/`；没有全量测试、模型重验、
依赖安装或远程推送。其余原生共享模块的整理仍未实施。
