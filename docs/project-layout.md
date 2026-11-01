# 工程目录与路径约定

工程按职责保存代码、配置、协议、工具和历史资料。2026-10-23 已撤销目录整理期间新增的 48 个过渡软链接，代码和当前文档直接引用规范路径；当时保留了链接指向的原文件、模型、环境和运行数据。2026-11-01 另将不被当前平台依赖的历史参考工程从工作树退役，恢复方式见下文。

## 当前结构

```text
sim-platform/
├── local_platform/               # 后端 Python 包、调度、适配器与 RPC 实现
├── apps/
│   └── web/                      # React 前端
├── config/
│   ├── requirements/             # 控制面依赖声明和锁定版本
│   └── runtime-specs/            # 基准/模型清单、依赖与安装辅助程序
├── contracts/                    # proto、schema、合同描述文件
├── tests/                        # 当前平台回归测试
├── scripts/
│   ├── run_local.sh              # 本地启动入口
│   ├── setup/                    # 控制面、基准和模型安装入口
│   ├── validation/               # HTTP、模型和基准验收工具
│   ├── dev/                      # RPC、fixture 等开发工具
│   ├── lib/                      # 脚本根目录定位
│   └── QA/                       # 独立模型对照工具及历史证据
├── docs/
│   ├── README.md                 # 文档导航
│   ├── version-control.md        # Git 工作约定
│   ├── validation/               # JSON 验收报告
│   └── assets/                   # 文档图片
├── .sim-platform-root            # 独立工具定位工程根目录的标记
└── pytest.ini                    # 默认收集 tests 中的当前平台测试
```

`local_platform/` 保持为根目录 Python 包，现有环境和模型的物理位置不变。当前平台直接读取根目录 `contracts/` 中的协议文件；历史合同描述也保留在该目录。

## 历史参考工程退役

2026-11-01 删除工作树中的 `archive/`：其中的 0.6.1 设计、Mock、SDK、部署模板、PostgreSQL 参考迁移和历史合同测试均不被当前平台导入或安装。原文件保留在退役前检查点 `checkpoint/2026-11-01-before-residue-cleanup`（提交 `67e63e8`）；该检查点只包含 Git 跟踪文件，不包含环境和运行数据。

从工程根目录只读查阅历史入口：

```bash
git show checkpoint/2026-11-01-before-residue-cleanup:archive/embodied_platform_v0_6_1/README.md
```

需要历史源码或合同生成器时，导出到新的临时目录，并一并恢复其依赖的根协议目录：

```bash
history_dir="$(mktemp -d /tmp/sim-platform-history.XXXXXX)"
git archive checkpoint/2026-11-01-before-residue-cleanup archive contracts | tar -x -C "$history_dir"
```

导出不安装历史依赖，也不改变当前工作树。历史说明和验收数字仅适用于当时版本；旧集群门禁、SQL 与 Mock 不作为当前功能就绪证据。当前 RPC 仍可由[协议目录](../contracts/README.md)中的命令生成。 本轮残留清理范围、保留依赖及验证结果见[清理验收记录](validation/validation-residue-cleanup-20261101.json)。

## 本机环境和数据

本机存储按运行环境、运行资产、安装缓存、下载暂存和记录分工。虚拟环境的 shebang、editable 安装及固定源码存在绝对路径，因此环境和源码继续保持原位置；可独立迁移的资产和安装材料使用下述目录。

| 目录 | 用途 | 约定 |
|---|---|---|
| `.venv/` | 控制面 Python 环境 | 启动入口继续使用 |
| `.runtimes/<名称>/`、`.runtimes/*-source/` | 独立环境、固定版本源码和工具环境 | 保持原路径；源码自带的资产继续跟随源码 |
| `.runtimes/assets/` | 独立运行资产 | 当前保留 `maniskill/data`、`maniskill/physx`；缺失标记也是有效状态数据 |
| `.models/` | 三套预训练模型和安装元数据 | 保持权重与安装摘要 |
| `.local-data/` | 数据库、模型注册、运行产物、日志、媒体和 fixture | 保持用户记录；普通启动检查使用临时数据目录 |
| `.local-data/generation/`、`.local-data/datasets/` | 冻结生成计划、候选账本与独立发布的数据集 | 不随评测记录删除；不提交原始轨迹 |
| `.runtimes/generation-maniskill/` | 专用 NumPy / SciPy 规划运行环境 | 只读复用原 ManiSkill 其余依赖，不改变评测环境 |
| `.cache/uv*`、`.cache/robotwin`、`.cache/robocasa` | 包安装与原生/JIT 构建缓存 | 原位保留，不能按体积直接认定为重复垃圾 |
| `.cache/wheels/` | 按模型或基准分类的 wheel 安装包 | 保留原文件及硬链接；`robotwin-verified` 使用指向兄弟目录的相对安装链接 |
| `.cache/downloads/` | 归档下载、模型与 wheel 下载暂存 | 与实际运行资产分开；已下载的有效安装归档继续保留 |
| `.cache/huggingface/` | Hugging Face/Xet 缓存 | ManiSkill 缓存位于 `maniskill/` 子目录；不与运行资产混放 |
| `.cache/isaacsim-6.2/` | 退役环境保留的构建和着色器缓存 | 按原 `site-packages` 相对路径保存，文件 inode 不变 |
| `validation-local/` | 本机历史验收产物 | 保留精简证据及后续明确依赖的数据；清理过时大产物 |
| `.local-data/validation/` | 隔离验证批次与诊断 | 执行下述测试产物保留规则；不能整目录清空 |

安装诊断资料放在 `.local-data/logs/setup/`。实际 RoboCasa 环境当前由本机设置指向外部 Conda 环境，项目内的固定源码继续使用；不能把整个工程文件夹视为可随意搬动的完整 Python 安装。

### 测试产物保留规则（2026-10-25 起）

用户已授权每次验证结束主动删除不再需要的测试数据。此规则替代历史记录中
“所有原始验证产物永久保留”的默认做法，历史结论和原始报告本身不回写。
清理与测试结果一起收尾；不能只积累临时数据等待用户提醒，也不能仅按文件年龄删除。

- 保留当前使用的环境、模型、运行资产、官方示范源、有效安装归档、wheel、包下载
  和可复用构建缓存；它们用于后续测试及离线镜像，不能当作测试输出清理。
- 运行中的批次及尚未完成的验收依赖整体保护。当前有效准入、后续训练／导出测试、
  必要故障复现需用到的轨迹保留一份完整数据及相关元数据。仍需独立读回时先完成审计。
- 已结束且审计通过的 worker／publication 中间副本，确认最终 published 文件逐字节
  一致后删除。生成发布过程仍保持隔离，清理发生在验证完成之后，不用硬链接代替该隔离。
- 已被新执行身份或正式批次替代且无引用的旧数组、录像、审计解包副本可以删除；
  同时保留小型报告、计划、摘要、失败原因和清理账本。依赖旧数组的复现脚本仍在用时
  保留其完整读取范围，不能只留下某一条而破坏会遍历全数据集的加载器。
- 删除数组后在新增清理记录中标注历史数据集仅剩元数据、无法再完整遍历或导出；
  不更改原始 manifest 或报告来隐藏删除，不把历史通过当作当前仍可重算的证据。
- 常驻平台用户数据和数据库不属于临时验证输出，使用已有生命周期接口处理；
  不在此清理流程中直接删除。每次汇报实际回收空间、保留范围及尚不能清理的依赖。

`scripts/dev/prune_validation_files.py` 仅处理明确计划中的普通文件，默认预检。
计划使用 `validation-file-prune.v1`：指定验证根目录、受保护相对路径及逐文件
路径、设备／inode／大小／修改时间／变更时间／SHA、保留或淘汰原因。
重复文件另指定完整保留路径；过时文件须有经核实的失效与无依赖依据。
调用前检查宿主进程的参数、工作目录及打开文件，禁止有并发写入的清理范围。

```bash
.venv/bin/python scripts/dev/prune_validation_files.py /tmp/reviewed-cleanup-plan.json
# 使用预检输出的实际 SHA；日志路径必须尚不存在。
.venv/bin/python scripts/dev/prune_validation_files.py /tmp/reviewed-cleanup-plan.json \
  --execute --expect-plan-sha256 <预检得到的SHA> --journal /tmp/cleanup-journal.jsonl
```

工具拒绝路径越界、符号链接、变化的文件和同一计划中被删除的保留副本；先检查
整个清单，再逐文件复查，持久化删除意图后才 unlink。日志、计划和最终空间快照
留作接续依据。失败后先检查日志和现状，再为剩余文件生成新计划，不覆盖原日志。
Git 不包含大数据，不能用切换提交恢复已删除的数组；恢复需保留源重新验证。

### 本机存储迁移

| 原位置 | 当前位置 |
|---|---|
| `.cache/{groot17,pi05,pi05-extra}-wheelhouse` | `.cache/wheels/{groot17,pi05,pi05-extra}` |
| `.runtimes/{robotwin,simpler}-wheels` | `.cache/wheels/{robotwin,simpler}` |
| `.runtimes/robotwin-verified-wheels` | `.cache/wheels/robotwin-verified` |
| `.runtimes/{groot17,oft}-wheel-downloads` | `.cache/downloads/{groot17,oft}-wheels` |
| 模型下载暂存 `.runtimes/*-downloads` | `.cache/downloads/{groot17,groot17-parallel,groot17-cosmos,oft}` |
| `.cache/maniskill/{data,physx}` | `.runtimes/assets/maniskill/{data,physx}` |
| `.runtimes/isaaclab-assets` | `.runtimes/assets/isaaclab` |
| `.cache/maniskill/downloads` | `.cache/downloads/maniskill` |
| `.cache/maniskill/huggingface` | `.cache/huggingface/maniskill` |
| `.cache/maniskill/unitree_h1_metadata` | `.cache/downloads/maniskill/metadata` |

`scripts/dev/migrate_runtime_storage.py` 默认仅预览。应用前先停止工作台、评测、训练和安装/下载进程，再执行：

```bash
.venv/bin/python scripts/dev/migrate_runtime_storage.py
.venv/bin/python scripts/dev/migrate_runtime_storage.py --apply --report /tmp/runtime-storage-migration.json
```

工具拒绝源/目标冲突、路径穿越符号链接和跨文件系统复制；通过原地重命名保留普通文件 inode、权限、mtime 和硬链接关系。再次运行会检查已迁移位置的安装链接，能够补齐目录已移动但链接尚未修复的中断状态。它不执行垃圾清理，也不创建旧路径兼容入口。旧版本实例切换到新代码前需要完成迁移；Git 回退代码本身不会自动恢复被忽略的本机目录。

存储迁移阶段的清理仅包含已核验的损坏/未完成下载、重复下载暂存、失败的 Python 3.10 环境、无用归档元数据和停用日志/PID。有效构建缓存、安装包、模型权重和历史评测记录保留。该阶段验证结果见[本机存储整理记录](validation/validation-runtime-storage.json)。

### 退役功能文件清理

2026-10-23 撤除 `.runtimes/assets/isaaclab` 的五份旧 Cartpole 资产，以及独立的 `.runtimes/isaacsim-6.2` 旧环境。当前五套基准和三个模型均不使用这两处安装内容。迁移表中的 IsaacLab 资产行仍记录此前路径变化，不表示该目录现在仍存在。

旧环境中的 `isaacsim/kit/cache` 和两个扩展内的预编译 shader `cache` 已移至 `.cache/isaacsim-6.2/`，沿用原 `site-packages` 下的相对层级；全部构建缓存和既有安装缓存保留。旧 Kit 日志和许可接受记录保存在 `.local-data/logs/retired-isaacsim-6.2/`，详见[清理与验证记录](validation/validation-retired-runtime-cleanup.json)。共享 Omniverse Hub 未停止，已打开日志通过原 inode 继续访问。

以下内容仍有当前依赖，继续保留：

- `.runtimes/isaaclab`：OFT 安装工具借用其 Torch 进行 CPU 权重转换；它的解释器和安装文件独立于已撤除的 Isaac Sim 环境。
- `.runtimes/isaaclab-source`：上述保留环境中的 editable 包指向此源码；保留完整环境，避免失效引用。
- `local_platform/runners/isaaclab.py`、`isaac62.py`：虽已退役，仍被当前评测计划的适配代码身份摘要覆盖；删除会使冻结计划失效。
- IsaacLab/IsaacSim 的安装脚本和规格：保留依赖重建入口及来源摘要。历史运行、模型 manifest 和验收证据保持原样。

需要恢复旧实验时，可依次运行 `scripts/setup/setup_runtimes.sh isaacsim-6.2` 和 `scripts/setup/setup_isaaclab.sh`。安装命令不会自动搬回保存的运行缓存；需要复用时，在恢复同版本环境后按清理记录的原位置与新位置映射恢复缓存。恢复安装不会重新开放已退役的 HTTP 运行入口。Git 仅记录本次文档、清单和验证结果，切换提交不会自动恢复被忽略的环境或资产。

## 路径迁移表

左侧入口已经撤销。新命令、代码引用和文件定位均使用右侧路径。

| 旧路径（已撤销） | 当前路径 |
|---|---|
| `web/` | `apps/web/` |
| `tests_local/` | `tests/` |
| `runtime-specs/` | `config/runtime-specs/` |
| `requirements-local.txt` | `config/requirements/local.in` |
| `requirements-local.lock.txt` | `config/requirements/local.lock.txt` |
| `embodied_platform_v0_6_1/` | 曾迁入 `archive/embodied_platform_v0_6_1/`，2026-11-01 已退役，见[恢复说明](#历史参考工程退役) |
| `embodied_platform_v0_6_1/contracts/` | `contracts/` |
| `scripts/setup_*.sh` | `scripts/setup/setup_*.sh` |
| `scripts/validate_*.py` | `scripts/validation/validate_*.py` |
| `scripts/generate_rpc.py`、`scripts/create_vla_fixture.py` | `scripts/dev/` 中同名文件 |
| `docs/validation-*.json` | `docs/validation/` 中同名文件 |

历史 JSON 报告中的路径、命令、运行 ID 和摘要是原始执行证据，不按此表回写。读取历史记录时用迁移表定位现有文件；新的测试或运行另存结果，不能把原报告当作新布局已经通过的证明。

## 模型身份与验证

平台严格校验已注册模型的后端代码和运行身份。调整被身份校验覆盖的代码、协议、模型规格或模型路径时，必须通过正式的“重新验证”流程创建新记录，复用已校验的本地权重。本机存储整理保持这些输入不变，并比较三模型身份前后完全一致；环境资产另外做就绪与原生运行检查。历史 manifest、模型记录和评测产物保留原样，不批量改写摘要，也不放宽身份校验。

[前一阶段结构验证](validation/validation-project-layout.json)记录的是保留过渡链接时的检查结果，继续作为该阶段的历史快照。[本轮规范路径验证](validation/validation-canonical-layout.json)记录 48 个过渡链接全部撤除、492 项平台测试与 198 项历史合同测试通过、三模型正式前向验证恢复 READY，以及网页和五套基准接口检查通过。旧模型 manifest、权重和历史验收 JSON 保持原样。

## 常用命令

从项目根目录执行：

```bash
# 安装和启动
./scripts/setup/setup_local.sh
./scripts/run_local.sh

# 当前平台测试
.venv/bin/python -m pytest -q

# 查看基准验收参数
.venv/bin/python scripts/validation/validate_benchmark_tasks.py --help

# 前端开发 / 构建
cd apps/web
npm run dev
# 或 npm run build
```

独立工具通过 `.sim-platform-root` 定位项目，不依赖调用者的工作目录。安装脚本、资源生成工具和实际验收脚本可能写入环境或数据；目录检查不应通过无参数执行这些工具来代替。

## 后续文件放置

- 后端业务和适配器放入 `local_platform/` 对应子包，前端功能放入 `apps/web/src/`。
- 固定版本清单和安装辅助程序放入 `config/runtime-specs/<名称>/`；当前活动基准列表仍由后端目录控制。
- 安装、验收、开发脚本分别放入 `scripts/setup/`、`scripts/validation/`、`scripts/dev/`。
- 平台回归测试放入 `tests/`；已退役的历史合同测试从上述 Git 检查点查阅，不再加入当前测试收集范围。
- 说明文档放入 `docs/`，精简 JSON 验收结果放入 `docs/validation/`；大体积运行输出仍使用 `.local-data/`。
- Git 只跟踪代码、配置、依赖锁和精简证据；环境、权重、数据库及缓存不提交，见[版本管理约定](version-control.md)。
