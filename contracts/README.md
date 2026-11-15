# 接口协议

当前目录保存 `policy.proto`、`policy_v2.proto`（策略 RPC）和 `simulation.proto`（仿真 RPC）。
当前 HTTP 接口由 FastAPI 路由定义，可通过运行中平台的 `/docs` 和 `/openapi.json` 查看。

生成的 Python RPC 模块位于 `local_platform/rpc/`。从工程根目录使用固定环境执行：

```bash
.runtimes/envs/protobuf-build/bin/python scripts/dev/generate_rpc.py
```

本次整理不重生成协议。后端代码或协议身份变化时，模型须正式重新验证；不能改写历史
manifest 绕过校验。

## 历史合同恢复

0.6.1 HTTP OpenAPI、31 份 JSON Schema、状态机和两份 `.desc` 已于 2026-11-13
从当前工作树移除。35 个文件均与检查点 `checkpoint/2026-11-01-before-residue-cleanup`
中的副本逐字节一致；它们不描述当前 HTTP API，也没有当前运行调用方。
历史生成器位于该检查点的 `archive/embodied_platform_v0_6_1/tools/export_contracts.py`。
需要重现时，按[历史工程恢复说明](../docs/records/2026-11/project-layout-history.md#历史参考工程退役)，将该版本的
`archive` 和 `contracts` 一并导出到独立目录。当前 RPC 生成器不生成旧 HTTP/Schema 合同。
