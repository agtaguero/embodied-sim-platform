# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: c10b90b640c529c9202d8f41b70ac8fb83b3a037

专项复核已处理 R-306 至 R-325。修复和本机验证见[联合评审验收](../validation/platform-review-fixes-20261210.md)。

## 数据集清单读取

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-326 | 次要 | 代码核对 | `local_platform/data_assets/dataset.py:231` `read_manifest`；`local_platform/generation/native_validation.py:145` `inspect_evidence`；`local_platform/data_assets/browse.py:66` 未绑定数据集列表 | 本范围把“清单被改成 JSON 数组会中断整个目录”修在调用处：`inspect_evidence` 单独捕获 `AttributeError`。根因在 `read_manifest` 直接对 `read_json` 的结果调用 `.get`，清单为数组、标量或 `null` 时抛 `AttributeError` 而不是 `ValueError`（临时目录写入 `[]` 已复现）。数据浏览的未绑定数据集列表只捕获 `(OSError, ValueError)`，同样的清单损坏会让整个数据集列表返回 500，而其他类型的清单损坏只跳过该数据集。`read_manifest` 共有 57 处调用。应在 `read_manifest` 中对非对象清单抛 `ValueError`，再去掉调用处的 `AttributeError` 捕获。 | `fd1f9b8f..c10b90b6` |
