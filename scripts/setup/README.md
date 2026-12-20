# 从新克隆安装

在 Linux x86-64 上准备 Bash、Git、系统 Python 3.10 或更新版本、GNU tar/xz 和 HTTPS 根证书。从仓库根目录运行：

```bash
./scripts/setup/setup_local.sh --profile full --plan
./scripts/setup/setup_local.sh --profile full
```

第一条命令只列出阶段。第二条从发布方下载并校验项目工具链，创建控制面环境、构建前端，然后安装六个基准、独立生成与模型环境、固定提交的第三方源码、仿真资产、策略权重和已登记的公开轨迹。轨迹范围由 [config/generation](../../config/generation) 定义。权重、基准与资产的版本和下载规则见[运行规格](../../config/runtime-specs)。

`full` 和 `--only benchmarks` 不再额外安装已退役的独立 Isaac Lab 基准。
RoboDojo 继续使用其[专用锁和源码](../../config/runtime-specs/robodojo)及随源码提供的 Isaac Lab。
历史回放或诊断如需独立环境，可按下表显式选择。

全量安装需要可访问 PyPI、GitHub、Hugging Face、PyTorch、NVIDIA 及各基准的资产源，需预留数百 GiB 磁盘。GPU 基准依赖宿主 NVIDIA 驱动、C/C++ 编译器及 EGL。RoboTwin 构建 cuRobo 时优先使用已配置的 CUDA 工具链，缺少 `nvcc` 时会把固定的 NVIDIA 编译组件安装到 `.runtimes/tools/cuda-12.8.1`。编译默认同时运行两个作业，可用 `MAX_JOBS` 调整。受限文件需要发布方授权，ManiSkill 的 `AssemblingKits-v1` 源站状态见[工程状态](../../docs/status.md)。

ManiSkill 在下载 Python 包前检查 OpenCV 注册任务所需的 OpenGL 和 GLib 运行库。Ubuntu 和 Debian 缺库时安装器会使用 root 或 sudo 安装 `libgl1` 和 `libglib2.0-0`。

ManiSkill、RoboTwin、RoboDojo 和 Isaac 的安装阶段默认最多同时下载四个 Python 包，HTTP 读取超时为 120 秒。可通过 `UV_CONCURRENT_DOWNLOADS` 和 `UV_HTTP_TIMEOUT` 调整。登记了大小与 SHA-256 的轨迹原包在连接提前结束时从已收到的字节继续下载，整包校验通过后才导入。

软件回归、LIBERO 源回放和 RoboCasa 轨迹转换共用 Mesa 软件 EGL。安装入口会检查驱动，在 Ubuntu 和 Debian 上通过系统 apt 补齐缺少的运行库，普通用户需要 sudo 权限。其他发行版需预装 Mesa EGL 和软件 DRI 驱动。已有可用驱动的主机直接复用。

已有 ManiSkill 官方 ZIP 时，将原名文件放在 `.cache/downloads/maniskill/originals/`，或将 `SIM_PLATFORM_MANISKILL_ARCHIVE_DIR` 指向其所在目录。全量安装优先按登记的 SHA-256 检查原包，在临时目录解压成功后才发布资产，并保留原包。例如，已有 `assembling_kits_v1.zip` 和 ManiSkill 环境时，可以单独执行 `./scripts/setup/setup_maniskill.sh --assets-only --assets AssemblingKits-v1`。

已有 RoboTwin 官方 ZIP 时，把 `SIM_PLATFORM_ROBOTWIN_ARCHIVE_DIR` 指向其所在目录。安装器校验并复用原包，可从完整的 `objects.zip` 直接读取物体目录。新下载的 ZIP 保存在 RoboTwin 源码的 `assets/` 中，详见[RoboTwin 安装说明](../../config/runtime-specs/robotwin/README.md)。迁移 RoboDojo 资产时复制发行清单内的文件。安装器会从 `*_tmp.yml` 为当前路径生成机器人配置。

下载 Cosmos 前须由有权访问的账号在本机完成 Hugging Face 登录。安装入口在 Cosmos 阶段识别调用用户的 Hub 登录路径，也支持显式设置 `HF_TOKEN_PATH`。已有完整 GR00T/Cosmos 安装时，入口按发行清单校验 18 个推理文件，可离线复用。

浏览器阶段下载锁定的 Chromium 并实际启动它。Ubuntu 和 Debian 精简镜像缺少浏览器共享库时，脚本调用 Playwright 的系统依赖安装器，完成后再次启动验证。

| 所需内容 | 命令 |
| --- | --- |
| 控制面、锁定的 Python 依赖、前端构建 | `./scripts/setup/setup_local.sh` |
| 软件回归环境、固定 Panda 模型与页面冒烟用 Chromium | `./scripts/setup/setup_local.sh --profile ci` |
| PushT 官方轨迹、两个控制模式、收集版本控制器及三组 PPO 权重 | `./scripts/setup/setup_local.sh --only pusht-inputs` |
| 历史独立 Isaac Sim 6.2 与 Isaac Lab 环境，仅显式选择 | `./scripts/setup/setup_local.sh --only isaaclab` |
| 独立的 MuJoCo/Gymnasium 和 robosuite 环境 | `./scripts/setup/setup_local.sh --only cpu --only robosuite` |
| 全部登记的模型及各自依赖 | `./scripts/setup/setup_local.sh --only models` |
| 全部登记的轨迹及其原生转换环境 | `./scripts/setup/setup_local.sh --only trajectories` |
| 仅下载 RoboCasa 的登记源包 | `./scripts/setup/setup_local.sh --only robocasa-archives` |

`--only` 可重复指定，入口会按依赖顺序安装。失败的阶段会使命令返回非零，并在末尾列出。其他独立阶段继续执行。修复对应的网络或宿主依赖后可重跑同一命令，已校验的下载保存在项目内。控制面可通过 `./scripts/run_local.sh` 启动。

运行环境、源码、权重、官方轨迹和下载缓存分别放在 `.runtimes/envs/`、`.runtimes/sources/`、`.models/`、`.local-data/source-replay/` 和 `.cache/`。RoboCasa 从公开示范生成本机 HDF5 与绑定提案，保存到 `.local-data/generation-inputs/reproduced/<任务>/binding-update.json`。原生环境路径、驱动、模型或输入身份变更后，需在目标机重新冻结并验收。各配方的发行材料和物理执行条件见[运行环境](../../docs/guides/runtime-layout.md)与[数据合成](../../docs/guides/data-generation.md)。
