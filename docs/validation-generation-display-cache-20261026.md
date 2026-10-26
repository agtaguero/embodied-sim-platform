# 配方历史展示缓存

本改动接续 `9871135` 的页面性能修复；全量配方检查会重新读取已安装官方示范、
解析数据索引并核对资产。当前 24 个 LIBERO 来源的声明 HDF5 大小合计
21,007,701,634 字节。完整检查仍可能需要约两分钟；本改动减少服务重启后的展示等待。

成功检查后，仅把公开配方字段和覆盖计数保存到数据根目录的
`catalog-display/last-success.json`，单份记录上限 4 MiB。服务再次启动时，可立即显示同一
配置、运行根、数据根及代码／准入证据摘要绑定的历史结果，并后台刷新。页面标明
上次检查时间及历史状态；首次安装、缓存损坏或绑定改变时，仍等待完整检查。

缓存通过目录文件描述符拒绝符号链接及特殊文件，用独占临时文件和原子替换写入。
配置无效或变化时旧刷新不得回写，关闭后不再发布；读写失败时不影响严格执行路径。
缓存校验和用于发现损坏，不是执行授权或来源认证。

展示服务仅继承并覆盖原生成服务的展示与关闭方法；完整 `catalog`、计划冻结、
提交与工作进程仍走原严格逻辑。实现放在 `local_platform/generation_display.py`，
没有改 `generation/` 或原生 runner；19 个 provider 与全局 worker 摘要逐一保持。

## 开发验证

证据目录（被忽略）：`.local-data/validation/generation-persistent-display-20261026-v1/`。

- 72 项相关 pytest 通过（session 51539，实际 exit 0）。覆盖跨实例历史读取、
  单个后台刷新、配置及 epoch 竞态、关闭、损坏／超限缓存、链接和 FIFO 拒绝、
  严格计划及提交不信任展示。
- 前端原 30 项及新增 3 项行为测试通过，构建通过；失败的初版嵌套组件文字断言
  保留，后改为检查实际组件属性，没有改产品准入行为。
- 已保存的 273 项实际目录公开投影及磁盘往返通过：紧凑 UTF-8 JSON 为 210,733 字节。
  本次小型仓库绑定摘要读取约 40 ms；这不是全量原生或官方数据校验的耗时。
- 未执行原生任务、下载或完整目录扫描；主线完整回归、现场部署及清理另行记录。

| 记录 | SHA-256 |
| --- | --- |
| `frozen-files-v1.json` | `5d038b8d9925dd8658b4faa8d093f13c76977d514eddcb7ef59660f7f5fdd59d` |
| `unit-pytest-v3-exit.json` | `03ce9fc0f1ba5ba9ab6fab084df3564b9c5600cce6e6b12772cd9ddb77f952e6` |
| `projection-and-identity-readback-v1.json` | `7ceb754a0ae11713ae438f38068e599420202812d4e76e7d1e71d4cba054d97d` |
| `projection-and-identity-readback-v2.json`（紧凑编码与最终五个源码摘要） | `a8496f609593f65401c8edcd22eb7fea4fb88bba0cf00b593ebcf0ca421444d1` |

独立代码审查无实质阻断：`independent-persistent-display-review-v1.json`，SHA
`b4e8885fca23c35618428cedefe7a0fe987b9383f2e409547cecc5dc0930e1df`。
4 MiB 不是目录终身配额；写入时还有临时文件，异常进程退出遗留文件尚无跨重启自动清理。

## 主线、现场与清理收尾（2026-10-27，北京时间）

以 `c4af58c` 为基点重新核对全部差异，五个冻结源码摘要保持；完整回归实际 session
96836 / exit 0，**1555 passed、2 warnings、0 skip，89.50 秒**。`c6ed613` 已快进
合入 `main`；主线 72 项相关检查、33 项前端行为测试与构建再次通过（session 60910 / exit 0）。
全局生成 worker 仍为 `640519c145b8ad01daa92b4b9cffe6a9c199a9553d9e709c2a51898dd627e1fb`，
19 个 provider、三个固定模型代码及评测 runner 摘要保持；没有用展示缓存替代原生验收。

本机 API 已部署，实际 session 99678 / exit 0。首次概览约 67 ms，生成作业约
1.36 ms，数据集约 1.80 ms；7 个作业、7 个数据集、全部数据库逻辑行和作业 JSON
逐值保持。独立 LIBERO wave7 的进程与 138 个冻结文件保持，未中断该任务。
41 秒、每 2 秒一次的直接子进程采样未观察到 `runtime_status`；这是采样结论，
不是所有时间、所有后代或 GPU 占用的保证。

从首次被测后台 GET 至检查完成时间约 145.5 秒；10 秒间隔轮询在约 151.6 秒看到完成。
保存了 273 项／121 可用配方，磁盘封装为 210,989 字节。另一个全新 Python 进程使用
真实绑定和磁盘缓存，**54.08 ms** 返回相同 273 项，明确 `cached/stale=true`；
该读回的后台 loader 被阻塞并在关闭后释放，未另跑全量扫描，也没有再次重启 API。
因此 54 ms 是跨进程历史展示读取时间，不是完整检查或整页加载时间。
浏览器已确认首次检查期间 7 个作业先显示，后台刷新时保留配方和列表、显示上次检查
时间；未提交作业或显式深查。截图保存于证据目录的 `live-generations-ui-v1.jpg`。

| 现场及最终证据 | SHA-256 |
| --- | --- |
| `full-pytest-v1.log` | `46d074333922f9738fa5a2c5f20ac3790d71d96e0caaa8a40499aa8ed4d78770` |
| `live-restart-verification-v1.json` | `012196f130d9fd31b651f8731bad57df243925e0155df39ffc20d5c0804ed67f` |
| `independent-live-success-peer-v1.json` | `73bade591ca4bd09435d64ecca693af9092902bee32ee1ddafb6922301b121ac` |
| `live-persistent-catalog-v1.json` | `f27bce8704e1f4ae787bbc5aa08ac3f9f00a82cb82aac9b5c998d1b3cd97cbcf` |
| `cold-cache-read-v1.json` | `720d5104360014220b3baa781ae469d9bca04483f33e58fbe8f7c563d61cc995` |
| `root-terminal-and-browser-closeout-v1.json` | `face02240fdbe2aa0e7f7558414ef8d42522dae23353a18d6fd8a08e8d5fc8c0` |
| `all-test-cleanups-closeout-v1.json` | `b3142fb65bce81649d34d277bebc27cb709ec7b30e04318f549d36fa949bef2b` |
| `independent-worktree-retirement-v1.json` | `e2be8097cab0ead60b0d091315481a3625862bbef673b261b1b9ddca68d49e1d` |

三组测试清理均实际 exit 0，清除 4170 普通文件、789 链接、8 FIFO 和 6086 目录，
最终普通硬链接删除统计为 96,862,208 allocated 字节；42 份证据及原 fixture 摘要保持。
工作树另清理 6 个普通文件（557,056 allocated 字节）、4 个依赖链接及 10 个目录；
两个空数据库有精确备份，构建与主线副本一致，依赖目标保持。独立复核后已正常删除
`codex/runtime-display-snapshot` 与工作树，没有强删或远程推送。
这些数值不等同于文件系统空闲空间净增量。首个 post 清理预检正确拒绝活动服务日志的
变化，失败记录保留；后续清单只绑定已结束的证据，服务日志未清理。

部署使用的一次性脚本没有通用失败恢复分支，不能原样复跑；未来重启需重新核对进程、
活动任务与日志路径，按实际失败状态恢复。此限制不否认本次实际退出和独立现场复核。
