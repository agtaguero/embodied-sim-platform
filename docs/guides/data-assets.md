# 数据资产、组合与交付

数据资产记录固定版本、来源、文件状态、消费者及检查历史。
登记、文件完整、格式可读、原生成功和训练兼容分别表达，不能互相替代。

## 官方原文件

在数据资产页登记目录中的官方版本，设置网络、存储、解压和累计时间预算，再获取与检查原文件。
网络预算默认 0，先核对固定本地来源及 SHA-256，不接受任意 URL 或官方身份声明。
目录和来源由配置冻结，LIBERO HDF5、ManiSkill ZIP、RoboCasa TAR 分别检查；
TAR 归档完整不代表已支持内部 Parquet 轨迹读回。

`POST /api/official-acquisitions` 使用固定 version_id 与 Idempotency-Key，操作可查询、取消及显式重试。
版本的 `check-official` 追加当前检查，`official-file` 下载固定原文件。
文件或检查器身份变化后重新检查，旧通过记录不覆盖当前 MISSING/CORRUPT/NOT_CHECKED 状态。
获取在独立 CPU/I/O worker 执行，不运行仿真或授予原生成功。

## 托管与导入

成功发布的生成数据可关联托管资产版本；已有数据使用
`POST /api/data-assets/from-dataset` 提交 dataset_id 与 manifest_sha256。
服务端读实际文件，重复关联返回已有资产。发布成功但资产关联失败时保留原数据，修复关联。
`check-managed` 追加完整性检查，`managed-files/{path}` 读取经校验的托管文件。

数据集 ZIP 可通过 `POST /api/datasets/import` 上传，Content-Type 为 application/zip。
上传和展开上限均为 512 MiB，校验在受限子进程执行。导入只证明格式完整，
不信任上传者的成功声明，不能因此授予原生合成或扩增能力。

## 组合

从已有平台原生成功证据的托管版本中选取整批或部分轨迹，先预览，再用 preview_sha256
和幂等键创建 `/api/data-asset-compositions`。冻结父版本、轨迹摘要、来源与预算，发布时重新核对。
只组合相同任务、完整 profile、数组 dtype/非时间维形状和划分的内容；不补字段或转换控制器。
按实际数组内容去重，保留所有直接来源和源家族，重复别名不增加独立来源数。

组合使用独立 CPU 队列，QUEUED/RUNNING/PUBLISHING/READY/FAILED 分别表示实际阶段。
发布后关联中断可恢复关联，不能重新仿真或伪造生成作业。
来源引用在预览、发布、读取及活动派生版本存续期间阻止删除。

## 导出与保留

支持原始 ZIP、原样 HDF5、受限制的 robomimic，以及[官方 LeRobot v3](../lerobot-export.md)。
可导出格式取决于数据 profile，多命令/密集子步不能强行转为单向量动作；可读不等于模型可直接训练。
训练读取使用结构化数组，保持 T/T+1、原始控制语义与来源划分。

先查看保留策略或单版本删除预览，核对具体对象及引用，再执行删除。
数据集不随普通评测记录删除；源家族账本不因文件删除而消失，避免重导入跨划分。
需要旧输出恢复的 PARTIAL 作业、当前验收证据依赖、活动读取和唯一正式源不能作为临时备份清理。
验证后无依赖的中间副本、测试下载和备份及时清理，规则见[工程目录](../project-layout.md)。
