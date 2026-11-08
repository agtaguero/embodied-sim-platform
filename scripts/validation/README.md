# 验收脚本

`validate_*.py` 执行本地 HTTP、原生 Benchmark、模型或媒体验收。
通过对应 Python 环境运行，先使用 `--help` 查看参数；实际执行可能提交运行、调用 GPU 并写入验收产物。

例如：`.venv/bin/python scripts/validation/validate_media_http.py --help`。
新版模型评测从前端固定方案创建，旧跨基准快速试跑脚本已退役。
使用 `scripts/validation/` 下的真实脚本。显式提供的相对输出路径仍相对于调用目录；
`validate_media_http.py` 的默认输出位于项目的 `validation-local/media-http/`。

`validate_robodojo_policy_transport.py` 用已有固定 Pi05 权重比较原生直接调用与
原生 WebSocket 调用。先检查 GPU 空闲，再从工程根目录加载
`scripts/lib/runtime_paths.sh` 的 `sim_platform_runtime_environment "$PWD"`，运行：

```bash
.venv/bin/python scripts/validation/validate_robodojo_policy_transport.py \
  --project-root "$PWD" --gpu 0 --output .local-data/validation/robodojo-policy-transport-new
```

输出目录必须不存在。两个独立策略子进程依次运行，各限时 900 秒；输入为合成 fixture，
不授予任务执行资格。任何跨进程数值差异都会记录并失败，不自动容忍误差；
排查时可用独立环境的 `--mode direct --output <新JSON路径>` 复测直接路径。
`--mode wire` 在 CPU 检查同一 fixture 经原生编码/解码及模型输入编码后逐值一致，
不加载权重，不代替 GPU 推理对照。
当前真实结果及限制见 [RoboDojo 接入记录](../../docs/robodojo-native-readiness.md)。
