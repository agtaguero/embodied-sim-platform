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

因此只恢复配置里的旧文件摘要仍会在下一层源身份检查被拒绝。此次不放宽校验、
不改旧计划或历史验收，也不将旧成功次数当作新身份验收。

新增 `scripts/setup/prepare_mimicgen_task_inputs.py`，只处理上述 4 个冻结任务：
校验官方仓库版本、重新执行现有无损转换器、比较全部 10 条 raw 示范的字段、
数组 dtype/shape/值和元数据，再执行官方 prepare_src_dataset。只允许新增
`.local-data/generation-inputs/` 下的目录；输出待审查的 binding-update.json，
不自动更新配置和准入。官方预处理只允许增加 datagen_info，原始 payload 必须不变。
旧 input/provenance/prepared 文件在操作前后检查摘要。

新输入使用独立目录，准备预算每任务最多 600 秒。首次 OpenDrawer 准备在导入阶段
发现 EGL 设备编号与 CUDA_VISIBLE_DEVICES 不符，尚未运行官方仿真；将两个编号统一为
物理 GPU 1 后继续，剩余准备预算扣除已用时间。该问题没有改变示范或运行环境文件。

后续按输入修复、drawers 包整理、开门包整理分别验收。原生配方每次使用固定 seed=42、
TRAIN、目标 1 条成功、最多 3 候选、600 秒、2000 步、1 GiB。预算内未通过的批次
不合入 main，不自动扩大候选数或换 seed。只对源码摘要受影响的 provider 重新验收。
新证据通过正式 NATIVE_VALIDATION 和官方 LeRobot 导出读回后，核对现行服务配置再迁入。

## 记录

本机诊断、命令、旧文件摘要、逐文件清理记录保存于
`.local-data/maintenance/mimicgen-bindings-20261113/`；新输入属于后续执行依赖，
不能当作临时测试产物删除。准备失败的暂存、重复 trial/publication 及 CPU 测试数据
在核对进程引用和保留副本后清理。详细结果随每批完成补记。
