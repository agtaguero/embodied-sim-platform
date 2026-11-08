# 验收脚本

`validate_*.py` 执行本地 HTTP、原生 Benchmark、模型或媒体验收。
通过对应 Python 环境运行，先使用 `--help` 查看参数；实际执行可能提交运行、调用 GPU 并写入验收产物。

例如：`.venv/bin/python scripts/validation/validate_media_http.py --help`。
新版模型评测从前端固定方案创建，旧跨基准快速试跑脚本已退役。
使用 `scripts/validation/` 下的真实脚本。显式提供的相对输出路径仍相对于调用目录；
`validate_media_http.py` 的默认输出位于项目的 `validation-local/media-http/`。
