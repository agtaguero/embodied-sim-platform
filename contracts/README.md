# 接口协议

这里集中保存原有协议文件，目录整理没有重生成或改变协议内容。

- `policy.proto`、`policy_v2.proto`：策略 RPC。
- `simulation.proto`：仿真 RPC。
- `schemas/`、`control-plane.openapi.yaml`、`state_machines.yaml` 和 `.desc`：历史合同、模式与描述文件；不等同于当前本地 `/api` 接口的完整定义。

当前生成的 Python RPC 模块保留在 `local_platform/rpc/`。从工程根目录使用固定的 `.runtimes/protobuf-build/bin/python scripts/dev/generate_rpc.py` 生成。

当前平台和历史工具均直接引用本目录，不再保留历史工程内的协议软链接。后端代码或协议路径身份变化后，模型须正式重新验证；不改写历史模型 manifest 来绕过校验。
