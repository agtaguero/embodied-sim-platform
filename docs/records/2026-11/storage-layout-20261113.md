# 清理后存储结构（2026-11-13）

当前常驻实例、共享官方源、安装材料及运行环境的职责已经分开。剩余体积主要来自
保留的 Python 安装材料、官方源、历史证据和实际环境，不宜按目录大小整批删除。
本轮按新的退役决定清理无现行依赖的旧测试负载，并将保留区重复 NPZ 合为单份
物理存储。累计回收 83,524,476,928 字节，约 **77.79 GiB**（分配文件空间，未扣账本
增长，不包含前轮回收）。详见[专项验证](../../validation/validation-local-data-retirement-20261113.json)。

## `.cache/`：152.87 GiB

| 组成 | 分配空间 | 职责与判断 |
|---|---:|---|
| `uv/` | 82.62 GiB | 主包安装缓存，按用户偏好保留 |
| `uv-*` | 28.06 GiB | 各运行环境的隔离安装缓存；合并有索引与版本边界，不能只按名称去重 |
| `wheels/` | 28.21 GiB | 可复用 Python wheel 安装材料 |
| `conda/`、`pip/` | 0.86 GiB | 包安装材料 |
| `ov/` | 9.39 GiB | Omniverse 构建/运行缓存；后续清理仍须核对共享进程引用 |
| `isaacsim-6.2/` | 1.95 GiB | 退役版本的可重建构建与着色器缓存，已有独立命名 |
| `downloads/` | 1.53 GiB | 剩余安装/资产材料，主要为 ManiSkill、OFT wheel、RoboCasa |
| 其他 | 约 0.25 GiB | Hugging Face、CUDA、Warp、着色器等小型缓存 |

组织基本合理：正式数据和必要模型输入已脱离缓存。约 139.75 GiB 的 Python 包材料
是有意保留的离线安装资源；“可重新下载”不等于本轮应删除。

## `.local-data/`：约 141.50 GiB

| 组成 | 分配空间 | 职责与判断 |
|---|---:|---|
| `source-replay/` | 99.62 GiB | 共享官方源及必要原包，本轮保护 |
| `validation/` | 31.89 GiB | 现行依赖、冻结验收资料与旧批次摘要；相同 NPZ 只保留一份物理存储 |
| `platform/` | 4.35 GiB | 当前常驻实例的数据库、运行记录和实例数据集 |
| `maintenance/` | 约 2.05 GiB | 迁移、审计、引用与退役账本；不作为新实例入口 |
| `retired-worktree-assets/20261113/` | 1.65 GiB | 保留的安装材料、原始源码/资产及精简历史记录；旧生成数据和失效安装已退役 |
| 旧入口及其他资料 | 约 1.94 GiB | `generation/` 0.89、`datasets/` 0.34、`runtime-home/` 0.19、`generation-inputs/` 0.14 GiB 等 |

结构已收敛到当前平台、正式源、验证资料和维护账本。旧 `generation/`、`datasets/`
路径仍出现在现行依赖闭包中，故保留其完整相关内容；它们不能仅因在顶层就清空。
4 个 `runtime-isolation-backups/` 只剩小型环境重建元数据。旧实例数据库也不与
`platform/` 合库或替换当前实例；本轮没有操作这些旧业务记录。
`maintenance/native-modules-20261108/robodojo-live` 仍是受保护的兼容链接。

本轮核查范围为 168 个旧测试/归档单元及 4 个旧环境安装备份；其中已退役负载的
目录明确只能查看历史摘要，不能再完整遍历、导出或从前轮映射恢复已被本轮退役的
数据。16 份历史审计曾直接引用的 271 个重复数组已随旧批次退役。

保留区 5,132 个 NPZ 路径现在对应 3,754 份物理数据，内容相同但占不同 inode 的
分组为零；其中 1,378 个路径通过硬链接共享 643 个保留数组。此结论仅覆盖核验过的
冻结验证数组，不扩展到当前平台运行期的隔离文件或其他在途任务。
686 份保留数据集清单中，154 份在清理前已缺少部分数组；前后结果相同，没有新增
缺失或身份摘要变化。保留原报告不代表这些历史数据集仍完整或自动具备当前资格。

## `.runtimes/`：212.13 GiB

这里保存可执行环境及其运行依赖。六个一级目录职责合理，不能因为名称与其他环境
相似就视为冗余。本轮不改其代码、包、资产或执行身份。

```text
.runtimes/
├── envs/       124.98 GiB  20 个隔离环境
├── sources/     43.05 GiB  18 个固定版本源码树
├── assets/      41.47 GiB  独立仿真资产
├── tools/        2.13 GiB  Node、uv、构建与下载工具
├── python/       0.48 GiB  4 套基础解释器及版本别名
└── overlays/     0.02 GiB  RPC 补充依赖和少量历史安装材料
```

### `envs/`：按执行角色隔离

下表 Python 和包版本读取自本机安装记录，表示当前安装组成，不代表本轮重新通过
原生模型/仿真验收。空间按此次实际目录统计，四舍五入后小计可能有差异。

| 环境 | GiB | Python | 用途与分离依据 |
|---|---:|---|---|
| `isaaclab` | 24.21 | 3.12 | IsaacLab/Isaac Sim 6.2，Torch 2.11；大型仿真依赖 |
| `robodojo` | 19.83 | 3.11 | RoboDojo 仿真，Isaac Sim 5.1、Torch 2.7；与 IsaacLab 版本不同 |
| `robotwin` | 7.65 | 3.11 | RoboTwin 仿真、规划与任务执行，Torch 2.7.1 |
| `maniskill` | 7.72 | 3.12 | ManiSkill 仿真，Torch 2.9 + CUDA 12.8 |
| `libero` | 2.15 | 3.10 | 平台 LIBERO，Torch 2.2.2 CPU、MuJoCo 2.3.7 |
| `robocasa` | 1.65 | 3.11 | RoboCasa 仿真，MuJoCo 3.3.1、Torch 2.7.1 CPU |
| `simpler` | 0.86 | 3.10 | Simpler 基准客户端环境 |
| `libero-pi05-official` | 4.59 | 3.8 | π0.5 作者入口回归，Torch 1.11 + CUDA 11.3、MuJoCo 3.2.3 |
| `generation-maniskill` | 7.58 | 3.12 | ManiSkill 原生数据生成，与评测进程隔离 |
| `generation-libero` | 1.92 | 3.10 | LIBERO 数据生成，Torch 2.2.2 CPU、MuJoCo 2.3.7 |
| `generation-robocasa` | 0.86 | 3.11 | RoboCasa 生成基础环境，MuJoCo 3.3.1 |
| `generation-robocasa-mimicgen` | 0.36 | 3.11 | MimicGen/Robomimic 原生生成依赖；目录空间不等于完整依赖闭包 |
| `policy-robodojo-pi05` | 9.30 | 3.11 | RoboDojo 专用 π0.5 推理，Torch 2.10、JAX 0.5.3 |
| `policy-groot17` | 8.19 | 3.12 | GR00T 1.7 推理，Torch 2.9、Transformers 4.57.3 |
| `policy-pi05` | 7.73 | 3.11 | 通用 π0.5 推理，Torch 2.7.1、JAX 0.5.3 |
| `policy-pi05-robocasa` | 7.58 | 3.11 | RoboCasa 专用 π0.5 推理及固定配置 |
| `policy-oft` | 6.03 | 3.10 | OpenVLA-OFT 推理，Torch 2.2、Transformers 4.40.1 作者分支 |
| `policy-octo` | 5.98 | 3.10 | Octo 推理，JAX 0.4.20、Transformers 4.37.2 |
| `oft-converter` | 0.75 | 3.12 | OFT 权重受限转换，Torch 2.7.1 CPU；不借用推理环境 |
| `protobuf-build` | 0.04 | 3.10 | gRPC/Protobuf 协议代码生成工具环境 |

同名库有不同 Python ABI、Torch/CUDA/MuJoCo 版本和固定验收身份。即使版本相同，
生成与评测的环境生命周期也不同。因此目前保留隔离；不能把这些可升级安装文件
套用到冻结 NPZ 的硬链接去重规则。以后如果决定停用某个执行入口，再连同配置、
源码依赖和新验证一起退役相应环境，不能只删环境目录。

### `sources/`：固定源码与上游自带资产

18 棵源码树约 43.05 GiB，主要组成如下：

| 组成 | GiB | 用途 |
|---|---:|---|
| `robocasa-source` | 22.84 | RoboCasa 源码树，含原生路径布局中的上游资产 |
| `robotwin-source` | 15.71 | RoboTwin 源码树，含任务/机器人资产 |
| `robocasa-robosuite-source` | 1.23 | RoboCasa 配套 Robosuite |
| `libero-source`、`libero-pi05-official-source` | 各 0.73 | 平台与作者入口各自固定的 LIBERO 源码 |
| `robodojo-source` | 0.65 | RoboDojo 源码 |
| `simpler-source` | 0.42 | Simpler 源码 |
| `robotwin-curobo-source` | 0.31 | RoboTwin 的 cuRobo 规划依赖 |
| `isaaclab-source` | 0.15 | IsaacLab 源码与 editable 安装依赖 |
| `oft-transformers-source` | 0.11 | OFT 作者的 Transformers 分支 |
| 其余 8 棵 | 约 0.19 | `robocasa-robomimic-source`、`robocasa-mimicgen-source`、`groot17-source`、`policy-octo-source`、`openpi-source`、`openpi-robocasa-source`、`oft-source`、`maniskill-ppo-source` |

前两棵树占源码目录大部分空间，是因为上游把资源放在源码树内。为目录外观而搬走
这些资源会改变原生查找路径和执行身份，本轮不搬移。不同入口的两套 LIBERO/OpenPI
源码也不能只看名称就认定完全相同。

### `assets/`、`tools/`、`python/`、`overlays/`

- `assets/robodojo` 38.49 GiB，`generation-native-ports` 1.54 GiB，`maniskill` 1.44 GiB：
  按使用者分组的独立运行资产；与安装缓存、正式示范数据分开。
- `tools/node` 1.57 GiB、`ov-hub` 0.35 GiB、`bin` 0.12 GiB、`cmake-4.0.2` 0.08 GiB、
  `aria2` 0.006 GiB：前端、Hub、uv/uvx、FFmpeg、构建和下载工具。
- `python/` 实体为 CPython 3.12.14（0.20 GiB）、3.11.16（0.16 GiB）、
  3.8.20（0.09 GiB）、3.10.12（0.03 GiB）；短版本目录是符号链接，不是额外副本。
  虚拟环境依赖这些基础解释器与标准库。
- `overlays/benchmark-rpc` 约 15 MiB：基准 RPC 补充依赖；`oft-converter-extra` 约 1 MiB：
  旧安装材料，已不是当前转换依赖，按保留 Python 安装材料的约定留下。

总体结构已足够合理。下一步平台重测应验证各入口是否仍需保留，而不是先合并这些
互有版本约束的环境。体积最大的优化机会来自停用完整执行能力，不能从目录名或
重复库名直接推导删除结论。

## 统计与恢复边界

使用单次 `du -x -B1 --max-depth=2 .cache .local-data .runtimes` 统计分配空间，不跟随
符号链接；同一轮的硬链接只计一次。审计账本持续写入会带来少量增长。
RoboDojo 的 `isaacsim/kit/data/documents/Kit/shared/screenshots` 子目录无读取权限，
统计不含其不可读内容；该目录不在清理范围内。原始两级结构表及错误记录均保留。

本轮逐文件删除账本、保留文件摘要、269 项目录状态和前后验证位于
`.local-data/maintenance/local-data-retirement-20261113/`；最新状态入口为
`.local-data/retention-index.json`。Git 记录工具与精简说明，不包含大文件；切换代码
提交不能恢复已退役的负载，后续平台重测必须产生新数据与新证据。
