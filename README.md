# Embodied Sim Platform

本地机器人仿真工作台支持管理资产与任务场景、运行原生 Benchmark 评测、生成和管理示范数据。
开发模式使用 React 前端、FastAPI 控制面和 SQLite，仿真与模型分进程运行。
[Kubernetes 工作台](docs/design/local-workstation-k3s.md)的独立构建、数据服务、迁移和验收单独管理。

## 启动

```bash
./scripts/setup/setup_local.sh
./scripts/run_local.sh
```

默认地址为 http://127.0.0.1:8080，API 字段见服务的 `/docs`。
`SIM_PLATFORM_PORT` 设置端口，`SIM_PLATFORM_DATA` 设置实例数据目录，默认 `.local-data/platform/`。
首次克隆到 Linux x86-64 后，安装入口会准备项目私有的 uv、Node.js 和 Python。
要安装原生基准、第三方源码、资产、权重及登记的公开轨迹，运行：

```bash
./scripts/setup/setup_local.sh --profile full
```

可先加 `--plan` 查看阶段与依赖。宿主要求、分项安装、下载失败后的续跑和原生验收边界见[安装指南](scripts/setup/README.md)。

## 当前范围

| 功能 | 入口说明 |
| --- | --- |
| 资产、场景和固定任务实例 | [资源管理](docs/guides/resources.md) |
| LIBERO、RoboTwin、RoboCasa、ManiSkill、SimplerEnv、RoboDojo 原生评测 | [基准目录](docs/benchmarks/benchmarks.md)、[模型评测](docs/guides/model-evaluation.md) |
| 原生专家、示范回放及官方扩增 | [数据合成](docs/guides/data-generation.md) |
| 官方文件获取、托管数据组合与导出 | [数据资产](docs/guides/data-assets.md)、[LeRobot v3](docs/lerobot-export.md) |
| 键鼠、浏览器手柄及外部输入采集 | [示范采集](docs/guides/data-capture.md) |

最近一次正式目录扫描中，ManiSkill 的 92 个配方全部取得普通生成资格。
RoboCasa MG60 的 60 个配方和 RoboTwin 的 100 个配方均有原生成功回合。逐项读回结果、当前模型身份与待验收范围见[工程状态](docs/status.md)。

## 开发

```bash
./scripts/dev/static_checks.sh
check_root="$(mktemp -d)" || exit 1
SIM_PLATFORM_DATA="$check_root/data" .venv/bin/python -m pytest -q tests --basetemp="$check_root/pytest"
source scripts/lib/runtime_paths.sh
sim_platform_node_path "$PWD" || exit 1
npm --prefix apps/web run build
npm --prefix apps/web test
```

默认本地安装包含收集完整测试套件所需的 Python 客户端。测试使用隔离数据目录，需要专用数据库的用例按环境跳过。
原生/GPU 验收按所需环境执行，详见[本地开发](docs/guides/local-development.md)。
修改前阅读 [AGENTS.md](AGENTS.md)、[Git 约定](docs/version-control.md)和[工程目录](docs/project-layout.md)。
完整文档入口为 [docs/README.md](docs/README.md)；历史过程从 Git 查询。
