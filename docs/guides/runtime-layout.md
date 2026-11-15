# 运行环境与安装

固定目录为 `.runtimes/envs/`（虚拟环境）、`sources/`（上游源码）、`assets/`（资产）、
`python/`（基础解释器）、`overlays/`（补充包）、`tools/`（安装和运行工具）。
模型位于 `.models/`，安装材料位于 `.cache/`，数据根见[工程目录](../project-layout.md)。
旧平铺运行路径和已完成迁移的恢复工具不再作为安装入口。

Python 位置由 `local_platform/runtime_paths.py` 统一生成，shell 使用
`scripts/lib/runtime_paths.sh`。版本、来源和依赖锁以[配置目录](../../config/README.md)为准。

## 安装入口

```bash
./scripts/setup/setup_benchmarks.sh all
# 或单独安装已登记基准：
./scripts/setup/setup_benchmarks.sh libero
./scripts/setup/setup_benchmarks.sh maniskill
```

其他专用安装脚本位于 `scripts/setup/`；先阅读对应脚本和配置，不能假定所有脚本支持 `--help`。
使用项目缓存及固定版本，缺包时再访问明确来源；保留有效 Python 安装材料。
设置页可绑定已登记环境的解释器/源码路径，运行请求不能提交任意命令或模块。
LeRobot 使用[独立 CPU 导出环境](../lerobot-export.md)。

## 环境独立性

- 每个环境使用自己的 `site-packages`，不通过 `.pth`、`PYTHONPATH`、editable 包或链接借用兄弟环境。
- 允许共享登记的基础 Python、固定源码和只读资产；变化后重新验证受影响身份。
- 可写环境文件保持独立，复制或写时复制可以，hardlink 不能作为写隔离。
- overlay 的版本和内容必须明确，不能混合两个同名包版本来凑依赖。
- OFT 权重转换在 `envs/oft-converter` 中执行，不借用推理或 IsaacLab 环境。

第三方源码的 `.git`、测试和文档可能参与来源核验，不属于本工程可随意清理的历史资料。
环境、源文件和安装材料的去重必须核对完整内容；正在安装或运行时不迁移它们。
当前安装使用的隔离与缓存工具仍保留，已经完成的一次性目录搬迁脚本不再维护。
