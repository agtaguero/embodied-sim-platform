# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 037d642ec05d4566b4018ea971c8c43364eaf018

本次专项复核已处理 R-306 至 R-318。定时审计继续沿用上方增量基点。修复和本机验证见[联合评审验收](../validation/platform-review-fixes-20261210.md)。

## 原生评测实时进度与运行历史

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-319 | 次要 | 复现 | `local_platform/runs/live_episodes.py:77` `_journal`、`:180` 读取 `live-step.json`；`local_platform/runs/native_files.py:35` `_read_record` | R-311 修复后，聚合结果文件在重写时会沿用上次快照，但 LIBERO、Simpler、RoboTwin 的回合日志改走带缓存的 `_read_record`：先 `os.stat` 取戳记，缓存未命中时再打开读取，戳记或长度在读取期间变化就抛 `EvidenceChanged`，回合日志没有上次快照可用。工作进程在两次轮询之间追加一回合、又在本次读取期间再追加一回合时，`live_progress` 返回 `completed_episodes: 0` 和 `progress_error`，详情页出现读错告警、回合列表清空，下一次轮询才恢复。临时目录中先追加第 3 回合、再在本次 `os.stat` 之后追加第 4 回合，返回 0 和“Native evidence changed while being read”，下一次返回 4。LIBERO 每 2 秒原子替换一次的 `live-step.json` 同样只容忍 `FileNotFoundError`，替换与读取交错时也会触发同一告警。只追加的日志应接受增长（按已读字节截到完整行），`live-step.json` 读错时应保留上次值而不报错。 | `831a7da4..037d642e` |

## 评测结果比较

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-320 | 次要 | 代码核对 | `local_platform/evaluation/comparison/native_identity.py:77` `robocasa_asset_proof`；`local_platform/evaluation/comparison/service.py:742` `compare` | 新增的 RoboCasa 资产字节证明对各种证据缺失返回 None，并按单个种子记录“缺少原生资产字节校验证据”；但集群模式下 `files.hydrate` 抛出的 `DomainFileTooLarge`、`ReplicaCacheStateError`（都是 ValueError 子类）以及对象存储传输错误不在其中处理。`compare` 把 ValueError 统一转换为 409“冻结协议比较完整性校验失败”。只要一个种子的保留结果超出读取预算或副本状态异常，整个比较就失败，其他种子的有效证明也不出报告；存储的暂时故障也会显示为完整性失败。补取失败应按该种子缺少证据处理，暂时性存储错误应返回可重试的错误。 | `831a7da4..037d642e` |
