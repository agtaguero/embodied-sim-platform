# 数据保留与运行实例

## 2026-11-15 重测准备

用户已明确授权退役过去的全部运行和测试数据。当前实例从空数据库重新开始；
保留 `.local-data/source-replay/` 的官方源、`runtime-home/` 和本机绑定输入，
安装环境、模型和 Python 安装材料继续保留。旧资格必须正式重验后重新授予。

下面的迁移、兼容链接、归档和保留状态是 **2026-11-13 的历史记录**。其旧运行
负载、数据库和恢复账本在本次退役后不再可读；历史报告仅剩元数据，不代表
当前验收通过。新的逐文件清理清单位于
`.local-data/maintenance/structure-refactor-20261115/`，结果见
[本轮结构与重测记录](../records/2026-11/structure-refactor-20261115.md)。

## 2026-11-13 历史迁移记录

## 固定入口

| 位置 | 职责 |
|---|---|
| `.local-data/platform/` | 当前实例的 SQLite 数据库、设置、模型登记、运行记录与实例数据集 |
| `.local-data/source-replay/<source-id>/` | 共享官方源及必要的完整原包 |
| `.models/`、`.runtimes/` | 已安装模型、环境、源码和资产，不能按缓存删除 |
| `.local-data/validation/` 等验证目录 | 当前验收依赖、历史证据与待确认材料 |
| `.local-data/retired-worktree-assets/` | 退役工作区的唯一内容、历史资料与恢复映射 |
| `.local-data/maintenance/` | 迁移、诊断和清理账本，不再作为新常驻实例的数据根 |
| `.cache/` | 可重新下载或生成的材料；Python 安装包按用户偏好保留 |

`create_app()` 默认使用 `.local-data/platform/`，显式参数与 `SIM_PLATFORM_DATA`
仍优先。这里的默认值变化不会自动迁移其他机器的旧库；已有旧实例需要显式指定
原数据根，或按下述离线流程迁移。根 `.local-data/` 中此前的默认实例数据库仍
保留，不与当前实例合库，也不根据目录存在自动切换实例。

本机用户服务为 `sim-platform-g1-server.service`，持久定义保存在
`/home/byd/.config/systemd/user/sim-platform-g1-server.service`，显式指定新数据根。
保留原运行环境和重启策略，没有新增开机自启动；新服务日志位于
`.local-data/logs/control/platform.log`，旧日志原样保留。

## 迁移与历史读取

实际旧位置为 `.local-data/maintenance/native-modules-20261108/robodojo-live`。
它现在是指向 `.local-data/platform/` 的相对目录链接。数据库中的旧绝对路径、
模型绑定、冻结计划及历史报告保持原字节；兼容链接仍是这些读取操作的依赖，
不能随维护目录清理删除。清理工具不得跟随链接进入活动平台目录。

迁移工具为 `scripts/dev/relocate_platform_data.py`，默认仅生成计划；要求先停服
并独立检查宿主进程引用。它检查实例所有权锁、SQLite 完整性、全树文件摘要及
目标不存在，使用同文件系统不覆盖重命名，保留 inode 和历史链接。存在未合并
SQLite WAL 时拒绝迁移；须先备份数据库/WAL，离线 checkpoint 并核对逻辑记录。

资源文件存储的 `resources/.blobs-resource-storage/owner.json` 包含数据库绝对
位置。工具仅在原 blob 目录与数据库 inode、字节摘要匹配时显式更新该定位信息，
保存原标记；不会放宽资源所有权检查，不更改模型或验收身份。

```bash
# 停服、确认无宿主引用，并指定尚未存在的目标后使用；不要重复应用已完成计划。
.venv/bin/python -B -m scripts.dev.relocate_platform_data \
  --source <旧实例绝对路径> --target <新实例绝对路径> --plan /tmp/instance-plan.json
.venv/bin/python -B -m scripts.dev.relocate_platform_data \
  --plan /tmp/instance-plan.json --apply --expect-plan-sha256 <核对的SHA256> \
  --journal /tmp/instance-migration-journal
```

恢复时先停服和保存最新数据，按账本确认当前目标与兼容链接，恢复所有权标记的
旧数据库位置，再移除这一个兼容链接并将实体目录移回原位置，配套恢复服务配置。
不能用旧数据库备份覆盖迁移后新增的业务记录。Git 检查点不能恢复被忽略的数据。

## 保留状态清单

`scripts/dev/audit_data_retention.py` 只读统计每个批次的文件、链接、分配空间和
引用依据。检查当前生成门禁、当前实例数据库／设置、历史验收报告；门禁中带
摘要的直接报告另外核对 SHA。清单不会修改历史报告，也不自动发出删除授权。
本机当前索引为 `.local-data/retention-index.json`，指向已核验的压缩清单及其
原始／压缩摘要；更新清单后需重新核对并更新索引，不能把旧快照当作实时状态。

| 状态 | 保留原因 |
|---|---|
| `protected_current_reference` | 当前门禁、业务数据库或设置引用；保护整批资料及其依赖 |
| `retained_historical_evidence` | 历史验收报告仍引用；不代表当前资格，也不因日期较早而删除 |
| `retained_archive_unique_or_recovery` | 退役归档含唯一内容或恢复映射；并非完整可执行环境或独立备份 |
| `retained_pending_dependency_review` | 尚无可识别引用，唯一性与后续用途未确认；继续保留 |

```bash
.venv/bin/python -B -m scripts.dev.audit_data_retention \
  --project "$PWD" --platform "$PWD/.local-data/platform" \
  --output /tmp/data-retention-catalog.json
```

这是一份有时间边界的保守清单。没有扫描到引用不代表没有依赖；清单也不替代
完整任务验收或逐文件删除计划。只有另行核对有效证据、完整保留副本和运行引用
后，才能按仓库清理工具执行删除。唯一官方源与必要复现输入必须保留；历史派生
Arrow 缓存是否保留，由当前依赖和明确退役决定，不能把“字节唯一”等同于“源数据”。

本轮逐文件迁移、保留清单和模型下载核验材料位于
`.local-data/maintenance/platform-data-retention-20261113/`；最终专项记录见
[平台数据迁移与保留状态验证](../validation/validation-platform-data-retention-20261113.json)。

## 待确认目录复核（2026-11-13）

此前的 56 个待确认目录已逐项复核：15 个保留精简历史元数据、5 个保留恢复账本、
15 个保留复现输入、18 个保留历史验证资料、2 个明确仅剩元数据，另 1 个属于其他
在途任务。完整判定、引用和清理数量见[复核记录](../validation/validation-pending-retention-review-20261113.json)。
这表示保留必要性已确定，不表示历史验收重新通过，也不表示所有旧数据集完整。

复核扩大到工程 Markdown、QA 文件、另一工作区源码、保留资料、16 个业务数据库及
符号链接，并为 8,596 个文件读取完整 SHA。唯一性计数限于这 56 个目录；未证明
可以替代的原始资料继续保留，不宣称在整个磁盘上只有一份。

已按清单删除 421 个与最终保留文件字节一致的数组副本和 641 个可重建 JIT/字节码
缓存，回收分配文件空间 6,224,338,944 字节（约 5.80 GiB，不含账本开销）。
另有 271 个完全相同的数组仍被独立审计按路径引用，因此原位保留。所有最终数据集、
字节不同的 worker 数组、Python 安装材料、报告和当前实例不变。

两批旧 runtime-layout 验证已明确停止、不再续跑；本轮没有修改其报告或准入状态。
被清理的中间路径不再完整可读，精确恢复映射和完整摘要位于
`.local-data/maintenance/pending-retention-review-20261113/reviewed-prune-plan.json`。
需要历史中间路径时，从清单指定的保留文件复制回该路径后核验摘要；不要重新下载
或重新生成来冒充原始字节。JIT/pyc 由保留的源码和环境重建。

`.local-data/retention-index.json` 现在同时指向引用清单和逐目录人工复核结果。
重新运行只读引用生成器时，应合并 `unit-decisions.json` 中的判定及后续变化，不能
因没有直接引用就把已确认的恢复、复现资料重新判为无主目录或自动删除。
本轮新增审计目录单独作为恢复账本保留，因此总清单为 264 个目录。

每轮清理收尾列出 `.cache/`、`.local-data/`、`.runtimes/` 的主要结构、占用及合理性，
默认不展开 `.models/`。本轮快照与剩余结构问题见[清理后目录结构](../records/2026-11/storage-layout-20261113.md)。

## 旧测试退役与冻结数组共享（2026-11-13 后续决定）

用户随后明确：不再保留无功能依赖的旧测试负载，平台之后重新测试；不能仅因
历史审计按路径引用，就留下重复数组。此决定取代上一轮对 271 个数组的保留例外，
不改变官方原始源、当前实例、有效准入依赖、其他在途任务及 Python 安装材料的保护。

- 已停止的 runtime-layout v3/v4 及其他无现行依赖的旧批次退役负载，保留小型报告、
  原始摘要、失败信息和逐文件清单。16 份旧审计的 271 个引用已登记为 `retired_payload`；
  报告原字节不回写，明确仅供历史摘要查询，不能完整读回或冒充新验收。
- 退役 native-synthesis 中的 Arrow 是旧派生加载缓存，而非官方唯一原始源。这次按
  已确认无现行功能依赖退役，并非声称它们与其他文件逐字节相同。原始源入口保留。
- 仍需读取的冻结 NPZ，经完整 SHA、权限、宿主无写入引用核验后，重复路径共享一个
  inode。普通文件路径和原有报告摘要继续有效；不使用会被严格数据集读取拒绝的软链接。
  一份存储的任一硬链接被原地写入会影响其他路径，因此仅适用于已结束且不再修改的
  验证材料。重新生成时创建新批次，不能原地覆盖冻结数组。
- 生成、worker 和 publication 的运行期隔离保持原规则。维护工具
  `scripts/dev/share_frozen_arrays.py` 只接受明确的 `.local-data/validation/*.npz`
  清单，默认预览；完整预检后才逐项替换，记录日志并重新读回保留文件。
  不适用于当前平台目录、环境包、模型或运行中的任务。
- 旧环境安装备份已无解释器、包路径或现行配置引用时，清理安装内容，保留版本与
  重建记录。它们是失效安装，不是应长期保留的 wheel/包下载材料。

本轮清单、引用修订、共享映射及权限恢复记录位于
`.local-data/maintenance/local-data-retirement-20261113/`。最新
`.local-data/retention-index.json` 指向本轮目录状态和审计引用修订；旧索引、报告及
前轮恢复映射仍是历史快照。**前轮指定的保留文件若本轮也已明确退役，旧复制恢复方法
随之失效**；Git 标签不能恢复这些负载，重测必须产生新的数据和验收证据。

保留目录中原已缺失部分数组的数据集，仍标为不完整；共享存储不补造丢失数据，
也不让历史目录自动获得有效验收资格。具体数量、验证与限制见
[本轮专项记录](../validation/validation-local-data-retirement-20261113.json)。
