# 数据保留与运行实例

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
后，才能按仓库清理工具执行删除。未证明可重建的唯一 Arrow 历史内容继续保留。

本轮逐文件迁移、保留清单和模型下载核验材料位于
`.local-data/maintenance/platform-data-retention-20261113/`；最终专项记录见
[平台数据迁移与保留状态验证](validation/validation-platform-data-retention-20261113.json)。
