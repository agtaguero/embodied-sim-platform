# 开发生成工具

- `generate_rpc.py`：使用固定的 Protobuf 构建环境生成协议代码，会更新 `local_platform/rpc/`。
- `create_vla_fixture.py`：通过原生 LIBERO 生成真实观测验证样本，会写入 `.local-data/vla-fixtures/`。

这两个脚本执行即进行生成，不支持 `--help`，不要用执行方式作无副作用检查。
原 `scripts/generate_rpc.py` 和 `scripts/create_vla_fixture.py` 路径保留为相对软链接。
