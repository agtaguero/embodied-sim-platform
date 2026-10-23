# 项目配置

- `requirements/local.in`：控制面 Python 依赖声明。
- `requirements/local.lock.txt`：控制面安装时使用的固定版本。
- `runtime-specs/`：各仿真基准与模型的任务清单、版本、依赖、安装辅助程序和协议元数据。

这里保存可版本控制的配置，不放已安装环境、模型权重或运行结果。项目根目录的旧配置入口已撤销；从工程根执行命令时使用 `config/runtime-specs/`、`config/requirements/local.in` 和 `config/requirements/local.lock.txt`。

运行清单中固定的 revision、摘要和任务 ID 属于执行身份，目录整理不修改这些内容。`runtime-specs/isaaclab` 和 `isaacsim62` 保留历史支持材料，不代表当前活动目录。
