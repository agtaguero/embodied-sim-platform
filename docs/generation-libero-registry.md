# LIBERO 全任务固定来源与分阶段验收

`config/generation/libero-official-registry.json` 将当前原生 BDDL 的 130 个任务逐一绑定到
官方 `yifengzhu-hf/LIBERO-datasets` 的固定 revision
`f13aa24a3da8c43c7225569f28c562979fa0e35a`。其中 6 个已完成验收的来源继续使用
原 provider、原配方和原身份；其余 124 个使用独立的 `libero_registry_source_replay`。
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
每小批 128 MiB、每正式批 512 MiB，加 metadata 余量、两份存储及最多两次尝试；12 项最坏
输出预留 31.5 GiB。还要保留其他工作预留、未完成来源下载量和 100 GiB 底线。

## 证据与范围

验收工具只绕过独立进程中的“尚无证据”门禁，不绕过来源、原生资产、运行身份或预算失败，
也不会修改仓库能力门禁。每个成功正式批必须同时通过训练 reader 与
`scripts/validation/audit_libero_source_replay.py`：全源 SHA、原动作 dtype/逐值、初态误差、
原 XML 摘要、source family/split、实际 20 Hz 时间戳、T+1、两路非恒定 RGB 和实际软件渲染器。
读回审计核对记录；原生成功由执行器评估，不把审计描述为重新运行了一遍物理。

只有要放行任务的 `current_status` 为 `passed`、其正式 20 条的当前身份和独立审计都通过，
才审阅 `evidence-for-review.json` 并按具体任务合入 `generation-capability-evidence.json`。
整批 `completed` 表示所选任务全部通过；`partial` 时仅已通过任务进入待审证据，失败任务保持
阻止。历史证据与失败输出不改写。全 124 项登记不能当作全 124 项原生验收。

首阶段选择 12 个跨 suite 文件，总长 8,561,190,228 字节（低于 8 GiB）；具体选择、预算、
固定摘要及下载状态保存在 `.local-data/source-preparation/libero-registry/phase01-20261024-*`。
本说明中的工具能力与正式任务结果分开记录，实际通过范围以对应精简验收报告和当前 gate 为准。
