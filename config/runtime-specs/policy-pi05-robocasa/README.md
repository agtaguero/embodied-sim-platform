# RoboCasa 原生 Pi05 固定材料

本目录仅锁定官方推理权重和官方 OpenPI fork 源码，不增加算法，不安装依赖，
不修改既有 `policy-pi05`、`openpi-source` 或 LIBERO 权重。安装完成仍是
`installed_not_validated`，不会写模型注册表或授予 READY。

- 权重：`robocasa/robocasa365_checkpoints`，revision
  `c484448aba1a9b60a04c9b0ca117241518ea69f3`，子目录
  `pi05_pretrain_human300/multitask_learning/75000`。
  [checkpoint.json](checkpoint.json) 精确允许 20 个文件，共 12,440,863,932 字节。
  LFS 文件验证 SHA256，普通 Git 文件验证 `SHA1("blob <size>\\0" + bytes)`；
  不下载 `train_state` 或仓库内其他 checkpoint。
- 源码：[官方 fork](https://github.com/robocasa-benchmark/openpi/tree/5a6beda9ff99da30b4e1b59320f6a32971d7c397)，
  [source.json](source.json) 锁定归档 442,088 字节、SHA256 及全部 150 个普通文件的大小/SHA256。
  `content_sha256` 是按路径排序的 `files` 数组用 JSON
  `sort_keys=True, separators=(",", ":")` 编码后的 SHA256。
  归档不包含 Git 历史、子模块内容或外部资产，不能视作完整训练环境。

入口默认只打印计划，无网络及文件写入。`--project-root` 必须指向规范绝对路径，
用于放置运行材料；规格始终来自入口脚本所在源码树，CLI 不允许替换仓库、revision、
URL 或文件清单。下面从工程根目录执行；worktree 复用主工程运行材料时，传入主工程路径：

```bash
python3 scripts/setup/setup_robocasa_pi05.py --project-root /home/byd/Projects/sim-platform
python3 scripts/setup/setup_robocasa_pi05.py --project-root /home/byd/Projects/sim-platform \
  --execute --max-seconds 3600
# 从已完成的共享缓存离线校验并安装：
python3 scripts/setup/setup_robocasa_pi05.py --project-root /home/byd/Projects/sim-platform \
  --execute --offline --max-seconds 3600
# 只准备缓存：增加 --download-only
```

位置：

| 内容 | 相对 project-root 路径 |
| --- | --- |
| 共享下载缓存与恢复状态 | `.cache/downloads/robocasa-pi05/` |
| 独立模型安装 | `.models/robocasa-pi05-native/` |
| 独立 fork 源码 | `.runtimes/openpi-robocasa-source/` |

运行使用非阻塞 cache 锁，单次总时限默认 3600 秒（最多 86400 秒），单网络请求
超时最多 30 秒。中断保留已验证缓存、`.part` 和 `.part.json`。重复运行只接受
同一 URL、大小、摘要和强 ETag 的断点，服务器须返回精确 HTTP 206 Content-Range；
所有完成文件仍必须经过完整摘要校验后才发布。发现损坏缓存、ETag 变化或恢复身份
不匹配会停止，不能用文件长度冒充完整下载。保留失败材料用于人工检查，不自动
覆盖或删除疑似损坏的已有文件。

下载完毕先检查所有材料，再复制到目标父目录下唯一 staging，复验后用 Linux
`renameat2(RENAME_NOREPLACE)` 原子发布每个安装目录。禁止符号链接、硬链接及
archive 路径穿越/特殊文件；现有安装只能逐文件复验并复用，不能覆盖。
私有失败 staging 会清理，公共下载缓存保留。模型和源码分别原子发布；若第二项
失败，第一项保留，重跑可继续。空间预检为缓存、独立安装副本和 512 MiB 余量预留。

`installation.json` 是安装证据，不是执行验收：模型清单包含 repo、revision、prefix
及全部文件的 `path/size/digest_type/digest`；源码清单包含 revision、归档摘要和源码
内容摘要；两者均明确 `model_ready: false`。后续需按独立 RoboCasa binding 验证模型
加载、前向和原生闭环。复用已有 tokenizer 或 runtime 时，须另行校验对应执行身份。

合成 CPU 测试：

```bash
.venv/bin/python -m pytest -q tests/test_robocasa_pi05_setup.py
```
