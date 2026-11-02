# RoboCasa 原生 Pi05 固定材料

本目录锁定官方推理权重、官方 OpenPI fork 源码和独立运行环境的补充依赖。
材料安装入口不增加算法或安装运行依赖，不修改既有 `policy-pi05`、`openpi-source`
或 LIBERO 权重。独立环境配方见下文。材料安装完成仍是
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

## 独立推理环境的补充依赖

固定 fork 的 `models_pytorch/gemma_pytorch.py` 在导入阶段使用 `pytest`，即使本次
运行 JAX 推理也需要该包。初次真实准入因基础环境缺包而停止，没有授予 READY。
[runtime-extra.lock](runtime-extra.lock) 固定官方 `uv.lock` 对应的 pytest 8.3.5、
iniconfig 2.1.0、pluggy 1.6.0、packaging 25.0 及 wheel SHA256；Python 3.11/Linux
不需要额外安装 colorama、exceptiongroup 或 tomli。绑定冻结会在加载模型前检查
这些版本。不要用假模块、修改官方源码或升级现有 `policy-pi05` 环境绕过检查。

现有基础环境满足其余已冻结版本时，可创建独立的 `policy-pi05-robocasa` venv，
只在新目录安装这四个小包，并通过普通 `.pth` 路径行读取基础包。下面从运行材料
所在主工程执行，`wheel_dir` 指向已有离线 wheel 目录；四个包必须匹配锁中摘要。

```bash
set -eu
project_root=$(pwd -P)
base_runtime="$project_root/.runtimes/policy-pi05"
rc_runtime="$project_root/.runtimes/policy-pi05-robocasa"
wheel_dir=/absolute/path/to/offline-wheels
test ! -e "$rc_runtime"
PYTHONDONTWRITEBYTECODE=1 "$base_runtime/bin/python" -m venv --without-pip "$rc_runtime"
base_site=$("$base_runtime/bin/python" -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
rc_site=$("$rc_runtime/bin/python" -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
uv pip install --python "$rc_runtime/bin/python" --target "$rc_site" \
  --offline --no-index --no-deps --require-hashes --link-mode copy \
  --find-links "$wheel_dir" \
  -r "$project_root/config/runtime-specs/policy-pi05-robocasa/runtime-extra.lock"
"$rc_runtime/bin/python" -I -c \
  'from pathlib import Path; import sys; Path(sys.argv[1], "robocasa-base.pth").write_text(sys.argv[2] + "\n")' \
  "$rc_site" "$base_site"
```

只写一行基础包目录，不调用 `site.addsitedir()` 重放基础环境的旧 OpenPI editable
路径或启动钩子。独立 worker 会优先加入并核对固定 RoboCasa fork 的模块来源。
本机这次复用了现存 wheel 缓存中的普通 Python 包，没有重开 RoboDojo 安装或
原生任务；共核对 416 个文件，包括基础环境元数据、路径配置及既有 π0.5 manifest，
字节均保持不变。
新解释器需要重新冻结 binding 并正式准入，不能使用失败记录的旧 binding。

资格快照包含两个解释器的 `pyvenv.cfg` 和参与包发现的 `.pth`；修改或新增路径
配置会使当前资格失效，同时保留历史 READY。该方式是写入隔离，不提供操作系统
层面的只读保证；基础环境仍须作为共同依赖维护。容器不能只打包这个 venv：应在
镜像内固定基础环境、同一 CPython 和上述补充包，或构建独立完整环境；挂载路径
改变后重新冻结和验证。模型、固定源码与基础包只读，业务输出和 JIT 缓存另行挂载。
