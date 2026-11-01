# 接口协议

这里集中保存原有协议文件，目录整理没有重生成或改变协议内容。

- `policy.proto`、`policy_v2.proto`：策略 RPC。
- `simulation.proto`：仿真 RPC。
- `schemas/`、`control-plane.openapi.yaml`、`state_machines.yaml` 和 `.desc`：历史合同、模式与描述文件；不等同于当前本地 `/api` 接口的完整定义。

当前生成的 Python RPC 模块保留在 `local_platform/rpc/`。从工程根目录使用固定的 `.runtimes/protobuf-build/bin/python scripts/dev/generate_rpc.py` 生成。

当前平台直接引用本目录，不再保留历史工程内的协议软链接。后端代码或协议路径身份变化后，模型须正式重新验证；不改写历史模型 manifest 来绕过校验。

0.6.1 合同工具已于 2026-11-01 随 `archive/` 从工作树退役。`schemas/` 与 `control-plane.openapi.yaml` 继续保存冻结的历史描述；它们的原生成器是检查点 `checkpoint/2026-11-01-before-residue-cleanup` 中的 `archive/embodied_platform_v0_6_1/tools/export_contracts.py`，依赖同一历史工程的 `embodied_contracts` 与 `embodied_mock`。需要重现旧合同导出时，按[历史工程恢复说明](../docs/project-layout.md#历史参考工程退役)将历史工程和根 `contracts/` 一并导出到独立目录，再按该版本说明准备工具环境。上述当前 RPC 生成命令不依赖历史工程，也不会生成旧 HTTP OpenAPI 或 JSON Schema。
