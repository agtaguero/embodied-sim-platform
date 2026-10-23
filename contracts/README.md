# 接口协议

这里集中保存原有协议文件，目录整理没有重生成或改变协议内容。

- `policy.proto`、`policy_v2.proto`：策略 RPC。
- `simulation.proto`：仿真 RPC。
- `schemas/`、`control-plane.openapi.yaml`、`state_machines.yaml` 和 `.desc`：历史合同、模式与描述文件；不等同于当前本地 `/api` 接口的完整定义。

当前生成的 Python RPC 模块保留在 `local_platform/rpc/`。使用固定的 `.runtimes/protobuf-build/bin/python scripts/dev/generate_rpc.py` 生成；旧 `scripts/generate_rpc.py` 入口仍有效。

历史工程的 `contracts/` 是到本目录的相对符号链接，保持原合同测试和模型身份路径兼容。
