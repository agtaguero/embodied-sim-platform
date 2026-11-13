# MimicGen 小范围输入修复与整理（2026-11-13）

基点 `main@867bc26`。用户授权排查双抽屉和两个开门 provider，修复后继续分批整理；
仅局部测试和选中配方的有界原生验收，不执行平台全量回归。源码恢复点为
`checkpoint/2026-11-13-before-mimicgen-bindings`，不包含忽略数据。

## 根因与修复边界

4 个任务为 OpenDrawer、CloseDrawer、OpenCabinet、OpenFridge，涉及 3 个 provider。
原始及 prepared HDF5 全文件 SHA 均与冻结配置相符，没有发现示范数组损坏。

1. 集成提交 `6aca9b1` 将 4 个 `input_provenance_sha256` 从主线已更新值恢复为旧值。
   当前磁盘文件的实际摘要与该提交父版本的配置完全一致，与现行配置不同。
2. 旧 provenance 中的 `source_identity.asset_bindings_sha256` 对应迁移前的外部
   资产路径。使用 2026-11-03 迁移前资产清单的逐文件 `resolved_path`，可以重算出
   4 个旧摘要；当前本地化路径的摘要不同。其余 source identity 字段一致。
3. 同一提交还把选中配置的 assets_manifest_sha256 改为本机不存在的清单摘要。
   本机实际清单为 `bfc5ef97…`，与已验收的 2026-11-07 迁移清单原字节一致；
   后续对其全部资产重新读回核验，再仅更新选中配置。此前预检在该门禁处停止，
   没有创建原生作业或消耗候选预算。

因此只恢复配置里的旧文件摘要仍会在下一层源身份检查被拒绝。此次不放宽校验、
不改旧计划或历史验收，也不将旧成功次数当作新身份验收。

新增 `scripts/setup/prepare_mimicgen_task_inputs.py`，只处理上述 4 个冻结任务：
校验官方仓库版本、重新执行现有无损转换器、比较全部 10 条 raw 示范的字段、
数组 dtype/shape/值和元数据，再执行官方 prepare_src_dataset。只允许新增
`.local-data/generation-inputs/` 下的目录；输出待审查的 binding-update.json，
不自动更新配置和准入。准备入口先校验资产清单与全部资产字节；替换过期清单
绑定时需要显式传入已审查摘要，不能自动信任磁盘上的任意清单。官方预处理只允许增加 datagen_info，原始 payload 必须不变。
旧 input/provenance/prepared 文件在操作前后检查摘要。

新输入使用独立目录，准备预算每任务最多 600 秒。首次 OpenDrawer 准备在导入阶段
发现 EGL 设备编号与 CUDA_VISIBLE_DEVICES 不符，尚未运行官方仿真；将两个编号统一为
物理 GPU 1 后继续，剩余准备预算扣除已用时间。该问题没有改变示范或运行环境文件。

后续按 drawers、开门两批推进，每批将输入修复和包结构整理一起验收最终身份，
避免同一配方在紧接着的迁移前后重复验收。原生配方每次使用固定 seed=42、
TRAIN、目标 1 条成功、最多 3 候选、600 秒、2000 步、1 GiB。预算内未通过的批次
不合入 main，不自动扩大候选数或换 seed。只对源码摘要受影响的 provider 重新验收。
新证据通过正式 NATIVE_VALIDATION 和官方 LeRobot 导出读回后，核对现行服务配置再迁入。

## 记录

本机诊断、命令、旧文件摘要、逐文件清理记录保存于
`.local-data/maintenance/mimicgen-bindings-20261113/`；新输入属于后续执行依赖，
不能当作临时测试产物删除。准备失败的暂存、重复 trial/publication 及 CPU 测试数据
在核对进程引用和保留副本后清理。详细结果随每批完成补记。

初次仅修复绑定的 OpenDrawer 试运行已完成 1 条成功轨迹及官方导出（201 帧）；
在额外准入复查时正常停止，未运行其他配方。这份旧代码身份的证据不用于包整理准入。
最终 drawers 验收中 OpenDrawer 限为剩余 2 候选、580 秒（已用 19.888 秒），seed 不变。

## 包职责与验收边界

`generation/robocasa_mimicgen_drawers/` 使用 `__init__.py` 保留生成入口，
`runtime.py` 管理冻结执行绑定，`source.py` 负责输入转换，`lineage.py` 校验来源。
四个文件除导入路径和默认工程根深度外，逻辑 AST 一致；不保留旧路径转发壳。
注册器递归纳入包内源码，因此删除原注册清单中已搬入包内的重复私有路径。

每次正式验收本身都会在导出前后验证当前执行身份；验收脚本再核对新记录并遍历
保留数组，合入后核对主线 provider/worker 摘要、现行运行配置、输入字节及本机证据读回。
代码与环境一致时不重复刚完成的全资产扫描或原生试运行。
其他配方、其他 seed、完整基准成绩、模型资格和全局能力门禁均不在本轮覆盖范围。

OpenDrawer 在仅修复绑定和完成包整理后各执行的首个候选，保留数组 NPZ 的
SHA256 完全相同；这是迁移前后同一 seed 的实际轨迹字节对照，不用于替代新身份验收。

## 双抽屉批次结果

198 项相关测试通过，输入工具路径防护补充后另复核 9 项通过；未跑全量。
OpenDrawer 用 1 个候选成功（201 帧），CloseDrawer 用 3 个候选达到 1 条成功
（122 帧，前 2 次为任务未成功）；两者均通过正式原生验收与官方 LeRobot 0.4.4
写入读回。77 个无关 provider 摘要保持不变，旧输入 12 个文件与历史门禁原字节保留。
详见[双抽屉精简验收](validation/validation-mimicgen-drawers-20261113.json)。

双抽屉提交 `4e5b563` 已快进合入 main；主线 4 项冒烟通过，provider 与 worker
摘要和验收工作区完全一致。当前服务运行配置、冻结输入、10 份本机准入记录
（原有 8 份 + 新增 2 份）、保留数组与官方导出读回通过。服务数据根、1,142 条
运行历史及完整 OpenAPI 均未变化。合后没有再次运行原生候选或全资产扫描。

已清理双抽屉 trial/publication 与合后临时文件 93,762,751 字节，以及已替代
预试运行的重复数组、过时导出和临时数据库 51,037,720 字节（均为逻辑文件大小）。
预试运行元数据明确标为 metadata_only；其中 OpenDrawer 数组与保留的最终候选
逐字节相同。当前有效数据、原始输入、4 组重新准备的输入及环境/资产均保留。

补充对照旧、新 prepared 的全部官方 datagen_info：四个任务分别 80 / 80 / 120 / 120
个数据集，dtype、shape 和 tobytes() 全部一致。输入重建没有改变官方子任务标注。

## 开门批次暂缓合入

两个开门 provider 的绑定修复和同名包整理已实现，70 项局部测试通过。
仅 OpenCabinet / OpenFridge 两个 provider 的源码身份新增变化；共享关门实现未动。
独立辅助工作区的最终代码身份用于验收，随后只将对应改动保存在
`codex/mimicgen-bindings` 的 WIP 提交，不合入 main。

- OpenCabinet：预检 READY，3 个候选均为 TASK_FAILURE，0 条成功，约 72.6 秒；
  无执行错误，停止原因为 candidate_budget，没有换 seed 或扩充预算。
- OpenFridge：第 3 个候选成功，约 55.5 秒，正式原生验收与官方导出读回 436 帧。
  证据仅保留在隔离试验区，不用于 main 中尚未修复的旧实现。

两个 provider 共享此次迁移的包，不能把 OpenFridge 的成功作为整批通过。
后续先针对 OpenCabinet 失败候选决定小范围验证方案；不改官方算法、成功判定或
历史门禁，也不自动扩大预算。详见[待完成批次记录](validation/validation-mimicgen-open-pending-20261113.json)。

开门试验区保留供继续验收使用；已核对并删除 9,543,634 字节 publication 重复副本，
成功证据及数组仍可读回。两个原生脚本均已退出。辅助工作区在变更保存在任务分支后
释放；该任务分支及其工作区因未通过批次而保留。所有剩余修改均属本任务，无远程推送。
