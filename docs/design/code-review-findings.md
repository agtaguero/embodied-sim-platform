# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: d9f898b093deab6b489bd752bf9a351470c963f0

专项复核已处理 R-306 至 R-332。修复和本机验证见[联合评审验收](../validation/platform-review-fixes-20261210.md)。

## 托管数据重检与分页

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-333 | 重要 | 复现 | `local_platform/data_assets/published.py:266` `_state`、`:432` `check`、`:334` `ensure_published`；`local_platform/data_assets/dataset_inspection.py:98` `main`；`local_platform/cluster_pod/handlers.py:170` `run_cli`；`local_platform/cluster_execution/runner.py:347` `RemoteHandle.wait` | R-331 的修复（`5282fe35`）把集群模式下非 `metadata_only` 重检的任何 `RuntimeError` 都转成 503“托管核验未能完成，请稍后重试”，并保留旧状态。但远程检查器正是用这条路径报告文件问题：`dataset_inspection.main` 写入 `ok: False` 后以 1 退出，`run_cli` 抛 `RuntimeError`，尝试记为 `failed`，`wait` 再抛 `ClusterExecutionError`（`RuntimeError` 子类）。因此 NPZ 损坏、清单摘要不符等真实损坏在“重新核验托管文件”时不再记为 `CORRUPT`，只会反复提示重试。临时测试在 `_state` 边界注入该异常：`check-managed` 返回 503 并带 `Retry-After`，版本仍显示 `AVAILABLE`。升级后处于“待核验”的版本若在新检查器下不合格，会一直停在待核验并提示重试；首次关联（`ensure_published` 无回执）损坏数据集也返回 503，而不是带原因的 409。准入仍会拒绝，但指南所说“文件确实缺失、摘要不符……时保留对应失败原因”在集群模式不成立。测试替身总是返回 `ok: True`，因此没有覆盖该情形。应区分检查器给出的失败结论（如以 `allow_failure` 读取已封存的 `inspection.json`，或让检查器以 0 退出并返回 `ok: False`）与准入、取消、停机等暂时失败。 | `937b9a76..d9f898b0` |
| R-334 | 次要 | 代码核对 | `local_platform/resource_execution/api.py:50` `trials` 的 `page` 参数；`local_platform/resource_execution/service.py:281` `list` | R-332 的修复（`761c25a7`）只处理了 `/api/resources`。同类的 `/api/resource-execution/trials` 仍只有 `page: int = Query(ge=1)`，`(page - 1) * page_size` 直接绑定到 `LIMIT ? OFFSET ?`。页码使偏移超出 SQLite 整数范围时（如 `page=2**62`），`sqlite3` 抛 `OverflowError`（已用内存库确认），接口返回 500 而不是空页。其他分页已有上限，或按总数提前返回。 | `937b9a76..d9f898b0` |
