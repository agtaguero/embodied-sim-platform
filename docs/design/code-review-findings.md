# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: fd1f9b8f11a35466fbd9cec533cf9db4f5a6ee92

专项复核已处理 R-306 至 R-321。修复和本机验证见[联合评审验收](../validation/platform-review-fixes-20261210.md)。

## 数据生成目录与原生验收

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-322 | 次要 | 复现 | `local_platform/generation/robocasa_shared/prepared_input.py:20` `prepared_input`；`local_platform/generation/robocasa_mimicgen_public/binding.py:100` `execution_binding`；`local_platform/robocasa_assets.py:264` `identity`；`local_platform/generation_control/display.py:445` `_advisory_mimicgen_assets` | 运行目录未迁移时，`prepared_input` 返回当前 `root`，tasks、drawers 等运行时改为传 `registered_root=root`，公开 MimicGen 绑定改为传 `portable=True`。两者校验的是同一份资产，但严格目录的 `catalog_asset_checks` 与展示扫描都以 `(root, sha, registered_root, portable)` 作缓存键，本范围前两类调用共用 `(root, sha, None, False)`，现在分成两个键，每次目录刷新对同一棵 RoboCasa 资产树做两次完整读取和摘要。临时测试在同一次 `catalog_asset_checks` 内按这两种参数各调用 3 次，`_collect` 执行 2 次；按本范围前的统一参数调用只需 1 次。新增测试 `len(pinned.calls) == 3` 也固定了这一行为。未迁移时应返回 `None`，或按清单实际记录的根路径归一化缓存键。 | `12fc42d6..fd1f9b8f` |
| R-323 | 次要 | 代码核对 | `local_platform/generation/native_validation.py:122` `inspect_evidence` | 新增的验收原因说明先执行 `evidence_meets_minimum`，不满足当前最低策略的记录一律返回“原生验收记录、数据集或导出包缺失或校验失败，请核对验收文件”。2026-11-16 起最低策略才要求 `export_code_sha256`，此前写入的完整本机记录因此被说成文件缺失或损坏；指南按这条提示让运维核对索引、记录、清单和 ZIP，而实际需要的是重新原生验收。只因策略过期而被拒的记录应给出“历史验收不满足当前要求，请重新验收”，或先比较身份与导出代码再检查最低策略。 | `12fc42d6..fd1f9b8f` |
| R-324 | 次要 | 代码核对 | `local_platform/generation/robocasa_shared/prepared_input.py:31` `prepared_input` | 运行目录未迁移、但当前官方源身份与准备记录不一致时（如原地重建源示范或资产使 `manifest_sha256`、`asset_bindings_sha256` 改变），`original == root` 命中迁移分支，报“Official source and HDF5 have different registered installation roots”，目录原因随之显示安装根不同。本范围前 drawers、tasks 运行时在此给出源身份不一致的报错。未迁移时应直接报告源身份与准备记录不一致。 | `12fc42d6..fd1f9b8f` |

## 数据生成工作台

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-325 | 次要 | 代码核对 | `apps/web/src/features/generation/GenerationTasksPanel.tsx:174` 状态筛选；`local_platform/generation_batches/api.py:11` `tasks`；`local_platform/generation_batches/service.py:401` `task_page` | 批次历史并入统一任务列表后，原批次视图的“归档范围”（全部／未归档／已归档）筛选随旧视图删除。`/api/generation-tasks` 和统一面板只支持类型、关键词和状态，已归档批次只能混在结果中显示“已归档”，归档无法用于收起旧批次。原 `GET /api/generation-batches` 列表接口（含 `status`、`archived`、`q`）前端已无调用，迁移后既未清理也未说明保留用途。应在统一列表补归档条件，或确认取消归档筛选并清理旧列表入口。 | `12fc42d6..fd1f9b8f` |
