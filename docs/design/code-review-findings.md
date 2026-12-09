# 代码审计问题

本页记录定时和专项 code review 中尚未修复、仍需处理或核实的问题。
条目修复或确认不成立后直接删除，历史由 Git 追溯；修复排期仍登记在[后续工作](roadmap.md)。

- 审计任务每 5 小时检查 `origin/main` 的新提交，只读评审新增范围，再把发现更新到本页并合入 `main`。
- 核实：复现＝临时测试复现；代码核对＝逐行对照源码确认逻辑成立；推断＝仅读代码。
  使用真实 PostgreSQL、Kubernetes 或 benchmark 资产的验证会注明环境。
- 位置的行号以“来源”列审计范围的末端提交为准，后续提交可能使行号漂移，请按文件与符号定位。
- 级别：重要＝会造成错误结果、数据或可用性问题；次要＝性能、可维护性或边缘情况。

审计基点（下一轮从这个提交之后开始；只修改本页的提交不计为新提交）：

reviewed-through: ece97af1f5002066590f46266450272e5be65aac

2026-11-28 联合评审已关闭远端台账全部 27 项，并修复本地复现的 SQLite 嵌套事务问题。本轮与上一轮七项修复的证据见[平台代码评审与修复验收](../validation/platform-review-fixes-20261128.md)。

2026-12-06 联合评审已关闭本页全部 86 项。本地复查、回归结果和上线前的迁移步骤见[本轮验收记录](../validation/platform-review-fixes-20261206.md)。

同日追加评审关闭 R-300 至 R-305。远端基点复现、本机回归和五个原生预检的结果见[追加评审验收记录](../validation/platform-review-fixes-20261206.md#追加评审-r-300-至-r-305)。

## 资源检查、场景编辑与 Benchmark 目录

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-306 | 次要 | 复现 | `scripts/setup/benchmark_preview_mesh.py:57` `_localize_collada_images` | R-305 修复后，缺失的同级或 `../textures` 贴图只丢弃对应贴图；但绝对路径（`/abs/a.png`、Windows 导出器常写的 `file:///C:/...`）和越出资产根的引用（`../materials/a.png`、`../../shared/a.png`）在检查文件是否存在之前就抛 ValueError，即使文件不存在也让整次烘焙中止。`a93a9d7d` 之前这类引用会被跳过，网格照常转换。越界或绝对引用应按缺失贴图处理：不读取该文件，只移除对应贴图并保留网格。 | `b954c110..94e65090` |

## 运行时设置与本机安装

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-307 | 重要 | 复现 | `local_platform/app/api.py:85` `update_settings`；`local_platform/runtimes.py:32` `_paths` | 新设置页只提交改过的字段（PATCH），Python 输入框不再预填检测值，占位提示写着“留空使用默认解释器”。但 `_paths` 只要发现运行时条目存在，就用条目里的 `python`（缺省为空字符串）替换默认解释器。首次只填 RoboCasa 源码目录并保存后，`settings.json` 存成 `{"robocasa": {"source_path": ...}}`，RoboCasa 运行时随即显示“Python 环境尚未安装”，该基准不可用，只能再手动填写解释器路径。用桩 Manager 调用 PATCH 已复现。 | `94e65090..ece97af1` |
| R-308 | 次要 | 复现 | `local_platform/installation_paths.py:16` `installation_path`；`local_platform/runs/manager.py:83` `config` | `Manager.config()` 现在对每个运行时和 RoboTwin/RoboCasa 设置路径调用 `installation_path`，路径含 `..` 就抛 ValueError。旧版 PUT 保存的是 `Path.absolute()` 的结果，不会消去 `..`，例如 `/opt/envs/../libero/bin/python`。升级后这类设置让 `GET /api/settings` 和 PUT/PATCH（先读旧配置）返回 500，运行环境检查和创建运行也随之失败，且无法在页面上改正，只能手动编辑 `settings.json`。读取已保存的设置时应先规范化或给出可修复的错误，不应让整份配置不可读。 | `94e65090..ece97af1` |

## 模型登记与资格

| ID | 级别 | 核实 | 位置 | 问题与失败场景 | 来源 |
| --- | --- | --- | --- | --- | --- |
| R-309 | 次要 | 代码核对 | `local_platform/models/control.py:93` `list`、`:117` `current_checkpoint_view` | 本机模式下 `ModelControl.list()` 对每个 READY 的 VLA 模型调用 `_checkpoint_binding`，按算法各启动一次 `runtime_identity` 子进程（`python -I` 遍历全部已安装发行版，超时 20 秒），并重新计算实现源码摘要；缓存只在单次调用内有效。模型中心每 2.5 秒同时请求 `/api/models` 和 `/api/models/pretrained`，两者都经过 `list()`，页面打开期间持续启动解释器探测。RoboTwin/RoboCasa 本机提交资格和 `PretrainedControl.close()` 也会在持锁时调用 `list()`，探测变慢会直接拖长持锁时间。`installation_catalog` 原注释说明这里不探测运行时，本轮删除了该约束。 | `94e65090..ece97af1` |
