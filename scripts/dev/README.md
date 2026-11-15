# 开发生成工具

- `generate_rpc.py`：从 `contracts/` 读取协议，使用固定的 Protobuf 构建环境生成代码并更新 `local_platform/rpc/`。
- `create_vla_fixture.py`：通过原生 LIBERO 生成真实观测验证样本，会写入 `.local-data/vla-fixtures/`。

这两个脚本执行即进行生成，不支持 `--help`，不要用执行方式作无副作用检查。
直接使用 `scripts/dev/generate_rpc.py` 和 `scripts/dev/create_vla_fixture.py`。

`migrate_runtime_storage.py` 用于本机存储目录迁移，默认只读预览，支持 `--help`。它保留环境、源码和构建缓存，按固定迁移表移动资产与安装包并验证文件 inode。只有停止平台任务及安装进程后才使用 `--apply`，详见[目录约定](../../docs/project-layout.md)。

`static_checks.sh` 是只读的快速检查入口：用 `.venv/bin/ruff` 按根目录 `ruff.toml` 执行致命错误类检查（语法错误、无效比较、未定义名称），再运行 `check_doc_links.py` 检查全部已跟踪 Markdown 的相对链接和标题锚点。它不运行 pytest、前端构建或原生环境。`ruff` 固定在 `config/requirements/local.lock.txt` 中，由 `scripts/setup/setup_local.sh` 安装；不要对已有源码执行 `ruff format` 或 `--fix`，受身份约束的文件字节变化会使冻结计划失效。

`check_doc_links.py` 支持 `--help`，可传入具体文件只检查部分文档；无参数时检查 `git ls-files` 列出的全部 `*.md`。
