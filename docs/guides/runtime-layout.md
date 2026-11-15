# 运行环境分层与独立性

2026-11-07 开始本轮整理，代码基点为 `237c458`。该基点原样保存用户已验证的
RoboCasa 依赖和迁移说明；检查点为 `checkpoint/2026-11-07-before-runtime-layout`。
Git 检查点不包含实际环境、权重、数据或缓存。

## 目录职责

```text
.venv/                         控制面环境，保留原启动入口
.runtimes/
  envs/<原环境名>/              独立虚拟环境
  sources/<原源码目录名>/       固定第三方源码，保留原名及 -source 后缀
  overlays/<名称>/             benchmark-rpc、oft-converter-extra 补充包
  python/                      固定 Python 基础解释器和标准库
  assets/                      独立运行资产
  tools/                       uv、Node/npm、Omniverse Hub
.models/                       官方权重、tokenizer 和安装说明
.cache/                        可重建缓存；Python 安装材料默认保留
.local-data/                   平台持久数据与运行证据
```

当前服务实例位于 `.local-data/platform/`，共享来源为 `.local-data/source-replay/`。
2026-11-13 已把此前 `maintenance/native-modules-20261108/robodojo-live` 的实体数据
迁入固定入口，旧路径保留兼容链接。下文先前阶段记录中的活动路径表示当时状态；
最新保留状态、服务配置和恢复边界见[数据保留与运行实例](data-retention.md)。

Python 路径统一由 `local_platform/runtime_paths.py` 构造；安装 shell 入口使用
`scripts/lib/runtime_paths.sh` 中的目录函数。环境、来源和 provider 的逻辑 ID 不变。
旧平铺路径不作为当前执行的回退入口。历史报告仍保留执行时的路径原文。

第三方源码中的 `.git` 和受版本控制的文件参与版本核对，不按目录名删除其中的
tests/docs。固定官方资产清单的旧路径仅作为来源逻辑名称解析并逐文件核对内容，
不用于翻译旧模型资格、旧执行绑定或恢复旧计划。

## 独立性边界

- 每个虚拟环境使用自己的 `site-packages`。禁止通过 `.pth`、`PYTHONPATH`、
  editable 包或解释器链接借用另一个虚拟环境的安装内容。
- 可以共享明确登记的基础 Python、固定第三方源码与只读资产；它们不属于另一个
  虚拟环境。修改这些共享输入仍须重新核对依赖和执行身份。
- 兄弟环境不能靠共享可写文件 inode 实现复用。复制采用独立文件；支持的文件系统
  可以使用写时复制，不能用 hardlink 声称已实现写隔离。
- overlay 既有包版本优先，补齐父环境依赖时按分发包的文件清单处理，不合并同名
  包的两个版本；未知交叉、不可识别文件或残余跨环境路径必须显式拒绝。
- `generation-robocasa` 原先是环境别名，独立化时物化为自己的安装，不能继续把
  指向 `robocasa` 的链接当作独立环境。

OFT 推理保持其原 Torch 版本。受限权重转换使用独立的 `envs/oft-converter`
和 CPU Torch >= 2.6，不借用 IsaacLab 或 LIBERO 环境；IsaacLab 源码和环境继续保留。
安装先用 `uv --offline` 及本地 wheel/cache，只有明确缺包时才访问官方源。
实际补充下载须记录来源、固定版本和内容摘要，下载完成的有效安装包继续保留。

## 迁移与恢复

维护窗口前确认所有评测、生成、安装与下载任务退出；普通进程扫描必须能看见宿主
进程，沙箱内仅看到本次命令不能证明宿主空闲。保存当前设置、解释器/包清单、
路径映射、环境共享 inode、测试基点和逐文件操作账本。

1. `scripts/dev/isolate_runtime_environments.py` 默认预检，处理既有 overlay 借包和
   环境别名；显式执行要求核对计划摘要，保留原环境用于恢复。
2. `scripts/dev/organize_runtime_layout.py --root <工程根> --plan <新计划文件>` 生成
   分层迁移计划，不改变运行环境。处理范围为环境/源码目录移动、安装入口、editable
   引用、环境符号链接和当前 `settings.json`，不修改模型记录或冻结计划。
3. 审核计划后以 `--apply --plan <计划> --expect-plan-sha256 <摘要> --journal <新目录>`
   执行。账本保存写前意图、目录 inode 和修改文件原字节；中断先检查账本，不重复
   对原计划盲目执行。需要恢复时使用 `--rollback <账本目录>`；恢复拒绝覆盖迁移后的
   新修改。
4. 对新布局运行解释器与导入来源检查、隔离检查、平台完整回归和适用原生验证，
   再创建新的模型及任务验证记录。验证失败时修复或按账本恢复，不降低准入标准。

本轮用户明确接受：历史记录保留只读，后续使用新目录、新资格和新计划。
已保存的旧 manifest、原生结果、评测分母及报告保持原字节，不能修改摘要让旧资格
继续通过。原生功能的验证范围与完整长测成绩分别记录；既有 RoboDojo 暂缓决定不变。

当前生成准入索引为 `config/generation/capability-gate.json`。它先复制迁移前索引，
仅在本轮新执行身份完成实际生成与适用审计后更新对应条目。
`docs/validation/validation-generation-capabilities.json` 保留迁移前原字节，作为历史
记录；新报告、计划和数据单独保存，不回写历史条目。43 项既有 MimicGen 待重验
状态在新旧索引中都继续保留。

`scripts/validation/audit_runtime_layout_generation.py` 对新计划、候选账本、原始输出、
发布副本、正式数据和来源逐一读回核对，再执行适用的专项审计。调用时必须提供
冻结计划及 catalog 的路径与 SHA256，输出另存新文件；工具不启动仿真或修改准入
索引。部分成功保留原目标、实际数量和停止原因；尚不支持部分结果的专项审计明确
拒绝放行。数组和终态检查的范围不等同于重新执行完整物理轨迹。

本轮原生重验发现 RoboTwin 官方 `UnStableError`（初始化场景不稳定）曾被平台归入
运行异常，导致已有成功轨迹的批次仍无法准入。现在只在 `setup_demo` 阶段识别官方
精确异常类型并记录为拒绝候选；构造、执行、关闭及其他异常继续按原规则处理。
成功判据不变，拒绝候选不产生训练轨迹。此前 v3 批次保留原结果；修正改变执行身份，
后续必须使用新冻结计划重新执行，不能将 v3 结果改写为新代码的通过证据。

## 缓存和数据精简

复制迁移可能把 uv 的目录链接解引用为重复实体树。`scripts/dev/compact_uv_cache.py`
仅在元数据关联、完整目录结构、文件字节与链接逐项相同的情况下恢复相对链接；
保留唯一安装材料，差异目录跳过。环境包的独立性与安装缓存内部去重分别检查。

生成 `outputs` 不能仅因作业进入终态就删除：partial 作业重试仍可能读取旧输出。
只有核对发布副本摘要一致、状态不再允许此类恢复、无后续引用且无活动进程占用的
中间副本才可列入逐文件清理计划。保留 JSON 记录、来源、正式数据及有效资格证据。
测试源码和有行为价值的用例保留；可再生的字节码与本轮无用测试产物按清单清理。

本轮实际迁移、验证、回收量与未覆盖项以最终专项验收记录为准；本说明不把方案
或文件存在当作运行验收。

### 已核验存储去重（2026-11-13）

本轮仅处理已确认的重复安装材料、Python 基底别名副本、完成下载的残片，以及
退役工作区中与主目录字节一致的源数据／模型副本，约释放 32 GiB；精确计量、
逐文件账本位置与验证范围见[存储清理记录](../validation/validation-storage-dedup-20261113.json)。
19 个 wheel 和四个 Python 版本别名恢复为相对链接；独立虚拟环境的包未合并。

退役归档中 16,790 个重复载荷改为指向主目录保留副本的相对链接，原读取路径
及内容摘要保留，报告和 manifest 原字节不改。该归档现在依赖保留副本，不能视为
可独立搬走的完整备份；迁出前须按账本物化链接或连同目标保存。后续清理不得
删除这些链接的保留目标，除非先物化归档或确认其依赖已退役。

主目录没有副本的官方源数据、发布数据集和旧环境继续保留；134 个无法证明有
可靠副本的 uv 暂存文件（约 0.67 GiB）也保留。当前服务数据仍位于
`.local-data/maintenance/native-modules-20261108/robodojo-live`，本轮没有迁移或清理
该活动目录。21 个解释器探测前后一致，六个受别名影响的环境通过原生库冒烟，
全量回归 8,055 通过、53 跳过；本次不重新声明模型前向或完整 GPU 闭环验收。

## 缓存与正式源数据边界（2026-11-13）

本节替代历史阶段“全部有效缓存永久保留”的约定。`.cache` 删除后只能产生
重新下载或生成的成本，正式源数据、模型输入、已安装环境不得依赖其中的唯一
内容。清理仍须在目标范围无运行引用时进行；Python wheel、包下载和安装材料
按用户偏好保留，不随一般缓存清理删除。

- Octo 的私有 Hugging Face 格式 tokenizer 入口位于
  `.models/octo/tokenizer-runtime/`，固定上游 `t5-base` 名称、revision 和文件摘要
  不变；`scripts/setup/setup_octo_models.py t5-base` 可从本地正式组件重新构造它。
- RoboDojo 的 tokenizer 位于 `.models/robodojo-pi05-tokenizer/openpi/`。
  安装命令可复用已核验模型文件或旧缓存；运行和 preflight 只读取正式模型目录。
- 官方示范统一从 `.local-data/source-replay/<source-id>/` 定位，保留原
  `manifest.json` 与轨迹文件。完整 HDF5 本身就是原始官方对象；ZIP/TAR 中可能
  有选定回放成员之外的内容，完整原包保存为同目录的 `source.zip` 或 `source.tar`。
  多个登记任务共用同一发布包时，获取服务按完整大小/SHA 搜索复用已保留原包。
- 平台数据版本在 `official-acquisitions` 中的独立绑定属于当前业务数据，继续
  由原生命周期接口管理。统一共享源入口不合并这些独立版本或重写数据库路径。

迁移工具 `scripts/dev/consolidate_official_sources.py` 默认只生成计划。归档 LIBERO
来源须与固定注册表一致，读取所有字节并检查轨迹结构，再记录源文件和 manifest
的身份。应用前核对宿主进程、计划摘要及全量文件身份，以不覆盖目标的方式发布，
目的文件再次完整计算 SHA；逐项意图和完成状态写入新日志。

```bash
.venv/bin/python -B scripts/dev/consolidate_official_sources.py \
  --project "$PWD" \
  --archive "$PWD/.local-data/retired-worktree-assets/20261113/native-synthesis" \
  --plan /tmp/reviewed-source-migration.json
# 核对目标范围无运行引用、计划内容与预检输出的 SHA 后：
.venv/bin/python -B scripts/dev/consolidate_official_sources.py \
  --plan /tmp/reviewed-source-migration.json --apply \
  --expect-plan-sha256 <预检SHA> --journal /tmp/source-migration-journal.jsonl
```

旧归档的 manifest 原字节保留，迁出的轨迹留有相对文件链接，历史文件仍可读回。
归档不是独立可执行环境，也不能把原冻结计划当成新目录的验收。迁移中断先核对
写前日志和现状；不得覆盖目标或重复盲跑旧计划。恢复原独立位置时从正式保留文件
物化副本并按日志 SHA 校验，正式文件继续保留；Git 检查点不能恢复忽略数据。

本次 tokenizer 变更的实际模型前向与配对传输证据见
[独立验证记录](../validation/validation-cache-independent-tokenizers-20261113.json)。
历史任务成绩、原始报告和当前运行数据保留；新执行身份需要新的冻结计划与相应
任务验收，模型前向/传输检查不等于重跑完整基准成绩。

### 本次迁移与清理结果

本次已将 100 份归档中的唯一 LIBERO 官方源和 61 份完整原始 ZIP/TAR 归入
`.local-data/source-replay/<source-id>/`，共迁移约 74.41 GiB 的逻辑数据；迁移本身
不计作释放空间。保留原 manifest 字节，旧归档轨迹入口通过相对链接仍可读回。
获取服务优先核对并复用这里的完整原件，解包只选取部分成员时也保留完整原包。

核验后删除 130 个 HDF5 下载副本及 139,944 个退役环境重复文件，并对 384 个
历史 Arrow 文件按完整字节去重。扣除新增 tokenizer、manifest 和链接占用后，
本轮净释放文件分配空间 **49.17 GiB**；不重复计算上一轮 32.04 GiB，不把源数据
迁移、测试临时文件或目录块计入此数字。精确计量及逐文件账本索引见
[最终验证与清理记录](../validation/validation-cache-data-boundaries-20261113.json)。

退役环境仅保留包元数据、入口和未匹配的唯一文件，已经不是完整可执行安装；
当前 `.runtimes/envs/` 内的独立环境及 Python 安装包均未删除。恢复归档环境时，
先解压账本读取逐文件来源，核对当前保留目标 SHA，再物化文件或按锁定安装材料
重建；保留目标将来若升级或删除，须先处理这些恢复依赖。恢复后需要重新验收。

无法确认原始 Parquet 对应关系的唯一 Arrow 历史数据约 **8.97 GiB**，已从归档
缓存移到 `.local-data/retired-worktree-assets/20261113/native-synthesis/retained-derived-data/huggingface-datasets/`。
它们是保留的历史派生数据，不充当当前正式数据或有效验收证据。原 `.cache`
位置仅留下可删除的目录链接；保留整个新目录可维持内部相对链接。后续只有确认
原始来源和可重建性，或这些历史数据已无保留用途，才继续清理唯一内容。

Octo / RoboDojo 的旧 tokenizer 缓存已清除，主线运行环境通过离线加载和输入
转换复核。完整回归为 **8,080 通过、53 跳过**，前端构建通过；两种 Octo 权重和
三个 RoboDojo seed 完成新模型前向及配对传输检查，输出和最终 RNG 一致。
清理前后 21 个运行探针、10 项受保护文件及保留副本身份均通过复核。
服务在空闲时加载主线代码，健康检查通过，活动数据仍使用
`.local-data/maintenance/native-modules-20261108/robodojo-live`。

大型计划和日志以无损 gzip 保存，压缩后重新读取并校验原 SHA；账本和恢复映射
位于 `.local-data/maintenance/cache-data-boundaries-20261113/evidence-files.json`。
本轮已退出的测试产物另有逐文件清单并已清理。旧基准成绩、当前运行数据、有效
验收依赖和唯一来源保留；本轮检查不代表重新执行全部基准闭环。

## 依赖修复与双卡方案（2026-11-15）

MimicGen 缓存硬链接、固定包兼容范围、RoboDojo Kit 扩展物化及按 GPU UUID
分配的执行租约见[本轮说明](../records/2026-11/runtime-gpu-repair.md)。硬件故障期间的部分通过结果
不能替代原生验收，当前状态及接续步骤以专项记录为准。
