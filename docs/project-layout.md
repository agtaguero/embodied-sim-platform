# 工程目录与路径约定

本页是当前工程布局入口。2026-11-15 完成结构重构并按用户授权准备从空实例重测；
原迁移经过移到[历史记录](records/2026-11/project-layout-history.md)，其中的路径、
资格和恢复材料只代表当时状态，不代表本轮清理后仍可读取。

## 当前结构

| 目录 | 职责 |
| --- | --- |
| `local_platform/app/`、`runs/` | 应用装配、HTTP 边界、运行队列、存储与媒体 |
| `local_platform/native/` | 进程所有权、租约、原生服务、资格生命周期与共享身份校验 |
| `local_platform/models/` | 模型控制、profile 与策略客户端/服务端 |
| `local_platform/benchmarks/`、`evaluation/` | 基准目录、上下文、RPC、评测结果、比较与生命周期 |
| `local_platform/generation/` | 生成 worker、provider、执行合同；ManiSkill 共享实现位于 `maniskill_shared/` |
| `local_platform/data_assets/` | 严格数据格式、源完整性、导出字段映射和资产管理 |
| `local_platform/generation_control/` | 生成控制、展示与数据集生命周期 |
| `apps/web/src/features/`、`shared/` | 按领域的页面与公共组件；App 只装配路由、布局、总览 |
| `config/`、`contracts/` | 固定配置、依赖锁、provider 参数表与协议 |
| `scripts/setup/`、`validation/`、`dev/`、`lib/` | 安装、正式验收、维护工具与入口环境 |
| `tests/` | 八个领域测试包，公共 fixture 由各包 conftest 显式导出 |
| `docs/guides/`、`design/`、`benchmarks/` | 使用说明、设计边界及基准专项说明 |
| `docs/progress/`、`records/YYYY-MM/`、`validation/` | 阶段进度、历史记录及精简验收证据 |

`server.py`、`worker.py`、`runtime_paths.py` 继续作为稳定入口。普通库直接导入领域模块，
不通过 ASGI 入口创建默认数据库。具体职责见[后端导航](../local_platform/README.md)。

## 后端控制面分层

应用层装配领域服务；共享租约、JSON、进程环境和资格流程不反向依赖模型控制层。
RoboCasa 与 RoboTwin 依赖共享资格基类；Simpler 与 RoboDojo 依赖共享文件校验。
生成 worker 的公共身份与所选 provider 身份分开检查，新增共享依赖必须进入身份清单。
旧冻结计划及资格不改写为新摘要，全部正式重验后才能恢复当前执行资格。

## 本机环境和数据

| 目录 | 当前用途 |
| --- | --- |
| `.venv/` | 控制面依赖 |
| `.runtimes/envs/`、`sources/`、`overlays/` | 独立环境、固定源码、补充包 |
| `.runtimes/python/`、`tools/`、`assets/` | Python 基底、工具和运行资产 |
| `.models/` | 官方模型与 tokenizer 输入 |
| `.local-data/platform/` | 当前实例；历史运行与登记清空后重新创建 |
| `.local-data/source-replay/` | 重测复用的官方示范与完整原始发布包 |
| `.local-data/model-bindings/` | 本机模型绑定输入；旧绑定仍需按新代码正式重建/重验 |
| `.local-data/runtime-home/` | 第三方库使用的工程独立 home |
| `.local-data/maintenance/` | 当前必要清理账本和精简复核材料 |
| `.cache/` | 可重新获取或生成的缓存；Python 安装包默认保留 |

完整环境职责见[运行环境布局](guides/runtime-layout.md)，实例与历史退役状态见
[数据保留](guides/data-retention.md)。安装环境和权重不随代码重构搬动。

## 测试产物保留规则（2026-10-25 起）

每轮验证后清理已退出且无后续依赖的临时数据，保存精简结论与逐文件清单。
不得删除运行中的任务、唯一官方原始源、模型、运行资产或 Python 安装材料。
2026-11-15 用户明确授权退役过去的全部测试和运行数据，后续完全重测；历史报告
仅供查阅，清理后不能再声称旧数组、录像或数据库完整可读，Git 也不能恢复这些负载。

默认预检工具为 `scripts/dev/prune_validation_files.py`；执行需核对计划 SHA 和独立日志。
清理前检查宿主进程参数、工作目录和打开文件。工具不得沿符号链接越界删除。
每轮清理后汇报 `.cache/`、`.local-data/`、`.runtimes/` 的结构及占用，默认不展开模型。

## 路径迁移表

本次 29 个后端模块与 95 篇文档的完整路径映射记录在
[结构重构记录](records/2026-11/structure-refactor-20261115.md)。
历史 JSON 中的执行路径和摘要保持原字节；不作为当前启动命令。
旧的 Home、Conda、环境分层与实例迁移经过见[布局历史](records/2026-11/project-layout-history.md)。

## 常用命令

```bash
./scripts/setup/setup_local.sh
./scripts/run_local.sh
./scripts/dev/static_checks.sh
.venv/bin/python -m pytest -q
# 仅选择环境相关测试；标记不会自动跳过失败。
.venv/bin/python -m pytest -m 'native or egl or gpu'
npm --prefix apps/web run build
npm --prefix apps/web test
.venv/bin/python scripts/dev/index_validation.py
```

工程 Node/npm 位于 `.runtimes/tools/node/bin`。入口脚本通过
[runtime_paths.sh](../scripts/lib/runtime_paths.sh) 设置工具和缓存，不依赖个人 home。

## 后续文件放置

后端按领域放入 `local_platform/`，前端放入 `features/<领域>/` 或 `shared/`；
共享功能优先参数化，任务特有的初态、动作或成功判据保留显式适配器。
测试使用 `control_plane`、`native_execution`、`evaluation`、`models`、`generation`、
`data_assets`、`resources`、`tooling` 八个包；共享 fixture 名称需表达实际服务归属。

新验收 JSON 使用含领域、主题与日期的名字并不超过 200 KiB。旧记录不改名；
索引和新增规则由静态检查验证。文档统一从[导航](README.md)可达。
Git 只记录代码、配置、锁和精简证据，提交及线性集成规则见[版本管理](version-control.md)。
