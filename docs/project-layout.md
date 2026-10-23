# 工程目录与路径约定

工程按职责保存代码、配置、协议、工具和历史资料。本轮撤销目录整理期间新增的 48 个过渡软链接，代码和当前文档直接引用规范路径。原文件、模型、环境和运行数据继续保留；撤掉的是旧入口，不是其指向的内容。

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
├── archive/
│   └── embodied_platform_v0_6_1/ # 历史设计、SDK、集群和合同联调参考
├── .sim-platform-root            # 独立工具定位工程根目录的标记
└── pytest.ini                    # 默认收集 tests 中的当前平台测试
```

`local_platform/` 保持为根目录 Python 包，现有环境和模型的物理位置不变。当前平台和历史工具共享根目录 `contracts/` 中的协议文件。

## 本机环境和数据

以下目录不随本次整理迁移或清理。虚拟环境的 shebang、editable 安装、第三方源码及执行记录中存在绝对路径，不能仅通过更改目录名称搬迁。

| 目录 | 用途 | 约定 |
|---|---|---|
| `.venv/` | 控制面 Python 环境 | 启动入口继续使用 |
| `.runtimes/` | 各独立环境、固定版本源码、部分资产和安装包 | 保持路径与硬链接关系；不按名称批量清理 |
| `.models/` | 三套预训练模型和安装元数据 | 保持权重与安装摘要 |
| `.local-data/` | 数据库、模型注册、运行产物、日志、媒体和 fixture | 保持用户记录；普通启动检查使用临时数据目录 |
| `.cache/` | 安装缓存与部分实际运行资产 | `maniskill/` 含场景与 PhysX 库，不能整体当缓存删除 |
| `validation-local/` | 本机历史验收产物 | 保留证据 |

## 路径迁移表

左侧入口已经撤销。新命令、代码引用和文件定位均使用右侧路径。

| 旧路径（已撤销） | 当前路径 |
|---|---|
| `web/` | `apps/web/` |
| `tests_local/` | `tests/` |
| `runtime-specs/` | `config/runtime-specs/` |
| `requirements-local.txt` | `config/requirements/local.in` |
| `requirements-local.lock.txt` | `config/requirements/local.lock.txt` |
| `embodied_platform_v0_6_1/` | `archive/embodied_platform_v0_6_1/` |
| `embodied_platform_v0_6_1/contracts/` | `contracts/` |
| `scripts/setup_*.sh` | `scripts/setup/setup_*.sh` |
| `scripts/validate_*.py` | `scripts/validation/validate_*.py` |
| `scripts/generate_rpc.py`、`scripts/create_vla_fixture.py` | `scripts/dev/` 中同名文件 |
| `docs/validation-*.json` | `docs/validation/` 中同名文件 |

历史 JSON 报告中的路径、命令、运行 ID 和摘要是原始执行证据，不按此表回写。读取历史记录时用迁移表定位现有文件；新的测试或运行另存结果，不能把原报告当作新布局已经通过的证明。

## 模型身份与验证

平台严格校验已注册模型的后端代码和运行身份。路径引用更新也会改变代码摘要，因此已有记录必须通过正式的“重新验证”流程创建新验证记录，复用已校验的本地权重。历史 manifest、模型记录和评测产物保留原样，不批量改写摘要，也不放宽身份校验。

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
- 平台回归测试放入 `tests/`，历史工程测试留在 `archive/`。
- 说明文档放入 `docs/`，精简 JSON 验收结果放入 `docs/validation/`；大体积运行输出仍使用 `.local-data/`。
- Git 只跟踪代码、配置、依赖锁和精简证据；环境、权重、数据库及缓存不提交，见[版本管理约定](version-control.md)。
