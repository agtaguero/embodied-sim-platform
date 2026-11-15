# Embodied Sim Platform

本地机器人仿真工作台：管理资产与任务场景、运行原生 Benchmark 评测、生成和管理示范数据。
React 前端、FastAPI 控制面、SQLite 持久化；仿真与模型在各自独立的 Python 进程中运行。

## 启动

```bash
./scripts/setup/setup_local.sh
./scripts/run_local.sh
```

默认地址为 http://127.0.0.1:8080，API 字段见服务的 `/docs`。
`SIM_PLATFORM_PORT` 设置端口，`SIM_PLATFORM_DATA` 设置实例数据目录，默认 `.local-data/platform/`。
原生环境与模型需另外安装，见[本地开发](docs/guides/local-development.md)和[运行环境](docs/guides/runtime-layout.md)。

## 当前范围

| 功能 | 入口说明 |
| --- | --- |
| 资产、场景和固定任务实例 | [资源管理](docs/guides/resources.md) |
| LIBERO、RoboTwin、RoboCasa、ManiSkill、SimplerEnv、RoboDojo 原生评测 | [基准目录](docs/benchmarks/benchmarks.md)、[模型评测](docs/guides/model-evaluation.md) |
| 原生专家、示范回放及官方扩增 | [数据合成](docs/guides/data-generation.md) |
| 官方文件获取、托管数据组合与导出 | [数据资产](docs/guides/data-assets.md)、[LeRobot v3](docs/lerobot-export.md) |
| 键鼠、浏览器手柄及外部输入采集 | [示范采集](docs/guides/data-capture.md) |

**当前处于结构重构后的全面重测准备阶段。** 功能接入不等于当前身份已验收；
历史运行数据已退役，旧报告不能作为本版准入或成绩。当前限制和待办统一见
[工程状态](docs/status.md)与[后续工作](docs/design/roadmap.md)。

## 开发

```bash
./scripts/dev/static_checks.sh
.venv/bin/python -m pytest -q tests
npm --prefix apps/web run build
npm --prefix apps/web test
```

测试使用隔离数据目录，原生/GPU 验收按所需环境另行执行，详见[本地开发](docs/guides/local-development.md)。
修改前阅读 [AGENTS.md](AGENTS.md)、[Git 约定](docs/version-control.md)和[工程目录](docs/project-layout.md)。
完整文档入口为 [docs/README.md](docs/README.md)；历史过程从 Git 查询。
