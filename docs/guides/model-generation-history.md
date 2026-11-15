# 模型采集计划历史

> 2026-11-10 G2 变更：通用模型采集实现、表单和 `/api/model-generation` 全部退役。
> 下文保留为旧版本历史说明，不能作为当前可用接口或验收依据。旧计划、attempt、
> 诊断、引用和数据不删除；已发布 rollout 由 `data_assets` 的独立 CPU 读取器继续
> 提供校验、预览、ZIP 与逐文件下载，不再提供录制或发布功能。历史检查器变化后
> 应重新读回，不修改原 manifest。当前状态见 [合成进度](../progress/native-synthesis-progress.md)。


本单元补齐[前三项实施目标](../design/platform-first-three-goals.md) G3 工作台的历史访问。
计划列表支持分页、状态、归档状态及文本筛选，筛选针对全部已保存计划；
浏览历史不创建计划、不执行模型，也不重新验证原生运行环境。

`GET /api/model-generation/plans` 接受 `page`（从 1 开始）、`page_size`（1–100，
默认 50）、`status`、可选布尔 `archived` 及最长 200 字符的 `q`。
省略归档筛选时包括全部计划。文本按计划名称、计划 ID 或模型 ID 作普通文本匹配，
`%` 与 `_` 不作为通配符。状态可选 READY、RUNNING、CANCELLING、CANCELLED、
COMPLETE、BUDGET_EXHAUSTED、BLOCKED。

响应保留原 `items` 完整计划结构，增加 `total`、`page`、`pages`、`page_size`。
按创建时间倒序、同时间按 ID 倒序排列；仅展开当前页详情。超过最后一页时返回
有效末页；空结果的页码和总页数均为 1。分页反映当前数据库内容，不是固定历史
快照；新增计划或状态变更后，筛选总数和位置可能变化。

工作台分别加载可用模型/实例、历史列表和所选计划详情，分别报告错误并支持重试。
翻页和筛选保留明确的当前计划详情，不改变采集表单中的实例。创建、归档及采集
结束后更新历史；浏览、选择与刷新均不会自动启动预检、冻结或执行。

本单元沿用现有计划和 attempt 账本、归档规则、候选预算及执行身份，不增加数据库
迁移。它补齐历史查询，不改变本地模型采集的串行限制，也不代表统一批次编排、
更多 provider 并行或完整 Benchmark 长测已完成。

本单元的 API、页面和完整回归证据见[验收记录](../validation/validation-model-generation-history-20261102.json)。
