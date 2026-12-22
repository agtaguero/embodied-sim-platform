# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: b82e8cc0c9305f4d9c373ca2848642a672b270aa

专项复核已处理 R-306 至 R-334。修复和本机验证见[联合评审验收](../validation/platform-review-fixes-20261210.md)。

## 集群执行输入写入

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-335 | 次要 | 代码核对 | `local_platform/cluster_execution/store.py:180` `begin_input_write`、`:596` `mark_objects_cleaned`；`local_platform/cluster_execution/executor.py:886` `_cleanup_inputs`；`local_platform/persistence/freeze.py:145` `unclosed_work`；`local_platform/migration/reverse.py:59` `freeze_target` | Secret 或 ConfigMap 的 POST 回复丢失（非建连类传输错误、408 或 5xx），而对象始终未出现时，`pending_input` 按设计不能凭 404 清除（`test_input_outcome_unknown_at_restart_keeps_gc_pending_after_404` 覆盖），但项目没有审计确认后解除该标记的入口，[指南](../guides/kubernetes-execution.md)也只写“用站点 API 审计核对该写入”。该 attempt 的 `objects_cleaned` 因此永远为 0，`unclosed_work` 与 `freeze_target` 会一直拒绝冻结和反向迁移，只能手工修改账本。 | `f229be49..b82e8cc0` |
