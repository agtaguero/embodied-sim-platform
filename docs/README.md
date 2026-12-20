# 文档入口

[工程状态](status.md)记录当前验收边界，[后续工作](design/roadmap.md)只保留未完成事项。
功能是否可执行以当前代码、配置和实际准入检查为准；历史通过记录不授予新身份资格。

## 使用与开发

| 主题 | 文档 |
| --- | --- |
| 开发约定 | [Git 工作流](version-control.md)、[工程目录与清理](project-layout.md)、[本地开发](guides/local-development.md)、[代码审计问题](design/code-review-findings.md) |
| 安装与资源 | [新克隆安装](../scripts/setup/README.md)、[运行环境](guides/runtime-layout.md)、[执行容量](guides/local-execution-capacity.md)、[Kubernetes 执行](guides/kubernetes-execution.md)、[部署差距](design/scheduling-deployment-audit.md) |
| 资产与任务 | [资源管理](guides/resources.md) |
| 模型与评测 | [模型评测](guides/model-evaluation.md)、[已确认默认协议](benchmarks/default-evaluation-protocols.md)、[原生策略 I/O](guides/generic-policy-io.md)、[结果对比](guides/protocol-result-comparison.md) |
| 基准差异 | [目录](benchmarks/benchmarks.md)、[LIBERO](benchmarks/libero.md)、[RoboTwin](benchmarks/robotwin.md)、[RoboCasa](benchmarks/robocasa.md)、[ManiSkill](benchmarks/maniskill.md)、[SimplerEnv](benchmarks/simpler.md)、[RoboDojo](benchmarks/robodojo.md) |
| 数据 | [合成](guides/data-generation.md)、[合成验收](guides/native-synthesis-validation.md)、[Provider 接入](guides/generation-providers.md)、[数据资产](guides/data-assets.md)、[LeRobot 导出](lerobot-export.md)、[示范采集](guides/data-capture.md) |
| 机器读取的历史证据 | [保留范围与用途](validation/README.md) |

## 工作站交付

[本机单卡工作站交付](design/local-workstation-k3s.md#从当前状态到完整交付)覆盖 22 个在用自研角色，从独立构建到切流、恢复和逐项退役。[实施计划](design/roadmap.md#单机部署实施计划)集中列出未完成项。原双卡站点的[节点、存储与镜像职责](design/scheduling-deployment-audit.md#单机最终部署方案)和历史记录单独查阅。

[第二轮上线验收](validation/workstation-launch-20261127.md)按固定候选区分已通过、待验证、阻塞和本版禁用；
[首轮记录](validation/workstation-launch-20261126.md)保留原部署和历史回执。

## 维护约定

- 同一主题维护一份现行说明；实现变化时直接更新，不在文末不断追加日期、进度和旧结论。
- 未完成事项集中到后续工作，已完成事项从待办删除。不要把方案、接口接入和正式验收混为一谈。
- 已被替代的说明、一次性修复报告和无引用截图直接删除；需要追溯时使用 Git。
- `docs/validation/` 仅保留配置、程序或回归测试依赖的证据，以及尚需交接的精简结果。
  原生大文件、日志、截图和临时备份放实例数据目录，验证完成且无依赖后清理。
- 新验收 JSON 使用 `validation-<主题>-YYYYMMDD.json`，日期有效且不超过 200 KiB；
  不为普通修改创建重复报告。机器依赖的历史文件保持原字节，删除前核对引用。
- 文档优先链接配置和实现，避免抄录易变的哈希、机器路径、测试总数与安装状态。
