# LIBERO 全任务固定来源与分阶段验收

`config/generation/libero-official-registry.json` 将当前原生 BDDL 的 130 个任务逐一绑定到
官方 `yifengzhu-hf/LIBERO-datasets` 的固定 revision
`f13aa24a3da8c43c7225569f28c562979fa0e35a`。其中 6 个历史验收来源保留原 provider 和配方；
其余 124 个使用独立的 `libero_registry_source_replay`。2026-10-25 已确认共有的步后状态缓存
缺陷并撤销历史 6 项准入。共有修复已按新身份完成这 6 项的 2→20 重验及初末态审计；
其余 124 项仅登记，包含已安装的首阶段 12 项，仍无当前身份准入证据。
登记、下载成功和原生轨迹验收是三个不同状态；缺源、资产异常或缺少当前身份验收证据的配方保持不可用。

124 个新文件合计 **96,997,707,358 字节**。清单冻结官方 URL、完整文件 SHA-256、长度、
原生任务 BDDL 摘要和实际 HDF5 metadata。元数据研究只读取少量头部属性，不代表文件完整性
或原生成功。安装时必须核验全文件 SHA、HDF5 安全结构和实际 episode 索引；运行时再次核验。
来源数据不能指定任意下载 URL、Python 代码、模型或环境构造参数。

## 有界下载与保留

在项目根目录执行；独立 worktree 应使用主目录解释器并明确设置 `PYTHONPATH`：

```bash
.venv/bin/python scripts/setup/prepare_libero_registry.py list
.venv/bin/python scripts/setup/prepare_libero_registry.py plan \
  --source-id libero-official-goal-001 \
  --runtime-root /home/byd/Projects/sim-platform \
  --output /home/byd/Projects/sim-platform/.local-data/source-preparation/libero-registry/example-plan.json
.venv/bin/python scripts/setup/prepare_libero_registry.py apply \
  --plan /home/byd/Projects/sim-platform/.local-data/source-preparation/libero-registry/example-plan.json \
  --state /home/byd/Projects/sim-platform/.local-data/source-preparation/libero-registry/example-state.json
```

计划预览不联网；默认每阶段源文件总长度最多 8 GiB，网络收取/未决预留最多 12 GiB，
最多两个下载线程。默认预留 100 GiB 磁盘底线、其他在途工作 79 GiB，以及 4 GiB 输出空间。
预留值是这台机器当前任务组合的配置，不是 LIBERO 的通用空间需求。开始下一阶段前应核对
正在运行的任务；不得为通过预算检查而忽略真实预留。

原始缓存位于 `.cache/downloads/source-replay/libero-registry/`；安装目录为
`.local-data/source-replay/<source-id>/`。仅允许同文件系统普通硬链接，原始 HDF5 与安装
文件共用内容，不使用软链接绕过摘要或另复制一份大型数据。已有有效文件不覆盖、不自动删除。
下载中断和损坏诊断也保留，不能用文件存在或提前 EOF 判断完成。

重复执行同一 `apply` 会恢复原计划。它先核对持久化前缀 SHA，再发精确 Range 和 If-Range，
检查 206、Content-Range、ETag 和长度，最后核对完整 SHA。源锁和计划锁阻止重复写入。
跨调用累计网络字节预留与每文件最多 512 个 HTTP 请求；异常请求无法确定是否完整收取时
保留整个请求预留。计划/源身份变化、未归属的旧文件或不一致前缀会拒绝继续，并保留数据。

`max_seconds_per_file`（默认 3600）和 `max_total_seconds`（默认 14400）是**每次恢复调用**
的时间上限；它们不累加暂停期间的墙钟时间。当前 socket read 最多还有 60 秒超时余量，
不是进程级硬截止。网络/请求总上限不会因再次调用而重置。再次创建新计划不是绕过耗尽预算
的自动行为；应先查看原状态、失败原因和所需的明确新增预算。

## 冻结后批量原生验收

来源完整安装、执行代码与依赖复核完成后，才创建原生验证计划：

```bash
.venv/bin/python scripts/validation/validate_libero_registry.py plan \
  --source-id libero-official-goal-001 \
  --runtime-root /home/byd/Projects/sim-platform \
  --directory /home/byd/Projects/sim-platform/.local-data/validation/libero-registry-example \
  --output /home/byd/Projects/sim-platform/.local-data/source-preparation/libero-registry/example-validation-plan.json
.venv/bin/python scripts/validation/validate_libero_registry.py apply \
  --plan /home/byd/Projects/sim-platform/.local-data/source-preparation/libero-registry/example-validation-plan.json
```

每任务先目标 2 条／最多 8 候选／600 秒，再目标 20 条／全部有限来源候选／2400 秒。
源动作完整长度决定步数预算，上限 2000。原始动作 dtype 与值不改，只恢复一次官方初始状态
和场景 XML，在当前原生 `env.check_success()` 首次成功时记录完整末帧；动作耗尽仍未成功
就失败。小批和正式批分别保存，不能把重叠的 2 条加上正式 20 条称为 22 个独立来源。

每项仍是 Panda `OSC_POSE`、20 Hz，两个 128×128 RGB 视角、真实 T+1 观测及原始提交命令。
输出 profile 明确归一化请求与原生 controller clipping/scaling；特权 MuJoCo 状态不作为
策略观测。所有同一官方源 episode 的重放使用相同 TRAIN 家族，没有新场景扩增含义。

最多同时两个验证 worker，每个限定 Torch 1 线程、llvmpipe 2 线程、CUDA 可见设备数 0。
使用已固定的 Mesa EGL device 2，并在每个候选中读取实际 `GL_RENDERER`，必须为 llvmpipe
且设备带 `EGL_MESA_device_software`；不能自动回退 NVIDIA。驱动、原生源码/资产、来源和
provider 全部进入冻结身份，任一变化必须另行验收。

原生批次有持久化计划、原始服务 job/候选账本及逐 job 报告。恢复先排除仍存活的旧 worker；
不能因为监督进程重启就同时启动另一个写入者。已完成任务只重新读回核验，不重新执行。
只有明确传入 `--resume-interrupted` 才重试 interrupted job，沿用原候选账本，每阶段最多
两次尝试。partial/failed/cancelled 不会自动换 seed 或放宽判据。原始 job、候选和失败输出保留。
监督工具本身也冻结代码摘要，改变恢复逻辑后需新计划。

批次磁盘预览按**所有保留的尝试**计算候选输出与发布副本，而非只算两个活跃 worker。
每小批 128 MiB、每正式批 512 MiB，加 metadata 余量、worker episodes／publication／published
dataset 三份物理存储及最多两次尝试；12 项最坏输出预留 47.25 GiB。还要保留其他工作预留、未完成来源下载量和 100 GiB 底线。

## 证据与范围

验收工具只绕过独立进程中的“尚无证据”门禁，不绕过来源、原生资产、运行身份或预算失败，
也不会修改仓库能力门禁。每个成功正式批必须同时通过训练 reader 与
`scripts/validation/audit_libero_source_replay.py`：全源 SHA、原动作 dtype/逐值、初态误差、
原 XML 摘要、source family/split、实际 20 Hz 时间戳、T+1、两路非恒定 RGB 和实际软件渲染器。
读回审计核对记录；原生成功由执行器评估，不把审计描述为重新运行了一遍物理。

通用 `validate_libero_registry.py` 的 `current_status=passed`、`completed` 和
`evidence-for-review.json` 仅表示原生批次与上述数组读回审计通过，**尚不包含保存态 BDDL /
proprio 复算，不能据此直接准入**。还必须用对应原生解释器运行
`scripts/validation/audit_libero_saved_predicate.py <dataset> --report <new-report>`，
逐个数据集核对全部初末态的 fresh BDDL 与六类 proprio、来源、provider 和 dataset 摘要。
本次使用冻结的外部监督器强制原生→数组→保存态三阶段通过后才进入下一批。
只有正式 20 条的当前身份和两种审计均通过，才按具体任务更新
`config/generation/capability-gate.json`，同时绑定保存态审计路径与 SHA。
迁移前的 `docs/validation/validation-generation-capabilities.json` 保持只读。
`partial` 或只有通用验证结果的任务继续保持阻止。历史证据与失败输出不改写；
全 124 项登记不能当作全 124 项原生验收。

首阶段选择 12 个跨 suite 文件，总长 8,561,190,228 字节（低于 8 GiB）；具体选择、预算、
固定摘要及下载状态保存在 `.local-data/source-preparation/libero-registry/phase01-20261024-*`。
本说明中的工具能力与正式任务结果分开记录，实际通过范围以对应精简验收报告和当前 gate 为准。

首阶段完成后的实际 inode/占用核对发现原监督计划按两份输出估算 31.5 GiB，低估了 publication
这一独立副本。本次纠正仅用于后续新计划；原始计划、冻结执行身份和历史报告保持不变。首阶段
全部输出实际占用约 4.61 GiB，12 个原始 HDF5 缓存与安装副本均为同 inode 普通硬链接。后续
阶段必须使用修正后的三份预留，并重新核对其他任务占用与当时磁盘底线。

## 2026-10-24 暂停检查点：成功判据不一致，未准入

冻结执行树 `5dafa48` 的首阶段已下载并完整核验上述 12 个源，完成 12 个小批（24/24）与
12 个正式批（240/259）。正式输出包含 30,850 条原始命令、62,180 帧 RGB；现有读回审计
通过全源 SHA、动作逐值、初态、XML、family/split、时间及 T+1 检查，但成功字段只是读取
执行器记录，不等价于保存末态重新计算 BDDL。**这 12 项没有新增能力 gate，也没有合入 main。**

新增 `scripts/validation/audit_libero_saved_predicate.py` 使用完全相同的原生解释器、包、
provider、来源、模型 XML 与 BDDL，关闭相机及 renderer，直接恢复保存的初/末态，调用
一次 native forward 后重算原生 BDDL；不执行动作、不独立重写几何公式。只允许实际 FREE/BALL
四元数槽内不超过 8 个 float64 epsilon 的原生单位化舍入；其他物理状态及控制精确不变。
forward 派生的 `qacc_warmstart` 单独记录前后摘要；后续 metadata refresh/predicate 对全部
字段要求精确不变。原始 HDF5 初态必须经实际 native forward 精确重现记录初态，审计器不先
归一化输入。所有旧失败诊断保留，不修改数据。

四个复杂任务各 2 条试验通过后，全量保存态审计在第 4 个 dataset 发现真实读回不一致：
`libero-official-spatial-005`，正式 `gen-cc11572c0b4946c8adcc`，`demo_8` 的第 104 帧，
发布记录 native success=True，而 fresh forward 后原生 BDDL=False。此时完整检查通过的是
`10-003` 小批 2 条、正式 20 条及 `spatial-005` 小批 2 条；不能声称全部 264 条通过。
失败报告保存在主目录
`.local-data/validation/libero-registry-20261024-v1/phase01/saved-predicate-full-v1/`：
`libero-official-spatial-005-formal.json` 的 SHA-256 为
`412036c27905cf4b822186383245f02dd00ff65bd7414971c3a735463ab6f9a0`。
对应审计器 SHA-256 为 `d533332f251aae881ad70fc72a7b0669920136a3761cd1373d6ca7e07864a244`。

截至 2026-10-24 14:09 UTC 的暂停快照，根因**尚未确定**。固定 robosuite `step` 在每个物理子步执行 forward→step，
最后没有显式 forward；新旧 LIBERO provider 随后直接读取成功与物理状态。这是待验证的派生
几何缓存假设，尚不能排除审计环境重建遗漏，不得将其写为已确认的缺陷。12 个新 gate 保持关闭；
既有 6 项需要优先复核。下一步先仅在 CPU 无 renderer 下逐 goal 诊断接触、位置/阈值和保存态
一致性，再有界收集其余 dataset 影响；若需修改 provider，必须新身份重验，不能复用旧成功报告。

按用户要求暂停：下载、原生重放、保存态审计均已退出，没有后台续跑；本分支保存为 WIP。
不开始下一阶段下载，不新增 gate，不合入尚未通过的 registry 单元。预算已纠正为三副本；
当前其他任务预留合计 86 GiB、磁盘底线 220 GiB，12 项新阶段 47.25 GiB 输出不能承诺。
原始数据、失败证据和官方源全部保留。恢复时先重新核对可用空间与任务预留。

## 2026-10-25 恢复诊断：已确认缓存错位

原生无 renderer 的单例复现已排除重建假阴性。使用原 `demo_8`、seed `1533504965`、模型、
控制器及原动作，105 个保存状态与原发布数据逐字节相同，104 个返回 eef 也完全一致。第 104
步原生成功为 True，此时缓存中有碗与盘的 1 对接触；在同一环境仅执行 `sim.forward()` 后，
时间、qpos、qvel、ctrl 精确不变，但接触变为 0 对，成功变为 False。位置条件始终满足。
这是步后派生 pose/contact 缓存与保存的当前物理状态错位，并非调整阈值能够解决的问题。

最小共有修复在三种 LIBERO provider 中统一采用一次原生 `step(command)`，随后执行
`sim.forward()`、原生 metadata 更新、强制重新采样所有相机及 proprio，再读取当前 BDDL
成功与原生 `reward(command)`。截断读取底层 `env.done`，不再把 LIBERO wrapper 返回的旧
success 当作 horizon。动作原值与 dtype 保留，没有增加物理步或再次发出控制命令。额外 forward
会重算 solver warmstart，强制采样会推进 observable 内部采样时钟，因此不声称新旧后续轨迹
相同：三种 LIBERO provider 的执行身份变化，其他 provider 的依赖字节不变。

修复后单例在 123 个原动作预算内第 **105** 步成功。每帧的 eef 与当前 site 精确一致，另一
无 renderer、无动作环境逐帧恢复保存态并 forward 后，全部 105 帧 BDDL 与执行环境一致。
这只是有界诊断，不是 18 项正式验收。旧 6 项及首阶段新 12 项仍须按新身份各 2→20，且每个
数据集同时通过原动作读回与保存态 BDDL 审计；不得复用原 240 条的成功证据。

精简证据索引（均在主目录，原始数据未改写）：

| 证据 | 路径（`.local-data/validation/` 下） | SHA-256 |
|---|---|---|
| 原单例因果复现 | `libero-registry-20261025-diagnosis/replay-demo8-v1.json` | `4d1db4ba6d964b7ca8a444c522f7847ada6b64efca5ec77b677ac6c2c9d8bb9c` |
| 独立 10 种恢复变体 | `libero-capture-independent-20261025/inspect-restore-variants-v1.json` | `94d418035283c251a6d35095cedf2b7f9b8c129564279687c1c2af50af71fe55` |
| 独立逐字节交叉核对 | `libero-capture-independent-20261025/causal-crosscheck-v1.json` | `a858b998fa1afe02f5105eda1cc865092d85f9f5f9f2a764ba31d06bb16c0998` |
| 新 helper 单例及逐帧保存态复算 | `libero-registry-20261025-diagnosis/replay-demo8-fixed-v1.json` | `a64b04bd3ab283b439dafefa59122f98f832b8dbd6f1be68fc2a7777fddec6fc` |

保存态审计器现在按固定源唯一归属选择三种 provider，并核验各自当前代码、运行环境及来源；
不会将新 registry 的身份套用到旧两项或四 suite。诊断阶段修复、审计器及三副本预算先以
WIP 保存；以下正式结果仅恢复六个已验证任务，未验证 registry 配方继续关闭。

旧两项 provider 也已补齐完整 Mesa 绑定：目录冻结软件设备选择及驱动 SHA，worker 在导入
原生环境前核验并配置，逐候选读取实际 llvmpipe/Mesa、软件 device 扩展及 CUDA=0，profile
和 provenance 保留实际渲染器。三个 provider 的依赖清单覆盖渲染模块；这改变旧两项运行身份，
不沿用其原渲染证据。新一轮全部 18 项均使用明确的软件渲染路径。

保存态审计进一步逐值、逐 dtype 核对初末帧的 joint position/velocity、eef position/xyzw
quaternion、gripper position/velocity，任何缓存滞后、缺字段或数值差异均拒绝。本轮完整 CPU
回归 **1259 passed、0 skipped**，指定 Node v24.13.0 的 `npm --prefix apps/web run build`
通过；这些检查不替代正式原生验收。目录对照确认除本次 6 项 LIBERO 外，原 135 个完整配方
对象及其他 15 个 provider 身份不变，124 个新 registry 配方仍未准入。

本次使用一个独立软件渲染通道恢复旧 6 项；每阶段只有一次尝试、最多 2→20，输出按三副本
预留 **11.8125 GiB**。独立外部监督器必须在每个小批/正式批后完成原动作读回和 fresh BDDL /
proprio 审计才进入下一阶段，核对冻结摘要、STOP、进程清理和墙钟上限。其余 12 项所需
23.625 GiB 另行核对，不能将全 18 项的 35.4375 GiB 未经预算检查同时承诺。

## 2026-10-25 六项当前身份重验完成

冻结树 `a5e530a` 的 6 个小批全部 2/2，6 个正式批均达到 20 条：正式 **120/121**，
共 **12,135** 条原始 float64 命令、**24,510** 帧双路 RGB；小批另有 12 条执行、
1,245 条命令与 2,514 帧 RGB。正式批包含 120 个唯一源家族，小批 12 个家族全部与正式批
重叠，不能累计为 132 个独立示范。每个数据集均完成全源 SHA / 原命令读回与保存初末态
BDDL、六类 proprio 审计，全部初态 False、末态 True，原生物理状态及控制守卫通过。

书本入 caddy 正式批为 20/21，`demo_46` 原动作耗尽仍未达到当前成功条件，按原判据拒绝；
其他五项各 20/20。未调整原动作、阈值或补发动作。全部候选、失败和旧身份数据原样保留。

每候选实际渲染器为 Mesa llvmpipe，CUDA 设备数为 0；保存态复算不创建 renderer、
不执行 action step。这是**初末帧**独立保存态审计，不代表所有中间帧或 RGB 重新计算；
105 帧逐帧复算仅属于前述单例诊断。外部监督器已 completed，全部原生进程退出。

[精简验收与逐阶段报告索引](../validation/validation-generation-libero-current-state-20261025.json)
绑定新六项门禁及对应 saved BDDL / proprio 报告。registry 的 124 项仍不可用，
首阶段新 12 项需按新身份重新执行相同完整验收链；未开始新下载或下一批原生任务。

集成到主线 `7d6a8eb` 基点后的完整回归为 **1,334 passed、0 skipped**，指定 Node 构建通过。
只读完整目录为 265 项登记、90 项可用；旧 135 个非 LIBERO 配方完整对象和其 15 个 provider
身份不变，新 124 项全部不可用。另一个代理独立核对 132 条数据索引/NPZ、报告摘要和
初末审计绑定通过；没有再次运行原生。原始报告保留执行时全目录 worker 聚合摘要，
主线其他引擎变更造成聚合变化时，使用完全相同的选中 provider 依赖与配方身份核对，
不改写旧报告。
