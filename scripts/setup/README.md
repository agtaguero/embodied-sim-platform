# 安装与环境准备

`setup_local.sh` 安装控制面依赖并构建前端，`setup_benchmarks.sh` 分发各 Benchmark 的安装。
其余 `setup_*.sh` 分别准备原生环境、模型或协议生成环境。安装目标、版本和参数保持不变。

例如：从项目根执行 `./scripts/setup/setup_local.sh`；原命令 `./scripts/setup_local.sh` 仍有效。
这些脚本可能安装依赖、下载源码或资产，不要将无参数执行当作检查。
