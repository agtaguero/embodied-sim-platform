# 开发生成工具

- `generate_rpc.py`：从 `contracts/` 读取协议，使用固定的 Protobuf 构建环境生成代码并更新 `local_platform/rpc/`。
- `create_vla_fixture.py`：通过原生 LIBERO 生成真实观测验证样本，会写入 `.local-data/vla-fixtures/`。

这两个脚本执行即进行生成，不支持 `--help`，不要用执行方式作无副作用检查。
直接使用 `scripts/dev/generate_rpc.py` 和 `scripts/dev/create_vla_fixture.py`。

`migrate_runtime_storage.py` 用于本机存储目录迁移，默认只读预览，支持 `--help`。它保留环境、源码和构建缓存，按固定迁移表移动资产与安装包并验证文件 inode。只有停止平台任务及安装进程后才使用 `--apply`，详见[目录约定](../../docs/project-layout.md)。
