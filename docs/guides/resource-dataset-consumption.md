# 旧固定实例产物与托管数据资产

G2 已退役自研固定实例专家合成：`custom.composed_panda_push_v1`、
`resource_instances` 生成请求字段、`/api/resource-generation/options` 与实例详情的
“数据生成”入口均已移除。新版本只推进 benchmark 原生三类合成，见
[当前范围](data-generation.md)与[独立进度](../progress/native-synthesis-progress.md)。

资源登记、场景编辑、组合任务试运行与固定实例模型评测继续保留。评测使用的
输入冻结、源家族计算、场景恢复和原生文件校验已迁到 `resource_evaluation`，
不再依赖已退役的生成器。实现身份变化后必须重新验证，不能沿用旧通过状态。

旧用户数据、计划、作业和资源保护引用不会因升级删除，也不会自动重新执行。
`GET /api/generation-plans/{id}` 仍可读取旧计划；
`DELETE /api/generation-plans/{id}` 在确认无活动作业、无批次占用后归档计划，
仅释放该计划的旧资源引用，保留审计文件及作业／数据集引用。
数据集仍按预览、摘要与具体 ID 确认删除，成功清理后才释放该数据集的旧资源引用；
清理失败保留引用和恢复位置。当前没有永久删除旧用户数据的范围授权。

## 已发布数据与数据资产

新发布且含成功示范的数据集自动建立独立的数据资产版本。已有数据集通过
`POST /api/data-assets/from-dataset` 提交 `dataset_id` 与 `manifest_sha256` 关联。
服务端读取实际清单、逐文件摘要及轨迹；不接受客户端提供的本地路径或通过声明。
重复关联返回原资产，不改写历史 manifest，也不重新运行仿真。

发布完成而资产登记失败时，作业记录独立的登记错误。后续读取或服务恢复可重试
关联；不得重新生成或把已发布的数据降格为不存在。托管绑定使用逻辑数据集 ID，
由现有数据集服务定位存储。描述版本、源引用和检查记录分别持久保存。

- 来源登记仍显示 `REGISTERED/NOT_CHECKED`，不声称已经下载或验证。
- 托管版本当前文件状态为 `AVAILABLE/MISSING/CORRUPT`，存储服务未连接时为
  `UNKNOWN`；完整性和读回与 `last_integrity_check` 历史检查分开。
- `POST /api/data-asset-versions/{id}/check-managed` 保存新检查记录；
  `GET /api/data-asset-versions/{id}/managed-files/{path}` 只提供经核验的托管文件。
- 文件可读不表示重新完成物理回放、训练适配或官方身份认证。
- 数据资产消费者及活动派生版本会阻止源数据集删除；归档后释放对应消费约束。
  按现有生命周期接口删除数据集后，来源和检查历史保留，当前文件状态显示缺失。

来源家族与实际轨迹字节别名共享现有生成划分账本。变更实例名字、版本身份、
请求 seed 或重新关联资产不能把同源数据从 TRAIN 移到 DEV/TEST；源数据删除后
账本仍保留。导出复用[数据导出与保留管理](../design/generation-data-management.md)；多个
命令字段的本配方可导出原样 HDF5，不会自动声称兼容单向量 robomimic 控制合同。

## 历史记录

[2026-11-02 原验收](../validation/validation-resource-datasets-20261102.json)仅用于解释旧产物，
不授予当前生成能力。旧环境、下载缓存、权重、原始资产及数据均保留。
