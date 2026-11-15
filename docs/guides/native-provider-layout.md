# 独立原生 provider 分批整理（2026-11-13）

从 `main@e5145ba` 继续，用户要求只做局部验证，不运行全量回归；每批通过后
线性合入 main。源码恢复点为 `checkpoint/2026-11-13-before-native-provider-layout`。
运行环境、资产、正式数据及历史资格不由 Git 标签备份，不在源码整理中删除。

## 范围与约束

优先单独影响少量配方的 provider，同名文件改为包，保留 provider ID 和 module
注册名。公共 loader、worker、原生录制器及身份算法不调整。私有辅助模块集中到
包内；不建立旧路径兼容壳。已经组织成包的独立 provider 不重复改动。

| 顺序 | provider | 配方数 | 调整 |
|---|---|---:|---|
| 1 | robotwin_semantic_roles_expert | 2 | 拆分入口、配方约束和语义状态校验 |
| 暂缓 | robocasa_mimicgen_drawers | 2 | main 预检源 provenance 绑定失败，尚未修改 |
| 暂缓 | robocasa_mimicgen_open_cabinet / open_fridge | 2 | main 预检源 provenance 绑定失败，尚未修改 |
| 2 | libero_suite_source_replay | 4 | 聚合入口及专属 source；4 个配方预检 READY |

共享的 native_robotwin、native_maniskill、robocasa_mimicgen 和大范围 registry
provider 留待独立批次评估，不将大量配方资格重验捎带进来。

每批重算全部 provider 的源码摘要（仅静态身份清单，不运行全部配方），确认只有
选中 provider 改变；采集后端、运行适配、外部消费者和历史资格文件摘要保持不变。
全局 worker 覆盖 generation 目录，因此旧计划的 worker 摘要必然失效；旧记录保持
原字节，重新执行应创建新计划，禁止回写旧摘要。

每个受影响配方以 NATIVE_VALIDATION 新计划验证 1 条完整成功轨迹及官方 LeRobot
导出读回，固定 seed=42、TRAIN、最多 3 候选、600 秒、2000 步和 1 GiB。
不扩大预算、不反复换 seed。失败批次保留独立分支，不合入主线。成功证据核对主线
实际身份后迁入当前服务，合并来源家族索引并保留原有映射；不覆盖旧计划和验收记录。
服务空闲检查后按原配置恢复，核对健康、原历史数量、API 和新数据关联。

本机审计脚本、日志、身份快照及逐文件迁入/清理清单保存在忽略目录
`.local-data/maintenance/native-provider-layout-20261113/`。仅清理本任务的临时测试
数据和已验证存在完整副本的发布暂存，保留现行准入所需的完整轨迹与官方导出。

## 第一批：语义角色

`native_robotwin_semantic.py` 拆为同名包内的 `__init__.py`、`contract.py` 和
`state.py`。函数/类主体 AST 除文件深度对应的默认工程根修正外一致；测试替身同步
指向实际状态模块，默认缓存位置仍固定到工程根。两个受影响配方为
move_playingcard_away.randomized 和 place_container_plate.randomized。

208 项注册、语义状态、防篡改、非稳定初态、缓存定位、独立审计及 worker 局部测试
通过。77 个无关 provider 及其余身份保持不变。两个配方各 1 个候选成功，官方 LeRobot 导出逐帧读回分别为 106、138 帧。
原生执行与资产未改动。验收使用既有 policy-robodojo-pi05 中官方 LeRobot 0.4.4，
未安装专用导出环境，未修改依赖。详见[精简验收](../validation/validation-native-provider-semantic-20261113.json)。


第一批提交 `40650c6` 已快进合入 main。合后 4 项冒烟通过，主线身份快照与已验证
工作区一致；两个配方在现行服务配置下均通过新身份准入和保留数组读回。
36 个本批新文件按摘要迁入，来源家族映射按键合并且旧映射保持不变；原服务配置、
1,142 条运行历史、完整 OpenAPI 和数据资产关联复核通过。先核对宿主进程引用及
保留副本摘要，再清理约 151 MB 试点/发布暂存和约 5 MB CPU 临时数据；保留现行
完整数据、官方导出、原始候选及不可变验收记录。

## 第二批：LIBERO suites

`source_replay_libero_suites.py` 与私有 `libero_suite_sources.py` 合为同名包的
`__init__.py`、`source.py`。保持 provider 和 module 注册名，包自动纳入私有源文件
身份；删除显式清单中的重复旧路径。目录解析、源准备及独立审计脚本直接使用新路径。
原生生成与源校验主体 AST 保持不变，仅修正导入和默认工程根深度。

137 项相关测试通过。2 项需要默认专用 LeRobot 环境的 CPU 导出测试跳过；本批每个
真实原生配方仍通过显式环境配置执行官方导出验收。77 个无关 provider、3 个采集
后端、运行适配、外部消费者和历史资格摘要保持不变；实际旧 worker 被拒绝，当前
worker 通过。4 个源配方按固定预算串行执行，各 1 个候选成功；官方导出读回分别为 76、71、113、
179 帧，均使用 MuJoCo CPU 和经校验的 Mesa llvmpipe，无 CUDA 设备暴露。详见
[精简验收](../validation/validation-native-provider-libero-20261113.json)。


第二批提交 `3610732` 已快进合入 main。合后 5 项冒烟、4 个配方的现行服务准入和
数组读回通过；主线身份与已验收工作区一致。120 个新文件迁入并重建 4 份资产关联，
来源家族账本保留旧映射，原有 1,142 条运行历史和 OpenAPI 不变。此前 adjust_bottle
及语义角色的 4 份不可变验收记录、保留数据和官方导出仍可读回；相应 provider
摘要未变，没有重跑或重写旧验收。清理本批约 147 MB 重复数据和约 0.3 MB CPU
临时数据；两批合计删除约 304 MB 逻辑文件大小，逐文件清单保存在上述审计目录。

## 保留范围与后续

本轮完成两个独立 provider、共 6 个配方的局部整理；没有全量测试、模型重验、
依赖安装或远程推送。每批每配方 1 条原生成功及官方读回只证明本次局部闭环，
不替代历史完整基准成绩。旧 worker 计划不再可用于新执行，旧记录原字节仍保留。

- drawers 的 2 个配方、open_cabinet/open_fridge 的 2 个配方，在本轮改动前的
  main 预检已报 adapted source provenance / fixed official binding 不一致。尚未
  修改这些模块；后续先核对冻结输入与实际转换器，必要时重新生成独立输入并局部
  验收，不能靠修改原 provenance 摘要解除门禁。
- `robocasa_mimicgen_multi_door` 涉及 4 个 provider / 4 个配方（包含上述开门
  依赖），不能按单个注册名误判为只影响 1 个配方。
- `source_replay_maniskill` 为 1 个 provider / 6 个配方，可作为下一轮评估对象；
  当前没有散落的专属 helper，需先确认拆分职责的实际收益再动源码。
- 共享 `native_maniskill` 为 28 / 61、`native_robotwin` 为 3 / 100，
  `robocasa_mimicgen` 为 42 / 43、`robocasa_mimicgen_tasks` 为 40 / 40，
  `source_replay_libero` 为 3 / 130。前数为 provider、后数为配方；这些留待更大
  范围的独立方案，不纳入本轮。已组织成包的独立 provider 保持现状。

两批及收尾文档在本地线性合入 main；检查点为
`checkpoint/2026-11-13-native-provider-layout`。本任务完成后释放专用 worktree、
删除 `codex/native-provider-layout`；其他对话的 storage-dedup worktree 保留，
不接管其文件或提交。

## 后续绑定排查与整理

上述双抽屉和开门预检问题的后续见 [MimicGen 局部整理](../records/2026-11/mimicgen-binding-repair.md)：
双抽屉修复和包结构已验收合入；两个开门 provider 的改动保留在 WIP 分支，
其中 OpenCabinet 固定 3 候选预算未产生成功轨迹，整批暂不合入。
