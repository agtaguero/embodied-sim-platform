# 工程目录与兼容约定

本次整理按职责划分可版本控制的工程文件，保留所有现有文件、运行数据和模型。文件通过同文件系统重命名迁移，没有复制依赖或权重；旧入口使用相对符号链接，访问的仍是同一份文件。

本次[验证记录](validation/validation-project-layout.json)：489 项测试通过，前端构建与临时数据库 HTTP 检查通过，三个模型运行身份和 127 个关键文件摘要与整理前完全一致。没有重新执行完整 GPU 模型推理或全套原生任务评测。

## 当前结构

```text
sim-platform/
├── local_platform/               # 当前后端 Python 包、调度、适配器与 RPC 实现
├── apps/
│   └── web/                      # React 前端，含原 node_modules 和 dist
├── config/
│   ├── requirements/            # 控制面依赖声明和锁定版本
│   └── runtime-specs/           # 基准/模型清单、依赖与安装辅助程序
├── contracts/                   # 原有 proto、schema、合同描述文件
├── tests/                       # 当前平台测试
├── scripts/
│   ├── run_local.sh             # 稳定的本地启动入口
│   ├── setup/                   # 控制面、基准和模型安装入口
│   ├── validation/              # HTTP、模型和基准验收工具
│   ├── dev/                     # RPC、fixture 等开发工具
│   ├── lib/                     # 脚本根目录定位
│   └── QA/                      # 保留原样的独立模型对照工具及证据
├── docs/
│   ├── README.md                # 文档导航
│   ├── validation/              # 已有 JSON 验收报告
│   └── assets/                  # 文档图片
├── archive/
│   └── embodied_platform_v0_6_1/ # 历史设计、SDK、集群和合同联调参考
├── .sim-platform-root           # 独立工具定位工程根目录的标记
└── pytest.ini                   # 默认只收集 tests，避免重复收集兼容入口
```

`local_platform/` 保持为根目录 Python 包。现有模型注册会严格校验后端代码摘要；本次不移动或改写后端代码，也不改写模型注册清单或放宽校验。

## 本机环境和数据

以下目录保留原物理位置，既不迁移，也不清理。虚拟环境的 shebang、editable 安装、第三方源码、执行记录中存在绝对路径，不能仅通过更改目录名称搬迁。

| 目录 | 用途 | 约定 |
|---|---|---|
| `.venv/` | 控制面 Python 环境 | 启动入口继续使用 |
| `.runtimes/` | 各独立环境、固定版本源码、部分资产和安装包 | 保持路径与硬链接关系；不按名称批量清理 |
| `.models/` | 三套预训练模型和安装元数据 | 保持权重与安装摘要 |
| `.local-data/` | 数据库、模型注册、运行产物、日志、媒体和 fixture | 保持用户记录；启动验证使用临时数据目录 |
| `.cache/` | 安装缓存与部分实际运行资产 | 特别是 `maniskill/` 含场景与 PhysX 库，并非全是可删缓存 |
| `validation-local/` | 本机历史验收产物 | 保留证据与原引用 |

## 兼容入口

新文件和新文档优先使用下表右侧路径。左侧路径保留为相对符号链接，不是重复副本。

| 旧路径 | 当前路径 |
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

后端及历史执行身份中的旧路径有意保留。请勿为了统一字符串而直接批量替换；移除兼容入口需要另行验证执行身份和历史记录。检索和测试优先指定当前路径，避免同时递归新旧入口。归档或复制整个工程时保留符号链接，不要展开后复制两份内容。

## 常用命令

从项目根目录执行：

```bash
# 安装和启动；旧 ./scripts/setup_local.sh 同样有效
./scripts/setup/setup_local.sh
./scripts/run_local.sh

# 当前平台测试；旧 tests_local 参数同样有效
.venv/bin/python -m pytest -q

# 前端开发 / 构建
cd apps/web
npm run dev
# 或 npm run build
```

根定位使用 `.sim-platform-root` 标记，不依赖调用者的工作目录。整理结构后的安装工具只修正路径定位，未执行安装、下载、资产重生成或模型重新注册。现有 `apps/web/dist/` 完整保留；目录整理验证时将构建输出放入临时目录。

## 后续文件放置

- 后端业务和适配器放入 `local_platform/` 对应子包；前端功能放入 `apps/web/src/`。
- 固定版本清单和安装辅助程序放入 `config/runtime-specs/<名称>/`；当前活动基准列表仍由后端目录控制。
- 安装、验收、开发脚本分别放入 `scripts/setup/`、`scripts/validation/`、`scripts/dev/`。
- 平台回归测试放入 `tests/`，历史工程测试留在 `archive/`；默认 pytest 不执行历史工程。
- 文档说明放入 `docs/`，精简 JSON 验收结果放入 `docs/validation/`；大体积运行输出仍使用 `.local-data/`。
- 新的第三方环境、源码和模型仍遵循既有安装脚本，避免手工改变环境布局或绕过来源校验。
