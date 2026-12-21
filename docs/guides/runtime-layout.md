# 运行环境与安装

固定目录为 `.runtimes/envs/`（虚拟环境）、`sources/`（上游源码）、`assets/`（资产）、
`python/`（基础解释器）、`overlays/`（补充包）、`tools/`（安装和运行工具）。
模型位于 `.models/`，临时下载位于 `.cache/`，数据根见[工程目录](../project-layout.md)。
旧平铺运行路径和已完成迁移的恢复工具不再作为安装入口。

Python 位置由 `local_platform/runtime_paths.py` 统一生成，shell 使用
`scripts/lib/runtime_paths.sh`。版本、来源和依赖锁以[配置目录](../../config/README.md)为准。

## 安装入口

```bash
./scripts/setup/setup_local.sh --profile full
# 单独安装一项及其依赖
./scripts/setup/setup_local.sh --only maniskill
```

可选阶段、宿主要求和本机绑定提案见[安装指南](../../scripts/setup/README.md)。
安装按照固定版本下载所需材料，结束后清除项目缓存。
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

## 切换前的使用方清单

在项目目录用标准库 Python 读取现有安装和两份发布槽。可用 `--installation` 指向旧安装根，用
`--inventory` 指定已验证的发布清单副本。省略后者时只比较仓库示例，不连接服务。输出可能含本机自定义目录名称，留在本地。

```bash
python3 -E -s -S -B scripts/dev/review_runtime_consumers.py
```

[使用方检查](../../scripts/dev/review_runtime_consumers.py)只枚举 `.venv` 及 `.runtimes` 下的 envs、python、tools、overlays。
`units` 中的 `targets` 是要逐项验证的替代角色，`outside_current` 表示当前槽没有这个角色。
解释器按最终文件归组，保留版本别名。工具、参考评测及历史安装材料另列。
`generation-mujoco` 默认使用 `.venv`，也可按[独立采集说明](../../config/runtime-specs/capture-mujoco/README.md)
配置 `envs/capture-mujoco`。两个位置都要核对 `worker-mujoco`，只在回退槽出现时仍要保留相应恢复材料。
`unclassified`、`unresolved`、`unmapped_roles` 分别列出未知环境或工具、无法归属的链接等条目、缺少对应关系的发布角色。
脚本不打开虚拟环境内的软件包或凭据，不遍历模型、源码与资产，也不判断物理可回收空间。

本表反映仓库约定的默认使用方。切换前另核站点覆盖配置、进程、历史运行入口以及恢复点引用。
即使清单没有未知项，也要按[工作站交付方案](../design/local-workstation-k3s.md#里程碑和依赖关系)验证独立复建、
原生读回和可回退性。没有清理操作，也不授予退役资格。
