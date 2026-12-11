# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: 1124dfeaf4573de2a25dfb9c7394436db21f461e

专项复核已处理 R-306 至 R-326。修复和本机验证见[联合评审验收](../validation/platform-review-fixes-20261210.md)。

## 数据集清单与托管数据

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-327 | 次要 | 代码核对 | `local_platform/generation/pickcube_publication.py:63` `_checked_promotion`、`:102` `recover_publication`；`local_platform/generation/cluster_capture.py:361` `_publish_verified` | R-326 的修复让控制面改用 `data_assets/manifest.py` 的包装读取，验收记录称清单为数组、标量或 `null` 不再中断启动恢复。但 PickCube 采集的启动恢复仍直接调用 `dataset.read_manifest`，`recover_publication` 只捕获 `(OSError, ValueError, TypeError, KeyError)`。已晋升的 PickCube 数据集清单变成非对象 JSON 时，`AttributeError` 越过该捕获，`CaptureService.start()` 抛出，`domain_runtime` 中止，整个控制面无法启动。集群采集的 `_publish_verified` 同样直接读取。在根因按路线图下移到原生读取器之前，这些控制面调用应改用包装读取，或把该异常纳入隔离。 | `c10b90b6..1124dfea` |
| R-328 | 次要 | 代码核对 | `local_platform/generation_control/service.py:1353` `list_datasets`、`:1364` `list_dataset_views`；`local_platform/data_assets/browse.py:66` | 损坏清单现在在数据集列表、数据浏览和生成来源中被静默跳过，不报告跳过数量或数据集 ID；删除和保留策略预览则统一返回 409“存在无效数据集清单，无法核对全部引用”，同样不指明是哪一个。指南要求从可信备份恢复“原清单”，但界面和接口都无法告诉用户是哪份清单，只能登录服务器逐个检查数据根。409 详情和列表结果应给出损坏条目的 ID 或目录名。 | `c10b90b6..1124dfea` |
| R-329 | 次要 | 代码核对 | `local_platform/data_assets/published.py:182` `_sealed_inspection`、`:216` `_state`、`:260` `require_available`；`docs/guides/data-assets.md:24` | 本范围修改了 `dataset_inspection.py` 的导入闭包，检查器 `code_identity()` 随之改变。集群模式下，旧托管检查回执在 `_sealed_inspection` 抛“code changed; run a new check”，`_state` 把它归为 `CORRUPT`、`integrity: FAILED`，错误文案是“托管文件、摘要、格式、检查身份或来源家族不一致”；`refresh` 把该状态写回绑定，`require_available` 随即以 409 拒绝新增消费者和派生版本，文件实际完好。指南只说登记验收时会重新检查，未要求升级后对全部托管数据执行 `check-managed`；验收记录中的“重新核验旧托管检查回执”也未进入路线图。检查身份变化应显示为待检查（如 `UNKNOWN`/`NOT_CHECKED`），并把升级后的重检写入指南或路线图。 | `c10b90b6..1124dfea` |
