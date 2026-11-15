# 固定官方数据原文件获取

G3.2 在数据资产登记上增加独立获取操作。用户在数据资产页登记目录中的官方版本，
选择网络、存储、解压和累计时间预算，点击“获取并检查官方原文件”。网络默认 0，
先查服务端固定缓存路径并重新计算完整 SHA-256；不接受用户 URL、绝对路径或官方身份声明。

当前目录保留 148 项：LIBERO 130、ManiSkill 6、RoboCasa 12。获取与检查能力分开：

| 输入 | 已接入检查 | 明确边界 |
| --- | --- | --- |
| 固定 HDF5（LIBERO） | 原文件 SHA、全部数值数组、有限值、动作／状态对齐 | 不运行原生任务或验证训练效果 |
| 固定 ZIP（ManiSkill） | 原 ZIP SHA、归档结构与 CRC、固定成员 SHA、全部数值数组、元数据成员对应、T/T+1 对齐 | 保留整个原 ZIP；检查成员不是转换后的新官方发布 |
| 固定 TAR（RoboCasa） | 原 TAR SHA、完整成员读取、路径／链接／稀疏文件／大小限制 | 轨迹可读性显示 `NOT_SUPPORTED`，不声称已适配 Parquet 轨迹 |

所有来源获取只保留 `OFFICIAL_RELEASE` 及固定原文件身份，任务结果保持 `NOT_CHECKED`。
不会伪造生成作业、原生成功或训练兼容证据，也不能进入仅接受平台原生成功证据的组合门禁。

## 接口与持久状态

- `POST /api/official-acquisitions`：已登记 `version_id`、明确预算、必填 `Idempotency-Key`。
- `GET /api/official-acquisitions/{id}`：进度、尝试数、累计时间和网络预算、检查结果。
- `POST /api/official-acquisitions/{id}/cancel|retry`：取消保留检查点；重试保留原版本、预算和历史消耗。
- `GET /api/data-asset-versions/{id}/acquisitions`：找回当前版本的持久操作。
- `POST /api/data-asset-versions/{id}/check-official`：使用剩余累计预算重新核验原文件，追加检查历史。
- `GET /api/data-asset-versions/{id}/official-file`：按不可变绑定流式读回原文件。

数据库中的版本描述保持不可变；获取操作冻结来源记录和登记证据摘要。活动操作和读取引用
阻止归档；源文件绑定及检查历史不提供删除接口。文件丢失或指纹变化时当前状态降级，历史
通过记录仍保留，不能继续给新消费者使用。流式读取逐块前后检查打开文件的指纹，并在末块
核对完整 SHA；传输期改写会中止响应并追加失败证据。

每份追加的格式检查报告保存 `checker_identity`：检查器、worker、身份辅助模块、来源注册器，
以及实际使用的 `generation/source_replay.py`、`generation/dataset.py` 源码字节摘要，加上
Python、h5py、NumPy 版本。只读取依赖身份，不修改原生 provider。worker 校验加载时、
检查前后的身份一致性；控制面只读取包版本元数据，不为状态查询加载数组库或引擎。
历史报告缺少身份或身份已变化时，当前格式／归档可读性降为 `NOT_CHECKED` 并提示重查，
历史原报告不改写；原文件可用性和原字节完整性结果独立保留。新检查追加当前身份记录。

获取使用独立单 CPU/I/O worker，禁用 GPU，限制内存、文件大小、时间及线程数。控制面
只读取小型状态和文件指纹。服务器重启找回活动操作，单实例租约和操作锁避免并发发布；
父进程退出会终止子 worker。原生生成、模型与旧传输器代码保持不变。

新传输边界只连接 DNS 已核实的公网 HTTPS 地址，连接使用被核验的数值地址，禁用代理。
首请求及每个重定向跳均计入持久请求预算，并在发送前保守预留 64 KiB 响应头预算。
自有响应解析器对所有状态行、响应头及连续临时响应施加累计 64 KiB 硬上限；不读取中间重定向 body。网络字节数指实际接收的源文件 payload，预留数还包含中断后不确定的传输和跳转余量，
并非抓包测得的 TCP/TLS 总流量。Range、ETag、前缀 SHA 和完整 SHA 由既有传输器继续验证。

存储位于当前数据目录的 `official-acquisitions/<operation-id>/`；传输 `.hdf5` 是旧下载器的
内部暂存名，最终发布为正确的 `source.zip|hdf5|tar`。原缓存原位保留，不链接为可写发布文件。
提取只写固定成员名；检查目录带来源摘要归属标记。取得本操作独占锁后才能回收崩溃遗留的
两个允许文件；未知文件／符号链接保留并阻止继续分配，避免重试累积未计入的解压数据。

## 本地验收范围

2026-11-02，隔离服务端口 8142 的真实页面完成固定 RollBall 登记、零网络获取、830 条轨迹
CPU 检查、服务重启后新检查及原 ZIP 读回。原文件 16,730,968 字节，SHA-256 为
`e7543f2780c06fe9f405da63a5ea6426595772ca25e6cd238fa3d3bc8a7cc9fe`。原缓存指纹前后一致，
无 GPU、回放、模型执行或公网下载。受控本机 HTTP 故障验证断流续传；另覆盖重定向预算、
SIGKILL 后遗留恢复、传输中改写、取消／重试、幂等与来源拒绝。公网端点可达性和全部 148 项
真实数据格式检查不在本次验收结论中。

针对性回归入口：

```bash
.venv/bin/python -m pytest -q tests/data_assets/test_official_acquisition.py tests/data_assets/test_data_asset_registry.py \
  tests/data_assets/test_dataset_assets_bridge.py tests/data_assets/test_dataset_composition.py tests/data_assets/test_generation_source_downloads.py
npm --prefix apps/web run build
```

完整回归 5902 passed / 3 skipped、前端构建及重定位后完整原文件读回通过；
88 个既有 provider 和 251 个旧执行源码文件保持一致。主线合入与合后复核状态见
[精简验收记录](../validation/validation-official-acquisition-20261102.json)。

主线读回后已退役隔离验收绑定与托管 ZIP，完整五次检查历史、摘要、截图和清理清单保存在
主工程 `.local-data/validation/official-data-acquisition-20261102`。原官方缓存保留；历史
测试绑定不能直接重开，需要通过当前获取入口建立新绑定并重新检查。
