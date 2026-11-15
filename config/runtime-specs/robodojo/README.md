# RoboDojo 资产与匹配权重

本目录固定资产、源码和匹配权重的安装输入。下载和安装完成不表示已取得原生资格；
当前边界见[RoboDojo](../../../docs/benchmarks/robodojo.md)及[工程状态](../../../docs/status.md)。

`asset-source.json` 固定官方数据仓库 revision、组件范围、文件数、总大小和清单摘要。
下载器复用已存在的完整文件并验证内容，只对缺失文件联网；失败的分段/顺序断点保留。
检查点仅获取推理所需18文件，不包含训练状态。源码、环境和资产各自独立。

```bash
source scripts/lib/runtime_paths.sh
sim_platform_runtime_environment "$PWD"
.venv/bin/python scripts/setup/setup_robodojo_assets.py pi05-seed0 \
  --destination .models/robodojo-pi05-seed0/63fcc045f2e974902eb7800d29de48004cf86016 \
  --transport aria2 --workers 2
```

`--verify-only` 禁止下载；已有 `<component>.inventory.json` 会按固定摘要复用，无需
重新请求远端目录。`assets-stack-bowls-seed0` 仅是首例资产起点，不能替代完整 `assets`
组件或实际 USD 加载检查。完成后发布 installation 清单仍明确标记模型推理、原生
执行未验证。不要在另一个下载进程运行时检查、移动或删除其临时文件。

资产下载后还需完成原生机器人配置初始化。锁定版本的
`utils/update_embodiment_config_path.py` 将机器人 `*_tmp.yml` 中的资产根路径
替换后生成同目录 `.yml`。平台遵循同一替换规则，只处理已验证清单中的模板，
不修改模板或覆盖不一致的已有配置；预检会核对派生内容并纳入执行身份。
已下载最小组件可完全离线补齐：

```bash
.venv/bin/python scripts/setup/setup_robodojo_assets.py assets-stack-bowls-seed0 \
  --destination .runtimes/assets/robodojo/63fcc045f2e974902eb7800d29de48004cf86016 \
  --verify-only --initialize-native
```

完整资产使用同一选项、组件名改为 `assets`。目录再次迁移后如派生配置指向旧根路径，
先按迁移恢复安排保存旧派生文件，再重新初始化；工具不会默默重写已有配置。

原生录像还要求 `ffmpeg` 命令。复用本环境已安装的 imageio_ffmpeg 静态二进制，
校验固定摘要并创建同环境的相对入口；没有下载或其他环境依赖：

```bash
.venv/bin/python -m local_platform.robodojo.runtime_tools --project-root "$PWD" --initialize
```

省略 `--initialize` 仅检查。缺失二进制、摘要变化或入口指向其他位置都会拒绝，
不以系统 PATH 中偶然可用的编码器替代；工具路径和内容摘要纳入冻结执行身份。

默认 HTTPS 传输使用 Python 标准库。`--transport aria2` 能复用原先的分段控制文件，
但要求 PATH 中存在 aria2。本机没有可用程序或缓存包，因此从 Ubuntu 软件包索引
下载约1.6 MB固定工具及缺失依赖，仅解包到 `.runtimes/tools/aria2/1.37.0-debian-1build3/`，
没有安装系统包或修改任何虚拟环境。入口在 `.runtimes/tools/bin/aria2c`，仅该进程
设置自己的库路径。包版本和 SHA256 见 `download-tool.json`；原始 deb 保留于
`.cache/downloads/tools/aria2-1.37.0/`，后续优先离线复用。该工具构建适用于本机
Ubuntu 24.04 x86_64；不同系统需另行匹配，不能把系统动态库打包为 Python 环境依赖。
