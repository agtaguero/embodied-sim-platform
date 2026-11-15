> Historical layout narrative, frozen before the 2026-11-15 retest reset. Current paths are in [project layout](../../project-layout.md).

# 工程目录与路径约定

2026-11-07 的当前分层布局及恢复工具见[运行环境分层与独立性](../../guides/runtime-layout.md)。
环境使用 `.runtimes/envs/<名称>`，第三方源码使用 `.runtimes/sources/<原源码目录名>`，
RPC 等补充包使用 `.runtimes/overlays/<名称>`；`.venv`、Python 基底、资产、工具和
持久数据的目录职责保持独立。下文带日期的平铺目录、Conda/Home 收口记录保留为
迁移历史，不能据其旧路径启动新环境或复用旧执行资格。

2026-11-13 起当前平台实例固定使用 `.local-data/platform/`；共享官方示范继续在
`.local-data/source-replay/`，验证资料与退役归档单独管理。旧维护路径仅保留历史
兼容链接；默认启动不再使用 `.local-data/` 根目录的旧数据库。旧库保留，已有
隔离实例通过 `SIM_PLATFORM_DATA` 显式指定。迁移、恢复和保留状态见
[数据保留与运行实例](../../guides/data-retention.md)。

工程按职责保存代码、配置、协议、工具和历史资料。2026-10-23 已撤销目录整理期间新增的 48 个过渡软链接，代码和当前文档直接引用规范路径；当时保留了链接指向的原文件、模型、环境和运行数据。2026-11-01 另将不被当前平台依赖的历史参考工程从工作树退役，恢复方式见下文。

## 当前结构

```text
sim-platform/
├── local_platform/               # 后端 Python 包、调度、适配器与 RPC 实现
├── apps/
│   └── web/                      # React 前端：src/ 下按工作台领域分 features/，公共代码在 shared/
├── config/                       # 目录职责见 config/README.md
│   ├── requirements/             # 控制面依赖声明和锁定版本
│   ├── runtime-specs/            # 基准/模型清单、依赖与安装辅助程序
│   ├── evaluation-protocols/     # 版本化官方评测协议及摘要索引
│   ├── generation/               # 数据合成来源、资产清单与准入门禁
│   └── generation-workbench/     # 数据合成工作台范围与方法目录
├── contracts/                    # 当前策略与仿真 proto
├── tests/                        # 当前平台回归测试，按后端领域分 8 个包（见下文“后续文件放置”）
├── scripts/
│   ├── run_local.sh              # 本地启动入口
│   ├── setup/                    # 控制面、基准和模型安装入口
│   ├── validation/               # HTTP、模型和基准验收工具
│   ├── dev/                      # RPC、fixture 等开发工具
│   ├── lib/                      # 脚本根目录定位
│   └── QA/                       # 独立模型对照工具及历史证据
├── docs/
│   ├── README.md                 # 文档导航及放置/命名约定
│   ├── version-control.md        # Git 工作约定
│   ├── validation/               # JSON 验收报告
│   └── assets/                   # 文档图片
├── .sim-platform-root            # 独立工具定位工程根目录的标记
├── pytest.ini                    # 默认收集 tests 中的当前平台测试，根目录加入导入路径
└── ruff.toml                     # 静态检查规则（只启用致命错误类规则）
```

`local_platform/` 保持为根目录 Python 包，现有环境和模型的物理位置不变。当前平台直接读取根目录 `contracts/` 中的协议文件；旧 HTTP/Schema 合同已从工作树移除，恢复方法见[协议目录](../../../contracts/README.md)。

## 后端控制面分层

`local_platform/server.py` 保留 ASGI 入口，`app/` 装配服务及 HTTP 边界，`runs/` 管理
运行模型、存储、队列、绑定与批次。库调用应直接导入 `runs.manager.Manager` 或
`runs.repository.Store`，应用工厂位于 `app.factory.create_app`，避免导入服务器入口
时创建默认数据库。比较与历史媒体归入 `evaluation/`，发布数据关联归入 `data_assets/`，生成展示/协调归入
`generation_control/`；模块职责见[后端导航](../../../local_platform/README.md)。独立原生 provider 按已验收批次收拢到同名包，尚未验收的共享模块保留原路径，具体范围见[原生 provider 整理](../../guides/native-provider-layout.md)和 [MimicGen 局部整理](mimicgen-binding-repair.md)。
阶段范围、验证与后续边界见[工程精简记录](structure-cleanup.md)。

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

导出不安装历史依赖，也不改变当前工作树。历史说明和验收数字仅适用于当时版本；旧集群门禁、SQL 与 Mock 不作为当前功能就绪证据。当前 RPC 仍可由[协议目录](../../../contracts/README.md)中的命令生成。 本轮残留清理范围、保留依赖及验证结果见[清理验收记录](../../validation/validation-residue-cleanup-20261101.json)。

## 本机环境和数据（分层整理前的迁移记录）

本机存储按运行环境、运行资产、安装缓存、下载暂存和记录分工。2026-11-03 将本机环境原来依赖的 home 下 Python、Conda 环境、工具和 RoboCasa 资产收口到工程目录，具体映射见下文。虚拟环境的 shebang、editable 安装和固定源码仍包含工程绝对路径，因此这次收口不代表整个文件夹可以任意改名或移动。

| 目录 | 用途 | 约定 |
|---|---|---|
| `.venv/` | 控制面 Python 环境 | 启动入口继续使用 |
| `.runtimes/<名称>/`、`.runtimes/*-source/` | 独立环境、固定版本源码和工具环境 | 保持原路径；源码自带的资产继续跟随源码 |
| `.runtimes/python/` | 工程内 uv 管理的 Python 基础安装 | 当前保留 CPython 3.11.16、3.12.14 及目录内版本别名；虚拟环境需要其解释器与标准库 |
| `.runtimes/robocasa/` | RoboCasa365 原生运行时（uv venv） | `settings.json` 的 `runtimes.robocasa.python` 与 `robocasa_execution.native_python` 直连它；`.runtimes/generation-robocasa` 是指向它的相对符号链接。由 `scripts/setup/setup_robocasa.sh` 按 `config/runtime-specs/robocasa/requirements.txt` 重建，只含仿真侧 51 个包；模型侧的 lerobot/diffusers/datasets 归 `.runtimes/policy-pi05-robocasa` |
| `.runtimes/conda/` | （已清空） | 2026-11-07 起工程内不再有 Conda 环境：`alpha-seed-mujoco` 于 11-06 删除，`robocasa` 由 `.runtimes/robocasa` 取代 |
| `.runtimes/tools/{bin,node,ov-hub}/` | uv/uvx、独立ffmpeg、Node.js/npm、Omniverse Hub 安装 | 工程入口优先使用；缺少工具时明确报错，不自动下载替代解释器 |
| `.runtimes/assets/` | 独立运行资产 | 当前保留 `maniskill/data`、`maniskill/physx`；缺失标记也是有效状态数据 |
| `.models/` | 官方权重、tokenizer 和安装元数据 | 必需输入不放入缓存；保持权重与安装摘要 |
| `.local-data/` | 数据库、模型注册、运行产物、日志、媒体和 fixture | 保持用户记录；普通启动检查使用临时数据目录 |
| `.local-data/source-replay/<source-id>/` | 正式官方示范与完整原始发布包 | 轨迹、manifest、必要的 `source.zip` / `source.tar` 同处保存；缓存可删除，完整原包不按解包子集去重 |
| `.local-data/generation/`、`.local-data/datasets/` | 冻结生成计划、候选账本与独立发布的数据集 | 不随评测记录删除；不提交原始轨迹 |
| `.local-data/runtime-home/` | 工程进程默认使用的 home | 保存第三方库默认的用户配置/数据；与真实 `/home/byd` 分开，不复制个人凭据 |
| `.runtimes/generation-maniskill/` | 专用 NumPy / SciPy 规划运行环境 | 自 2026-11-06 起基底改用 `.runtimes/python/cpython-3.12.14-linux-x86_64-gnu`，自带 NumPy 1.26.4 / SciPy 1.15.3 overlay，不再依赖 Conda 基底 |
| `.runtimes/libero-pi05-official/`、`.runtimes/libero-pi05-official-source/` | π0.5 作者入口回归的独立 Python 3.8 客户端与固定 LIBERO 源码 | 固定依赖锁见 `config/runtime-specs/libero-pi05-official/`；原平台 LIBERO 环境保留，运行方式见[作者入口回归](../../benchmarks/libero-pi05-official-regression.md) |
| `.cache/uv*`、`.cache/robotwin`、`.cache/robocasa` | 包安装与原生/JIT 构建缓存 | 可重建；Python 安装材料默认保留，其他缓存核对无运行引用后可清理 |
| `.cache/conda/`、`.cache/pip/`、`.cache/npm/` | 工程内包安装材料与缓存 | Conda 迁移使用已有归档和离线复制；保留可复用安装包 |
| `.cache/ov/`、`.cache/nvidia/`、`.cache/{torch*,triton,numba,matplotlib}/` | Hub、GPU、编译及绘图缓存 | 工程进程默认落在这里；不能据此删除其他程序仍使用的 home 缓存 |
| `.cache/wheels/` | 按模型或基准分类的 wheel 安装包 | 保留原文件及硬链接；`robotwin-verified` 使用指向兄弟目录的相对安装链接 |
| `.cache/downloads/` | 下载暂存与可复用安装材料 | 正式源数据入库后可清理经核验的重复下载；Python 安装包保留，唯一原始数据先入库 |
| `.cache/huggingface/` | 可重建的 Hugging Face/Xet 缓存 | 不存放唯一模型输入；Octo 离线 tokenizer 使用 `.models/octo/tokenizer-runtime/` |
| `.cache/isaacsim-6.2/` | 退役环境保留的构建和着色器缓存 | 按原 `site-packages` 相对路径保存，文件 inode 不变 |
| `validation-local/` | 本机历史验收产物 | 保留精简证据及后续明确依赖的数据；清理过时大产物 |
| `.local-data/validation/` | 隔离验证批次与诊断 | 执行下述测试产物保留规则；不能整目录清空 |

安装诊断资料放在 `.local-data/logs/setup/`。本机 RoboCasa 的设置现指向 `.runtimes/robocasa/bin/python`，源码仍使用 `.runtimes/robocasa-source`；`.runtimes/generation-robocasa` 是指向工程内 `robocasa` 的相对链接。控制面及部分 Python 3.10 环境仍使用 `/usr/bin/python3.10` 与系统标准库；Linux 系统库、OpenGL/EGL/Vulkan 和 GPU 驱动仍由操作系统提供。

### 虚拟环境基底统一（2026-11-06）

原先 `maniskill`、`isaaclab`、`generation-maniskill`、`generation-robocasa-mimicgen` 以 `.runtimes/conda/*` 作为 PEP 405 基底解释器，因此删除 Conda 目录会连带破坏这些环境。现全部基座改为 `.runtimes/python/` 下的 uv CPython：

| 环境 | 新基底 | 说明 |
|---|---|---|
| `maniskill`、`isaaclab`、`generation-maniskill` | `cpython-3.12.14-linux-x86_64-gnu` | 与原 Conda 3.12.14 版本完全一致 |
| `generation-robocasa-mimicgen` | `cpython-3.11.16-linux-x86_64-gnu` | 原 `--system-site-packages` 共享 Conda 基底，已补齐 143 个依赖并置 `include-system-site-packages = false`，现自包含 |

同时回收了 `scp -r` 产生的冗余：4 处 `lib/python3.1` 截断重复目录（`python3.11` 被截为 `python3.1`，源码与真实目录一致、差异仅在 `__pycache__`），以及被解引用成 7.3G 实体目录的 `.runtimes/generation-robocasa`（已恢复为指向 `conda/robocasa` 的符号链接）。

基底改完后 `.runtimes/conda/alpha-seed-mujoco` 已无任何运行时引用（基底、`settings.json`、符号链接、`.pth`、二进制硬编码、进程占用均查空），于同日删除，回收 7.8G。

### 移除最后一个 Conda 运行时（2026-11-07）

`conda/robocasa` 是当时仅存的 Conda 环境，但它在运行时并非必需：所有业务依赖本就用 pip 装在它的 `site-packages` 里，Conda 层只提供解释器和 31 个系统库，与 `alpha-seed-mujoco` 同构。且 `scripts/setup/setup_robocasa.sh`、`docs/benchmarks.md` 从一开始就指定 `.runtimes/robocasa` 才是运行时目录。

改由官方脚本重建：`bash scripts/setup/setup_robocasa.sh`，解释器取 `.runtimes/python/cpython-3.11.16-linux-x86_64-gnu`，依赖按 `config/runtime-specs/robocasa/requirements.txt`（23 个直接依赖，连传递共 51 个）。脚本自带 `link_assets.py`、`generate_catalog.py`、`tasks.json` 比对和 `runtime_status` 校验，退出码 0，365 个任务全部 `available: true`。新环境 749M，比原 Conda 环境的 7.3G 少 89%，差额主要是原环境混入的训练侧包（lerobot、datasets、diffusers、huggingface-hub、aiohttp 等），这些属于 `.runtimes/policy-pi05-robocasa` 模型环境的职责。

随后 `settings.json` 的 `runtimes.robocasa.python` 与 `robocasa_execution.native_python` 改指 `.runtimes/robocasa/bin/python`，`.runtimes/generation-robocasa` 改指同级 `robocasa`，`.runtimes/conda/` 移除。`scripts/dev/localize_python_environments.py` 未改动——它是 2026-11-03 那次从外部 miniconda 收口的历史迁移工具，已完成使命，只在需要从 Conda 重放迁移时才用。

### Home 依赖收口与恢复（2026-11-03）

下表中的工程根目录为 `/home/byd/Projects/sim-platform`，右列均相对该目录。迁移复用本机已有内容，外部原件保持原样；表格记录的是当前路径绑定，不是删除外部目录的清单。

| 迁移前外部依赖 | 工程内对应位置与处理 |
|---|---|
| `/home/byd/.local/share/uv/python/cpython-3.11.16-linux-x86_64-gnu` | `.runtimes/python/cpython-3.11.16-linux-x86_64-gnu`，连同 `cpython-3.11-linux-x86_64-gnu` 版本别名 |
| `/home/byd/.local/share/uv/python/cpython-3.12.14-linux-x86_64-gnu` | `.runtimes/python/cpython-3.12.14-linux-x86_64-gnu`，连同 `cpython-3.12-linux-x86_64-gnu` 版本别名 |
| `/home/byd/miniconda3/envs/alpha-seed-mujoco` | `.runtimes/conda/alpha-seed-mujoco`；保留已装包版本，依据本地安装包修正包含旧前缀的文件 |
| `/home/byd/miniconda3/envs/robocasa` | `.runtimes/conda/robocasa`；离线复制、修正前缀与原生库路径，再更新本机设置 |
| `/home/byd/Projects/robocasa` 的 editable 源码引用 | `.runtimes/robocasa-source` 的既有固定版本源码 |
| `/home/byd/Projects/robocasa/robocasa/models/assets` | `.runtimes/robocasa-source/robocasa/models/assets`；把逐文件外部软链接物化为独立普通文件，逐文件校验原内容 |
| `/home/byd/Projects/robosuite` 的 editable 源码引用 | `.runtimes/robocasa-robosuite-source`；复用已有同版本源码，核验共有文件内容一致 |
| `/home/byd/.local/bin/{uv,uvx}` | `.runtimes/tools/bin/{uv,uvx}` |
| `/home/byd/.nvm/versions/node/v24.13.0` | `.runtimes/tools/node`，包含 Node.js 和 npm |
| `/home/byd/.local/share/ov/pkg/hub-2.3.0` | `.runtimes/tools/ov-hub`；工程子进程使用独立 exclusive 实例 |
| `/home/byd/.cache/ov` 的静态下载与构建缓存 | `.cache/ov`；复制并逐文件校验 1,079 个文件，约 7.46 GiB，排除活动 Hub 数据库及锁 |
| home 下各工具默认缓存位置 | 工程 `.cache/` 的对应子目录；这是后续读写默认值的收口，不表示搬走了所有原缓存 |

启动与安装入口通过 [runtime_paths.sh](../../../scripts/lib/runtime_paths.sh) 设置工程工具和缓存。默认 home 为 `.local-data/runtime-home`，XDG 配置和数据目录位于该 home 下；`XDG_CACHE_HOME` 默认是工程 `.cache`。PATH 固定为工程工具加系统目录，清理继承的 Python/Conda 环境与外部动态库路径。UV 禁止自动下载 Python，优先查找本地安装，同时允许系统 Python 3.10。模型适配器仍可选择自己的已验证 Hugging Face 快照；通用入口不额外设置会覆盖该选择的 `HF_HUB_CACHE`。Hub 使用工程副本、`.cache/ov/cache/hub` 和 `.local-data/logs/ov/hub`，不停止或改写宿主已有的共享 Hub。直接运行第三方命令时也必须带入工程环境设置；显式覆盖 `SIM_PLATFORM_RUNTIME_HOME`、`SIM_PLATFORM_SYSTEM_PATH`、工具路径或缓存变量可以重新引入工程外依赖，应在覆盖后重新审计。

Python 收口工具为 [localize_python_environments.py](../../../scripts/dev/localize_python_environments.py)，默认打印预检计划，`prepare` 与 `rewire` 分阶段处理本地副本和解释器绑定。资产复用入口 [link_assets.py](../../../config/runtime-specs/robocasa/link_assets.py) 现在复制实际文件，拒绝覆盖不同内容、目录链接越界及遗留外部链接；`--dry-run` 仅预检。它们不是用于删除 home 原件的工具。

这次资产路径变化同时改变 MimicGen 执行身份。旧清单原字节保留后，通过正式 `prepare_manifest` 完整读取两套资产树的 124,376 个文件，确认内容摘要未变，再更新 42 个当前配置绑定。用户本次选择只完成迁移和核心验证，**43 项 RoboCasa MimicGen 正式生成验收明确保留为 `pending_revalidation`**；历史成功条数和报告仍表示迁移前结果，不能继续准入新执行身份。其他 207 项生成证据条目保持不变。资产清单核验、准入阻断测试及未覆盖范围见[专项记录](../../validation/validation-mimicgen-runtime-localization-20261103.json)；目录布局与资产字节一致本身不代表模型前向或原生闭环已验收。

迁移、隔离检查与核心验证结果汇总于[工程运行依赖迁移记录](../../validation/validation-self-contained-runtime-20261103.json)。系统 Python 3.10、Linux 系统库和 NVIDIA 驱动仍是宿主依赖；本次迁移不等于完整操作系统镜像，也不保证直接改动工程绝对路径后无需重新定位。

恢复材料位于 `.local-data/validation/self-contained-runtime-20261103/`：

- `asset-cutover.json` 和 `robocasa-assets.before.tar.gz` 保存资产切换与旧树信息。冗余的 `robocasa-assets.before/` 解包树已在逐项核对归档后删除，清单见 `asset-backup-cleanup-files.jsonl.gz`。旧归档包含原软链接，不能替代外部目标文件的备份；恢复这些链接前必须确认外部原件仍存在。
- `settings.before.json`、`settings.after.json`、`python-rewire-plan.json` 和 `python-rewire.json` 保存设置及解释器、`pyvenv.cfg` 等路径变更的前后值。
- `mimicgen-manifest/assets-manifest.before.json`、`capability-gate.before.json`、`definitions.before/` 和 `migration-result.json` 保存原清单、原准入证据、旧配置与此次新摘要。旧原生报告不回写。
- `mimicgen-revalidation-pending/` 只保存43项后续重验的历史预算调查与未启动的调度材料，没有创建自动运行任务。

恢复前先停止平台服务及其评测、生成、训练、安装/下载进程，确认没有运行引用，并单独保存当前本机设置和数据。核对上述摘要和逐项计划后，按所选版本配套恢复解释器路径、源码/资产、设置与清单；不要只回滚 Git 配置而保留另一套环境绑定。恢复旧软链接树需要其外部目标，保留新本地资产则需要与之匹配的新清单。环境或执行身份再次变化后，仍须按正式流程产生新的模型/任务验证证据；不得把历史门禁或报告复制回来冒充当前通过。Git 提交与检查点均不包含这些忽略目录中的实际安装内容和运行数据。

### 测试产物保留规则（2026-10-25 起）

用户已授权每次验证结束主动删除不再需要的测试数据。此规则替代历史记录中
“所有原始验证产物永久保留”的默认做法，历史结论和原始报告本身不回写。
清理与测试结果一起收尾；不能只积累临时数据等待用户提醒，也不能仅按文件年龄删除。

- 保留当前使用的环境、模型、运行资产、官方示范源及 Python 安装包、wheel、包下载。
  可重建的构建/格式缓存与经核验的重复下载，在任务退出且无引用后可按清单清理；
  不再因“可复用”而无限期保留全部缓存。唯一源数据先入库，不按缓存目录名直接删除。
- 运行中的批次及尚未完成的验收依赖整体保护。当前有效准入、后续训练／导出测试、
  必要故障复现需用到的轨迹保留一份完整数据及相关元数据。仍需独立读回时先完成审计。
- 已结束且审计通过的 worker／publication 中间副本，确认最终 published 文件逐字节
  一致后删除。生成发布过程仍保持隔离，清理发生在验证完成之后，不用硬链接代替该隔离。
  对仍须按多个历史路径读取的冻结 NPZ，允许在验证完成、无写入者且摘要一致后维护性
  合并为同一物理 inode；仅共享不可再写的验证材料，不改变运行期隔离。已退役批次
  可连同唯一派生负载清理并标记仅剩元数据，不能因旧审计引用永久保留副本。具体边界见
  [冻结数组与旧测试退役](../../guides/data-retention.md#旧测试退役与冻结数组共享2026-11-13-后续决定)。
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

存储迁移阶段的清理仅包含已核验的损坏/未完成下载、重复下载暂存、失败的 Python 3.10 环境、无用归档元数据和停用日志/PID。有效构建缓存、安装包、模型权重和历史评测记录保留。该阶段验证结果见[本机存储整理记录](../../validation/validation-runtime-storage.json)。

### 退役功能文件清理

2026-10-23 撤除 `.runtimes/assets/isaaclab` 的五份旧 Cartpole 资产，以及独立的 `.runtimes/isaacsim-6.2` 旧环境。当前五套基准和三个模型均不使用这两处安装内容。迁移表中的 IsaacLab 资产行仍记录此前路径变化，不表示该目录现在仍存在。

旧环境中的 `isaacsim/kit/cache` 和两个扩展内的预编译 shader `cache` 已移至 `.cache/isaacsim-6.2/`，沿用原 `site-packages` 下的相对层级；全部构建缓存和既有安装缓存保留。旧 Kit 日志和许可接受记录保存在 `.local-data/logs/retired-isaacsim-6.2/`，详见[清理与验证记录](../../validation/validation-retired-runtime-cleanup.json)。共享 Omniverse Hub 未停止，已打开日志通过原 inode 继续访问。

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
| `tests/test_*.py` 及测试辅助模块（2026-11-15 前） | `tests/<领域>/` 中同名文件，领域划分见“后续文件放置” |
| `apps/web/src/` 平铺的组件、状态与样式（2026-11-15 前） | `apps/web/src/shared/` 或 `apps/web/src/features/<领域>/` 中同名文件 |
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

[前一阶段结构验证](../../validation/validation-project-layout.json)记录的是保留过渡链接时的检查结果，继续作为该阶段的历史快照。[本轮规范路径验证](../../validation/validation-canonical-layout.json)记录 48 个过渡链接全部撤除、492 项平台测试与 198 项历史合同测试通过、三模型正式前向验证恢复 READY，以及网页和五套基准接口检查通过。旧模型 manifest、权重和历史验收 JSON 保持原样。

## 常用命令

从项目根目录执行：

```bash
# 安装和启动
./scripts/setup/setup_local.sh
./scripts/run_local.sh

# 当前平台测试
.venv/bin/python -m pytest -q

# 静态检查：致命错误类 lint 与 Markdown 链接/锚点（不运行测试和原生环境）
./scripts/dev/static_checks.sh

# 查看基准验收参数
.venv/bin/python scripts/validation/validate_benchmark_tasks.py --help

# 前端构建：从工程根目录，在子 shell 使用工程工具和缓存
(
  source scripts/lib/runtime_paths.sh
  sim_platform_runtime_environment "$PWD"
  sim_platform_node_path "$PWD"
  npm --prefix apps/web run build
  # 开发时将上一行替换为 npm --prefix apps/web run dev
)
```

独立工具通过 `.sim-platform-root` 定位项目，不依赖调用者的工作目录。安装脚本、资源生成工具和实际验收脚本可能写入环境或数据；目录检查不应通过无参数执行这些工具来代替。

## 后续文件放置

- 后端业务和适配器放入 `local_platform/` 对应子包。前端入口 `main.tsx`、`App.tsx` 与全局 `styles.css` 留在 `apps/web/src/`；跨工作台复用的 API 客户端、轮询、导航和分页放入 `src/shared/`；其余按工作台领域放入 `src/features/<领域>/`：`runs`（运行媒体、执行容量、运行环境提示）、`models`、`evaluation`（原生评测、协议方案与结果比较）、`generation`（数据合成与采集）、`data`（数据集与来源）、`resources`（资源、文件、资产预览、场景与组合任务）。组件的样式文件与组件放在同一目录。前端测试按文件名定位源码（`apps/web/tests/source-files.cjs`），因此 `src/` 下的文件名必须唯一，`source-files.test.cjs` 会检查。
- 固定版本清单和安装辅助程序放入 `config/runtime-specs/<名称>/`；当前活动基准列表仍由后端目录控制。
- 安装、验收、开发脚本分别放入 `scripts/setup/`、`scripts/validation/`、`scripts/dev/`。
- 平台回归测试放入 `tests/<领域>/`，按被测的主要后端包选择：`control_plane`（`app`、`runs`、执行容量、运行环境目录、媒体）、`native_execution`（各基准 `*_execution`/`*_serial`、`robodojo`、`runners`、`integration`）、`evaluation`（协议、方案、协议执行、比较与生命周期）、`models`（`vla`、模型登记与控制、外部策略、策略 RPC）、`generation`（`generation*` 与采集）、`data_assets`、`resources`（资源、文件、资产检查、场景与组合任务），以及 `tooling`（`scripts/` 工具与工程布局检查）。只测试某个脚本的用例放在该脚本服务的领域，通用工程工具放 `tooling`。`tests/` 是 Python 包：测试之间共享辅助函数时使用包路径导入（如 `from tests.models.test_vla_policy import ExplicitTestVLA`），子进程需要导入测试模块时把工程根目录放入 `PYTHONPATH`；工程根目录用 `Path(__file__).resolve().parents[2]`，共享数据放在 `tests/fixtures/`。`tests/conftest.py` 在每个测试结束后恢复 `os.environ`，避免被测代码在进程内写入的渲染器等环境变量影响后续测试；测试需要改环境变量时使用 `monkeypatch.setenv`。已退役的历史合同测试从上述 Git 检查点查阅，不再加入当前测试收集范围。
- 说明文档放入 `docs/`，精简 JSON 验收结果放入 `docs/validation/`；大体积运行输出仍使用 `.local-data/`。新文档须从 `docs/README.md` 链接，命名与体积要求见[放置与命名约定](../../README.md#放置与命名约定)。
- Git 只跟踪代码、配置、依赖锁和精简证据；环境、权重、数据库及缓存不提交，见[版本管理约定](../../version-control.md)。
