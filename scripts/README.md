# 项目脚本

- `run_local.sh`：启动本地工作台。
- `setup/`：平台、Benchmark、模型和协议构建环境的安装脚本。
- `validation/`：通过本地 API 或原生子进程执行验收。
- `dev/`：协议代码生成、验证输入样本生成等开发工具。
- `QA/`：仍被使用的策略对照帮助模块及固定协议诊断工具。
- `lib/`：脚本共用的项目路径定位函数。

直接使用分类目录中的真实入口，例如 `scripts/setup/setup_local.sh`、
`scripts/validation/validate_benchmark_tasks.py` 和 `scripts/dev/generate_rpc.py`。
项目根目录由脚本实际位置向上查找，不依赖当前工作目录。
CLI 显式指定的相对输入、输出路径仍相对于调用时的工作目录。

安装、验收和生成脚本会执行实际工作；只有明确支持 `--help` 的脚本才适合用该参数查看帮助。
