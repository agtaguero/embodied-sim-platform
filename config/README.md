# 项目配置

这里保存可版本控制的配置，不放已安装环境、模型权重或运行结果。项目根目录的旧配置入口已撤销；从工程根执行命令时使用下列 `config/` 路径。

## 目录

| 位置 | 内容 | 主要读取方 |
|---|---|---|
| `requirements/local.in`、`requirements/local.lock.txt` | 本地开发与原生 worker 平台层的 Python 依赖及固定版本 | `scripts/setup/setup_local.sh` |
| `requirements/platform-roles.json` | 从本地锁选择控制面与 CPU worker 的公共依赖和资源检查增量，单列开发工具 | `scripts/dev/build_capability_image.py` |
| `requirements/lerobot-export.lock.txt` | 独立 LeRobot 导出环境的固定版本 | [LeRobot 导出](../docs/lerobot-export.md) |
| `version.json` | 平台发布版本的唯一来源 | `local_platform/version.py`、`apps/web/vite.config.ts` |
| `runtime-specs/<名称>/` | 各基准与模型环境的源码 revision、依赖锁、任务清单（`tasks.json`）、协议元数据及少量安装辅助程序 | `scripts/setup/`、各执行包的 preflight 与身份核验 |
| `runtime-specs/dependency-profiles.json` | 运行环境依赖分组 | `scripts/setup/apply_runtime_profile.py`、`check_runtime_dependencies.py` |
| `evaluation-protocols/` | 版本化官方评测协议；`index.json` 记录每个协议文件的 SHA-256 | `local_platform/evaluation_protocols/` |
| `generation/` | 数据合成的官方来源、资产清单、准入门禁（`capability-gate.json`）及 RoboCasa MimicGen 逐任务配置 | `local_platform/generation/` 的 provider，经源码清单纳入配方身份 |
| `generation-workbench/` | 数据合成工作台的基准范围决定与原生方法目录 | `local_platform/generation_control/workbench.py` |

`runtime-specs/isaaclab` 和 `isaacsim62` 保留历史支持材料，不代表当前活动目录。

## Python 依赖锁

各锁记录精确版本和准许的文件 SHA-256，安装使用 `--require-hashes`。保持版本只更新摘要时，
以现有锁为输入重新生成（命令中的 `<输出>` 写到临时文件，核对版本无变化后替换）：

```bash
uv pip compile config/requirements/local.lock.txt --python-version 3.10 \
  --generate-hashes --no-annotate --no-header -o <输出>
```

导出锁用 `--no-deps --python-version 3.11` 生成：torch/torchvision 只从 PyTorch CPU 索引
（`--index-url https://download.pytorch.org/whl/cpu`）取摘要，其余包只从 PyPI 取，
因为该索引转存的部分通用包不发布摘要。升级版本时修改 `local.in` 或导出锁后重新生成并完整回归。
`local.in` 的 `gymnasium[classic-control]` 在 1.4.0 解析为 `pygame-ce`，而现行锁固定 `pygame==2.6.1`
且不安装该扩展；从 `local.in` 重新解析前须先确认取舍。
控制面 Python 3.10 对应 Pillow 12.3.0；导出环境 Python 3.11 对应 Pillow 13.0.0，
不能将导出锁的 Pillow 直接用于控制面。安全迁移及独立导出验收待办见[后续工作](../docs/design/roadmap.md)。

## 身份约束

- 运行清单中固定的 revision、摘要和任务 ID 属于执行身份，目录整理不修改这些内容。
- `generation/` 下的文件可被 provider 注册（`local_platform/generation/providers/*.json`）的 `sources` 列出，修改、移动或改名会改变对应配方身份，需要按正式流程重新验证。
- `evaluation-protocols/` 的文件内容由 `index.json` 摘要锁定；新增协议版本另建文件，不改写已发布版本。

## 安装辅助程序与验收文件

`runtime-specs/*/` 中现有的 `*.py`（例如 `generate_catalog.py`、`install_weights.py`、`link_assets.py`）以及 `validation.json`、`*-validation.json`、`download-comparison.json` 等历史证据，被安装脚本、preflight 或身份清单按原路径引用，**保持原位置**，不随目录整理迁移。

新增内容按职责放置：

- 新的安装、转换或下载程序放入 `scripts/setup/`，在 `runtime-specs/<名称>/` 中只保留它读取的固定清单。
- 需随源码保留的精简验收结果放入 `docs/validation/`，命名规则见[文档与验收资料约定](../docs/README.md#维护约定)。
- 新的基准或模型环境新建 `runtime-specs/<名称>/`，至少包含固定来源（`source.json`）和依赖锁。
