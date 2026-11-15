# 项目配置

这里保存可版本控制的配置，不放已安装环境、模型权重或运行结果。项目根目录的旧配置入口已撤销；从工程根执行命令时使用下列 `config/` 路径。

## 目录

| 位置 | 内容 | 主要读取方 |
|---|---|---|
| `requirements/local.in`、`requirements/local.lock.txt` | 控制面 Python 依赖声明及安装时使用的固定版本 | `scripts/setup/setup_local.sh` |
| `requirements/lerobot-export.lock.txt` | 独立 LeRobot 导出环境的固定版本 | [LeRobot 导出](../docs/lerobot-export.md) |
| `runtime-specs/<名称>/` | 各基准与模型环境的源码 revision、依赖锁、任务清单（`tasks.json`）、协议元数据及少量安装辅助程序 | `scripts/setup/`、各执行包的 preflight 与身份核验 |
| `runtime-specs/dependency-profiles.json` | 运行环境依赖分组 | `scripts/setup/apply_runtime_profile.py`、`check_runtime_dependencies.py` |
| `evaluation-protocols/` | 版本化官方评测协议；`index.json` 记录每个协议文件的 SHA-256 | `local_platform/evaluation_protocols/` |
| `generation/` | 数据合成的官方来源、资产清单、准入门禁（`capability-gate.json`）及 RoboCasa MimicGen 逐任务配置 | `local_platform/generation/` 的 provider，经源码清单纳入配方身份 |
| `generation-workbench/` | 数据合成工作台的基准范围决定与原生方法目录 | `local_platform/generation_control/workbench.py` |

`runtime-specs/isaaclab` 和 `isaacsim62` 保留历史支持材料，不代表当前活动目录。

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
