# 接口协议

当前策略 RPC 使用 `policy.proto`、`policy_v2.proto`，两者均参与[模型源码身份](../local_platform/vla/source_identity.py)。
`simulation.proto` 和对应的生成模块保留为仿真协议定义。本仓库未注册该 RPC 服务，不能据此推断集群已提供仿真接口。
当前 HTTP 接口由 FastAPI 路由定义，可通过运行中平台的 `/docs` 和 `/openapi.json` 查看。

生成的 Python RPC 模块位于 `local_platform/rpc/`。从工程根目录使用固定环境执行：

```bash
.runtimes/envs/protobuf-build/bin/python scripts/dev/generate_rpc.py
```

后端代码或协议身份变化时，模型须正式重新验证；不能改写历史
manifest 绕过校验。
