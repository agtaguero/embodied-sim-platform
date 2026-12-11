# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 937b9a76a26bab4f9b7b2fbc82dad82bc28c8e17

专项复核已处理 R-306 至 R-329。修复和本机验证见[联合评审验收](../validation/platform-review-fixes-20261210.md)。

## 托管数据核验与列表分页

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-330 | 次要 | 复现 | `local_platform/data_assets/published.py:274` `require_available`、`:281` `refresh`；`local_platform/data_assets/repository.py:118` `transaction` | R-329 的修复让检查器、镜像或执行配置过期的回执在准入时变为 `UNKNOWN`“待核验”，指南也写“准入核对发现身份已变化时显示待核验并返回 HTTP 409”。但 `require_available` 在调用方事务内写入刷新后的状态，随即抛 409，事务整体回滚，待核验状态不落库。临时测试中把检查器代码身份改掉后，派生或固定请求返回“……托管检查器或执行配置已变化，请重新核验托管文件”，`assets.version()` 仍为 `AVAILABLE`，工作台继续显示“文件可用 / 已通过”。现有测试先在不抛错的事务里手动 `refresh` 才看到 `UNKNOWN`。应在抛错前单独提交刷新结果，或在读取时比较回执与当前检查身份。 | `1124dfea..937b9a76` |
| R-331 | 次要 | 代码核对 | `local_platform/data_assets/published.py:251` `_state`、`:415` `check` | 指南现在要求升级后对全部托管版本执行“重新核验托管文件”。`_remote_inspect` 遇到集群队列满或暂停准入时抛 `QueueFull`、`AdmissionPaused`（均为 `RuntimeError` 子类），资源池停止时也抛 `RuntimeError`。`_state` 把这些都归为 `CORRUPT`、`integrity: FAILED`，文案是“托管文件、摘要、格式、检查身份或来源家族不一致”；`check` 再把该状态写入绑定并追加到不可变的检查历史，原检查回执随之丢失。批量重检时一旦排队已满，完好的版本就会留下“文件损坏”记录，直到再次重检成功。本范围只对 `VersionReadUnavailable` 保留上次结果，集群准入和取消类错误也应按暂时失败处理。 | `1124dfea..937b9a76` |
| R-332 | 次要 | 代码核对 | `local_platform/resources/api.py:17` `page` 参数；`local_platform/resources/repository.py:101` 列表查询 | 本范围（`4c2dabb7`）只修了两处数据资产分页在页码越界时的 SQLite 溢出。`/api/resources` 的 `page` 仍只有 `ge=1`，`(page - 1) * page_size` 直接绑定到 `LIMIT ? OFFSET ?`；偏移超过 SQLite 整数范围时 `sqlite3` 抛 `OverflowError`（已用内存库确认），接口返回 500 而不是空页。抽查的组合评测、模型登记等分页已有上限。 | `1124dfea..937b9a76` |
