# 运行环境展示与严格检查分离

开发基点：`9641b95165b20aa22d6a5099d60764d2ef6164e7`。本记录对应独立工作树
`codex/runtime-display-snapshot` 的 CPU 验证；主线合入、服务升级及现场观察另记。

## 问题与行为

W4 原生验证期间的进程观察记录已捕获 API 服务 PID 51976 的直接子进程执行
RoboTwin、ManiSkill、Simpler `runtime_status`，连续观测间隔约 35 秒。
这能证明相应探测由 API 服务发起，不能据此识别请求客户端，也不追溯归因更早已消失的 PID。
原普通 `/overview`、`/benchmarks`、`/system` 和模型兼容性 GET 共用 30 秒严格检查缓存；
到期会重新创建原生渲染设备，且检查期间占用展示读取的同一锁。

现在普通展示读取配置隔离的快照，不因时间到期自动启动检查。冷启动仅读取任务清单、
解释器/源码路径和本机 OS、CPU、内存信息，不调用私有解释器、`nvidia-smi` 或原生探测。
冷状态明确为 `unchecked`，任务不可直接提交；页面显示“尚未检查”，保留配置路径，
并提供“检查运行环境”入口。未知 GPU 显示“尚未检查 / —”。

- `/system?refresh=true`、`/benchmarks?refresh=true`、兼容性 GET 的 `refresh=true`
  仍执行严格检查；设置页使用“保存并检查”。普通顶部刷新只重读展示。
- 检查结果包含 `checked_at`、`stale`、`refreshing`、`error`。超过原 30 秒期限只标记
  展示过期，保留上次结果；错误保留上次检查时间，不自动重试。
- 深检查有独立锁。展示读取不会等待该锁；配置发生变化或设置保存期间仍在运行的旧检查
  不得发布结果。展示返回深副本，不能污染严格检查缓存。
- 模型页在检查时间/状态变化后重新读取普通兼容性 GET，不额外触发第二次深检查。
- `Manager.prepare`、批次准备、POST 评测计划和运行前身份检查继续使用严格路径。
  原严格检查的 30 秒缓存策略未改变；POST 评测计划仍强制 fresh 检查。

## 验证

证据根目录（被忽略）：
`.local-data/validation/runtime-display-snapshot-20261026-v1/`。

| 检查 | 结果 | 证据 SHA-256 |
| --- | --- | --- |
| 相关 pytest：展示、探测缓存、目录、评测计划 | 73 passed | `targeted-pytest-v2.log`：`31dfecc812e0866727072fb113b3413583568d3de48ab6ff1af4f0bd13603faa` |
| 完整 pytest，实际 session 65968 / exit 0 | 1468 passed、2 warnings、0 skip，83.72 秒 | `full-pytest-v2.log`：`00087182a0853204482b3a77b53b3ad56c685b8222d86e21f10cb464cde4b3c4` |
| 完整回归启动/结束记录 | 基点、命令、隔离目录、实际终态 | `full-pytest-exit-v2.json`：`d18da79cd6175e6b47d1dd3c8b291c49758ce4a2ec28cb25b09dd962ffe19632` |
| Node 内存行为测试 | 26 passed | `frontend-node-direct-v3.log`：`b4e7e01f7d53089c589efc3616d155b270add8aeb954d139286c85d1c8a2b716` |
| `npm --prefix apps/web run build` | exit 0 | `frontend-build-v2.log`：`734ab560b65ed33a15a1508e978bff2f606107b34f4535858fea77fc2722fd5a` |
| 独立静态代码复核 | 无实质阻塞；未执行 HTTP/native | `capture-runtime-display-peer-v1.json`：`6a428214ad1605ad7348df17b6593d999a14f39cb0f8d67eaf36bc6e0751c287` |

首轮完整回归保留在 `full-pytest-v1.log`：1463 passed / 5 failed。
五项失败是旧兼容性测试把首次普通 GET 当成严格检查；改为显式 `refresh=true` 后继续
验证原来的资产/渲染/RPC/模型身份约束。新增 cold 不准入和 strict POST 测试未移除。
前端一次新增测试的按钮文字断言错误亦保留于 `frontend-node-direct-v2.log`，修正测试文字
后通过；未改产品准入规则。

测试覆盖跨 TTL 的普通读取零原生调用、真实静态读取零子进程、深检查进行时展示不阻塞、
设置更新不等待深检查且旧 epoch 不能回写、失败不自动重试、展示副本隔离、严格准备过期重查、
冷兼容性不可运行、显式检查后模型页自动更新。Node 测试执行实际 TSX/Hook 的内存组件树，
不替代浏览器或现场性能测量。此次未访问运行中的 HTTP 服务、启动原生任务或重启服务。

## 执行身份与清理边界

基点对照 `identities-after-v1.json`（SHA
`a928ec8b31cce6f29f9dd699639ba21c9a877466ec7bfaee6f2a57294c0f45b8`）确认：
18 个生成 provider、全局生成 worker `fc7dc5e9fbbd2b73dc89c581c88f780a28d99fb90ce05e67e747c028097f0192`
及评测 runner/adapter 摘要不变。三固定模型算法 code 摘要均与基点相同；其文件集不包含
`server.py`、`runtimes.py`、`evaluation_plans.py`。这是静态代码身份检查，未重验模型权重或推理。
历史模型 manifest 单独列出，未把旧 manifest 与当前代码的不一致误报成本次变化。
其他分支后续新增 provider 时，应以合入后的实际基点重新核对。

只为已终止的本任务 pytest 目录生成精确清理提案：
`test-temp-cleanup-v1/bundle-v1.json`，SHA
`510efb05b1daec5c278009cda98ec93b467c1335dcb636f97c61c23e27cb359b`。
共 5599 普通文件、1265 链接、0 FIFO、8435 目录，预计最终普通文件 unlink
137838592 字节（不是 df 回收实测）。提案生成时未删除；原始成功/失败日志及逐文件清单保留。
清理不包含工作树、依赖链接目标、官方源、缓存或任何原生输出。工作树依赖引用单独记录在
`dependency-links-v1.json`，完成集成后由根代理协调退役。

## 冷状态文案补充验证

`80a5ad8` 合入并重启后，浏览器发现 Benchmark 卡片虽标记“尚未检查”，版本栏仍
回退为“未安装”。现统一显示“版本待检查”和未知可提交数量；任务、后端及 CUDA
选项同样区分未检查与实际不可用。已有检查结果仍保留原版本和可用性，提交条件不变。

`unchecked-ui-followup-v1/report-v1.json`（证据根目录同上，SHA
`2500a8e5695b1e7b925f15f5a988b90aa385d954022b6403831d3539c359a4d1`）
记录 30 项前端行为测试和构建通过；根代理完整回归 session 27762 实际 exit 0，
1535 passed、2 warnings、0 skip，88.42 秒。日志 `unchecked-ui-pytest-v1.log` 的 SHA 为
`15a60021dc3167a61e7926f5c31ed912aab6c9102cbea50bfeb5b0cac8d5fa08`。
旧测试启动失败及新断言的空白格式失败保留，未变更产品准入行为以迎合断言。
本补充仅修改前端及测试，不改变后端、原生执行文件或 provider 身份。

## 当前主线与现场收尾

上文为开发时证据。纳入 RoboTwin 资产绑定后的主线重验为 1535 passed、2 warnings、
0 skip，128.39 秒（session 41322 / exit 0）；19 个 provider、全局 worker 与三个模型
代码身份逐一保持。`80a5ad8` 已快进合入，主线 73 项检查、26 项 Node 测试及构建通过。
主服务实际重启 session 48219 / exit 0 后，概览约 72.6 ms、列表约 1.8／1.9 ms；
7 作业／7 数据集、全部数据库逻辑行、JSON 及独立 L7 138 文件保持。
41 秒采样未观察到直接 `runtime_status` 子进程，不外推为连续监测或 GPU 零占用。

`9871135` 文案补充随后合入，主线构建与真实浏览器确认“版本待检查”、未知数量及
原有列表；完整回归结果见上节。原展示修复、重基及合后测试目录已清理，合计
8609 普通文件、1928 链接、3 FIFO、13198 目录，最终普通硬链接删除为
209,043,456 allocated 字节。文案补充另清理 2936 普通文件、636 链接、3 FIFO、
4562 目录，67,874,816 allocated 字节。日志、逐文件清单、fixture 与必要证据保持，
独立读回记录分别为 `all-temp-cleanups-independent-readback-v1.json`
（SHA `818495db807c6cbd4b4904d48b213db41f3f4cccd777183a618fe954519d21d2`）及
`unchecked-ui-cleanup-independent-readback-v1.json`
（SHA `c6f08ac86b138a0bbbe8f8b002857de7a969b1ba3d9d190e8c6e171c50511a7a`）。

同一功能工作树继续完成 `c6ed613` 的配方持久展示缓存，随后已合入、现场验证并退役。
当前最新服务、1555 项完整回归、跨进程缓存读回和最终工作树清理详见
[配方历史展示缓存](validation-generation-display-cache-20261026.md)。此前基点的记录未改写为新验收。
