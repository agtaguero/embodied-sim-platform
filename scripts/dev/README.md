# 开发与维护工具

- `generate_rpc.py`：从 contracts 生成 RPC 代码；使用固定 protobuf-build 环境。
- `create_vla_fixture.py`：通过原生 LIBERO 创建真实观测验证输入，会写入本地数据。
- `static_checks.sh`：运行致命 Python lint、Markdown 链接和验收 JSON 检查。
- `check_doc_links.py`、`index_validation.py`：可分别运行的只读文档检查。
- `isolate_runtime_environments.py`、`compact_uv_cache.py`：当前安装链路使用的环境隔离和缓存去重。
- `audit_data_retention.py`、`prune_validation_files.py`：检查数据依赖，按明确清单清理验证产物。
- `manage_release_images.py` 按角色列出镜像、Dockerfile、现役和回退版本，并在发布时退役历史构建。构建与引用收集命令见[镜像发布与退役](../../docs/guides/release-images.md)。
- `run_generation_campaign.py`：提交数据生产计划。

前两个脚本执行即开始生成，不支持无副作用的 `--help` 检查。
其他工具先阅读参数，涉及删除或迁移时核对预览、引用和任务状态。
已完成的一次性存储/目录/绑定迁移脚本从当前工作树删除，历史实现可从 Git 查询。
维护完成后按[清理规则](../../docs/project-layout.md)删除失去用途的备份。
