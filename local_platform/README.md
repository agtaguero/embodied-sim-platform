# 后端模块导航

`server.py` 是稳定 ASGI 入口；普通库调用直接导入对应子包，不导入服务器入口。

| 位置 | 职责 |
|---|---|
| `app/` | 应用工厂、服务装配、启动/关闭、平台与模型 HTTP 路由、同源与静态页面边界 |
| `runs/` | 运行请求/结果、SQLite 记录、队列、执行绑定、批次、历史展示与运行 API |
| `evaluation/comparison/` | 当前与历史评测的比较投影、API 和不可变导出 |
| `evaluation/lifecycle.py`、`evaluation/media.py` | 评测删除/恢复边界及历史媒体读取 |
| `data_assets/` | 数据资产登记、获取、组合、读回；`published.py` 关联发布数据，`relations.py` 读取来源关系，`transfers.py` 提供有预算的固定源下载 |
| `generation_control/` | 生成请求、结果统计、数据集生命周期/预览、展示缓存与批次协调，不授予执行资格 |
| `generation/` | 原生生成、采集、数据格式和 provider；共享实现保持原身份路径；独立 provider 采用同名包，入口、配方约束和私有状态按职责组织 |
| `generation_batches/` | 本地多来源生产批次的控制权、预算及收尾 |
| `resources/`、`resource_files/` 等 | 资源登记、文件与原生场景/任务服务；按原职责保留 |
| `*_execution/`、`*_serial/`、`robodojo/` | 原生执行及历史读回；包中共用模型代码仍被当前流程使用 |
| `vla/`、`model_entry/`、`model_registry/`、`external_policy/` | 固定模型、外部推理与资格，当前身份边界不变 |
| `rpc/`、`integration/`、`benchmarks/`、`runners/` | 协议、观测/动作适配与隔离仿真入口 |

## 依赖方向

应用工厂装配领域服务；运行存储、队列和业务库不反向导入 `server`。
生成展示和协调放在 `generation_control`，与 `generation` 的 worker 身份分开。
展示快照不可用于执行准入；现行严格核验仍由原实现负责。

目录调整不迁移数据库、模型、运行资产或历史产物，也不改变 HTTP 路由与协议。
将来迁移原生模块及模型/运行公共代码前，必须核对身份文件清单、动态加载、子进程
入口和正式重验范围。不能只改文件路径或历史摘要就复用旧资格。

阶段验证和暂未实施的范围见[工程精简记录](../docs/structure-cleanup.md)。

原生模块分批迁移范围与局部验收见 [独立 provider 整理](../docs/native-provider-layout.md)。

双抽屉的输入绑定修复与包结构验收见 [MimicGen 局部整理](../docs/mimicgen-binding-repair.md)。
