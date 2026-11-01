# 托管数据集组合与交付

本单元基于 `b99aed1`，独立实现 G3.2：从已托管、具有平台原生成功证据的批次中选择整批或部分轨迹，检查兼容性，按实际数组内容去重，发布新的完整数据集及 COMPOSITION 资产版本。沿用既有 ZIP、原样 HDF5、受限 robomimic 导出和真实图像回放。元数据派生登记仍保留原有语义，不会因此获得托管文件。

## API 与输入冻结

- `POST /api/data-asset-compositions/preview`：`{name, selections: [{version_id, episode_ids?: []}]}`。省略或空 `episode_ids` 表示整批；允许重复选择。
- `POST /api/data-asset-compositions`：以上输入加 `preview_sha256`，必须提供 `Idempotency-Key`，返回 HTTP 202 和持久操作。相同键/请求返回原操作；不同请求不能复用键。
- `GET /api/data-asset-compositions/{id}`：读取 QUEUED、RUNNING、PUBLISHING、READY 或 FAILED。
- `POST /api/data-asset-compositions/{id}/retry`：恢复文件已发布但资产关联中断的 PUBLISHING 操作；READY 重试返回原结果。

预览冻结名称、选择、父版本描述摘要、父清单摘要、原生证据摘要、每条轨迹摘要、完整直接来源映射及预算。服务端解析存储位置，不接受客户端路径、文件清单或成功声明。发布前重算预览，CPU worker 在读写时逐轨迹核验；源数据变化会拒绝发布。

兼容性比较同一任务、完整 profile、所有数组的 dtype/非时间维形状和 TRAIN/DEV/TEST 划分。固定任务还比较 `provenance.resource_refs.task` 和 `task_identity_sha256`；通用 recipe ID 相同不足以证明固定任务相同。允许同任务的不同批次和不同固定实例，不进行控制器转换或字段补齐。

原生证据来自本机成功/部分成功的生成作业、冻结计划摘要、accepted 候选账本及原始候选 JSON；其中任务、profile、数组摘要、quality、provenance 必须与已发布轨迹一致。仅导入格式通过、元数据登记或手写 `native_success_verified` 均不能作为准入。清理原始 worker 数组后保留候选 JSON 即可核验，不要求保留数组的中间副本。组合继承已验证的父证据，不声称重新运行了原生仿真。

## 内容去重与来源

复用 `source_fingerprint()`，按任务/profile 和各实际数组的键、shape、dtype、数值字节去重，episode ID 和批次 ID 不会制造新轨迹。每个输出保留所有直接来源映射（包括重复选择），COMPOSITION 版本记录全部父版本，父链可追溯到原始生成。

独立来源数按轨迹的来源家族计算；字节等价轨迹会连接家族，避免重复别名增加独立来源。嵌套组合逐轨迹继承其对应祖先家族集合，不能退化为单一主来源，也不能把父整批的无关家族计入所选子集。来源数不表示统计独立性或数据分布覆盖。

## CPU、生命周期与恢复

预览最多同时运行两个 CPU 子进程；发布由单独持久队列和一个 CPU worker 顺序执行，不占仿真 GPU 调度锁。发布队列最多 8 项，每次最多 32 个选择条目、256 次轨迹选择、512 MiB 输入解压量（同一父版本/轨迹只计一次）、512 MiB 输出存储和 256 KiB 预览描述。worker 限制 90 秒 CPU、120 秒墙钟、2 GiB 地址空间、1 GiB 单文件，绑定父进程生命周期。

SQLite 操作和 `DATASET_COMPOSITION` 来源引用一起落盘；预览读取也持有临时来源引用。来源归档/删除与增加引用使用同一锁顺序；正在发布但尚未完成资产关联的输出也受删除保护。worker 只写其私有 staging，复用既有原子目录发布。发布成功后，资产父链接替临时引用；状态为 FAILED 且没有输出时解除操作引用。

重启重新读取持久队列和引用，QUEUED/RUNNING 可从冻结输入重做私有输出；目录已发布时核验原目录并完成资产关联，不伪造生成作业或重复创建数据集。关联失败保留 PUBLISHING 和保护引用，页面提供“恢复发布”。已有父版本/数据集删除规则与共享划分账本继续生效。

## 验收与保留

[2026-11-02 验收](validation/validation-dataset-composition-20261102.json)记录定向测试、真实浏览器及逐值审计；平台完整回归和主线合后复核由主任务集成时执行。

真实验收新建四个 Panda 原生批次：固定场景换 seed 的两批实际数组相同，3 次选择正确去重为 1 条、1 个独立来源；同一带窄 x 随机化的任务产生两个不同初态，3 次选择去重为 2 条、2 个独立来源。后者控制步数为 296 和 293。两类均通过真实页面发布、128×128 原始图像、ZIP/HDF5 下载及全部父轨迹/输出/HDF5 数值比对。

本机证据保留在 `/tmp/dataset-composition-evidence-20261102`，含可读回的 published 数据、必要候选 JSON/账本、任务资产及下载导出的一份副本，供主线合后复核。已按逐文件清单清理相同的 worker/publication NPZ、服务器导出副本和本单元测试临时文件；原始源缓存、运行环境与模型未清理。清理后再次预览得到相同摘要，托管输出仍 AVAILABLE。验收服务 8138 已停止。

本单元不扩展异构任务/profile 合并、失败轨迹数据合同、通用模型生成、训练、遥操、K8s 或 Benchmark 全量长测；也未变更既有生成 worker/模型执行身份源码。
