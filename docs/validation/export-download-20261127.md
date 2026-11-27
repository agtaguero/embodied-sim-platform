# 导出回执切换与真实包下载验收

2026-11-27，北京时间。修复源码固定为
`d4bafab410138bf8591b2a89493e030e1b0aa201`，基点为
`d5572ecfa485685925613d7499e628fdf79bcef9`。
[下载组件](../../apps/web/src/features/data/TrainingExportDownload.tsx)将准备结果、错误、
浏览器交付提示及未完成读取绑定到导出回执；切换回执立即隐藏旧结果并中止旧读取，
迟到响应不能覆盖当前回执。小包校验失败后仍提供当前回执的显式流式入口。

本次使用工作站 `byd-MS-7E06` 的真实 Chrome，在隔离本机入口验证真实导出包。
正式部署未由此测试更改；这份记录保留隔离阶段事实。后续正式新候选、真实20.4MB导出及A/B保存证据见
[第二轮交付表](workstation-launch-20261127.md)，不反填本次尺寸试件的验收结论。

## 已通过

- 完整前端测试 432 项通过，其中导出定向 16 项；build、lint、format 通过。
  [定向测试](../../apps/web/tests/dataset-export.test.cjs)覆盖旧回执清理、乱序完成、迟到错误、
  当前读取锁和大小/内容类型异常；不依赖取消一定能阻止旧响应。
- 从正式 LeRobot ZIP 的原生轨迹副本，经真实 `GenerationService.export_training_dataset`
  生成两份 robomimic HDF5。两份均含同一源 episode 的 71 个动作、同名 `same-dataset.hdf5`，
  各 91,013 字节；A 边界为 ±1，B 为 ±2。以下导出编号属于隔离测试实例。
- Chrome 在 A 准备并交给浏览器后切换 B，旧保存链接和交付提示立即消失。
  另一轮有意让传输层忽略 abort：B 于 `01:43:30.438Z` 完成，
  A 于 `01:43:36.654Z` 释放时观察到 `signalAborted=true`；页面仍只能保存 B。
- 两份实际 Chrome 隐藏临时下载文件均匹配对应包摘要。h5py 读回 B 的边界确为 ±2，
  实际归一化动作等于原生动作除以 2。确认的是临时文件落地及内容，未宣称完成最终命名保存。
- Chrome 在 `01:46:39.304Z` 观察到长度错误，在 `01:46:53.920Z` 观察到非预期 ZIP/HDF5
  内容类型错误；两种情况下均不生成 Blob 保存链接，仍保留当前 B 的流式链接。
  流式交付提示不承诺页面已验证完整文件长度或摘要。

| 包 | 隔离导出编号 | SHA-256 |
| --- | --- | --- |
| A | `export-570c04e617b44fe58476e3bcb1bee352` | `38a16ea93b0c3be6aff538e902aebe950cc9a582c8304a714bd60554e9f67afb` |
| B | `export-483db7480f034dac8e52fb3b7ae15535` | `b91099d9c27a8d52763ec796ab6af5733b0b96700e9afbe14264ff5e2315a13b` |

这组代码、回归与真实包证据覆盖 R-151 和 R-156。R-79 的固定标准构建核验单列在
[LIBERO 冷构建记录](libero-clean-build-20261127.md)，正式新镜像回放及官方导出的后续结果见[第二轮交付表](workstation-launch-20261127.md)。

## 隔离阶段未完成项

大包 `export-caefdbdf9bf446889c095e04d805837d` 为 24,977,652 字节，
SHA-256 `1e967001b75044d4088c03f35864789e5d2534620aa99340a6fb959f72402f17`。
它是同一源 episode 的 12 份尺寸试件，不是 12 次新原生执行。
Chrome 对超过 16 MiB 的包只显示流式链接；服务端于 `01:49:23.778Z` 开始响应，
`01:49:23.781Z` 记录 finish，但没有取得客户端文件证据。
服务端 finish 和页面交付提示均不能证明浏览器完整保存或内容校验通过。

上述24,977,652字节隔离尺寸试件未取得客户端文件；最终命名保存仍未观察。
后续正式新候选通过3条真实回放生成不同的20,400,894字节包，实际Chrome字节与参数切换结果单列在总表。
后续在正式候选页面继续，不复试被拒绝的本机 `18753` 入口。

## 工作站证据位置

原始证据不入 Git；以下是本机绝对路径，不能从仓库克隆恢复：

- `/tmp/sim-platform-export-race-evidence-20261127/validation.json`：固定源码、检查结果与日志路径。
- `/tmp/sim-platform-export-race-evidence-20261127/samples-with-large.json`：源 ZIP、真实导出实现、参数、编号和摘要。
- `/tmp/sim-platform-export-race-evidence-20261127/browser-download-readback.json`：A/B 实际临时文件及 HDF5 内容读回。
- `/tmp/sim-platform-export-race-evidence-20261127/stream-browser-status.json`：错误界面、流式服务端事件及缺少客户端文件的限制。
- `/tmp/sim-export-browser-BuAvG2/events.jsonl`：乱序返回记录；`/tmp/sim-export-browser-GDpWgn/events.jsonl`：大包服务端记录。
- `/home/byd/Downloads/.com.google.Chrome.NJxwUM` 和 `/home/byd/Downloads/.com.google.Chrome.cUQkST`：当时A/B原始临时文件位置。02:39只读复核时两路径已不存在，未据此声称当前可读或最终命名保存通过。

源正式 ZIP 为 `/home/byd/Downloads/dataset-gen-ca01ca58091843448583.lerobot_v3.zip`，
7,527,059 字节，SHA-256 `90d8fb856a4589ab20f4913704229fc512ac45ac337ae0b6a4c09565c878d3ac`。
本轮未新建正式 Job、未增加正式原生 episode，也未把这些隔离导出编号登记为正式产物。
