# 工程目录与数据清理

| 目录 | 用途 |
| --- | --- |
| `apps/web/` | React 工作台；`dist/` 是服务使用的构建产物 |
| `local_platform/` | 控制面与隔离执行入口，见[模块导航](../local_platform/README.md) |
| `config/`、`contracts/` | 固定规格、依赖锁、协议与生成代码输入 |
| `scripts/setup/`、`scripts/dev/`、`scripts/validation/` | 安装、维护及验收工具 |
| `tests/` | 按领域组织的软件回归 |
| `docs/` | 现行说明、未完成工作及仍被读取的精简证据 |
| `.venv/` | 控制面 Python 环境 |
| `.runtimes/{envs,sources,assets,python,overlays,tools}/` | 独立运行环境及固定输入，见[运行环境](guides/runtime-layout.md) |
| `.models/` | 模型权重与 tokenizer，默认保留 |
| `.cache/` | 可重建缓存、下载及 Python 安装材料 |
| `.local-data/` | 实例数据、官方源和必要运行输入，不提交 Git |

## CI 使用的缓存

[软件回归工作流](../.github/workflows/regression.yml)在空 runner 上运行 `--profile ci`。远程缓存按操作系统、体系和锁文件生成键，并复用以下内容：

| 路径 | 用途 |
| --- | --- |
| `.cache/downloads/toolchain/` | 校验过的 uv wheel 与 Node.js 归档 |
| `.cache/downloads/mujoco-menagerie-b0655057a9df/` | 组合任务回归用的固定 Panda XML 和网格 |
| `.cache/uv/` | 锁定控制面 Python 依赖的下载和解包缓存 |
| `.cache/npm/_cacache/` | 前端 npm 锁文件对应的下载内容 |
| `.cache/ms-playwright/` | 页面冒烟使用的锁定 Chromium 无头浏览器 |

开发机上现有的目录不会自动上传到 GitHub。初次 CI 直接从发布方获取材料。原生 wheelhouse、HF 权重缓存、官方轨迹归档、渲染与 GPU 编译缓存服务于本机或原生验收。worker 镜像的构建上下文通过 `.dockerignore` 排除私有运行目录和字节码。

2026-11-21 抽查发现，`.cache/wheels/robotwin/` 内的 Torch 2.7.1 Linux CPython 3.11 wheel 为 1,615,874,770 字节，PyPI 同名文件为 821,174,704 字节，两者归档摘要不同，包内 11,010 份文件的大小、CRC 和发行 RECORD 一致。本轮为原生安装恢复并按 PyPI 完整 SHA-256 核对了 11 个 wheel，其中 9 个发行归档保存在 `.cache/wheels/robotwin/pypi/`，另外 2 个直接复用已有文件。这些包供本机原生安装使用，软件 CI 的缓存范围见上表。[PyPI 发行文件](https://pypi.org/project/torch/2.7.1/#files)

## 数据根

当前默认实例为 `.local-data/platform/`，可通过 `SIM_PLATFORM_DATA` 指定独立目录。
数据根及其上级路径不能经过符号链接（资源字节存储绑定目录身份，服务会拒绝启动）；需要放到其他磁盘时
直接指定真实路径或使用挂载点。
SQLite、设置、运行、资源、生成数据和当前验收索引归该实例所有；不要把正式实例用于软件测试。
共享官方源位于 `.local-data/source-replay/`，运行 HOME 位于 `.local-data/runtime-home/`，
重建输入位于 `.local-data/model-bindings/`。后者即使文件名含 `before-retest`，仍可能被设置引用。
不要仅凭名字含 backup、old 或日期判定可删除。

worktree 只隔离 Git 文件，不携带环境、模型或数据库。不同数据根的计算锁互不协调，
并行原生验收仍需协调设备；不能通过切换数据根绕过运行中的资源占用。
冻结验证数组在完整摘要相同后可只读共享；运行输入、输出和发布区仍须保持隔离，不能借用可写共享副本。

## 测试产物与临时备份

1. 修改前根据实际风险准备恢复手段。已提交的源码和文档由 Git 保存，不重复复制整树；
   迁移不可从 Git 恢复的数据时，仅备份会被修改的必要内容。
2. 完成该改动所需的测试和结果检查后，删除无后续依赖的备份、临时输出、重复下载及失效字节码。
   普通修改不要求为清理备份额外运行完整原生长测；数据迁移至少核对目标内容和实际读取。
3. 清理前确认任务退出、无运行或配置引用，保存精简结果和逐文件清单。
   重复文件先核对保留副本摘要；失败复现输入和仍被当前资格引用的数据保留到问题解决。
4. 官方原始数据、模型、运行资产、固定源码及 Python 安装材料默认保留。
   唯一源文件先转入正式数据目录，不能因处于缓存中就删除。
5. 大型历史轨迹退役后，不再声称旧报告路径可读回。无程序或测试依赖的旧报告可直接从工作树删除，
   通过 Git 追溯；不累积多份备份账本来备份旧账本。

`.local-data/maintenance/` 只存尚有用途的维护材料；完成后保留一份小型结果/清单即可。
清理结束报告 `.cache/`、`.local-data/`、`.runtimes/` 的主要结构与占用，默认不展开 `.models/`。
当前 `apps/web/dist/`、活动进程的 HOME 和安装缓存不能当作普通测试残留删除。
