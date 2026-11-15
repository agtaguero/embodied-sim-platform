# 后端模块导航

`server.py` 是稳定 ASGI 入口；普通库调用直接导入对应子包，不导入服务器入口。

| 位置 | 职责 |
|---|---|
| `app/` | 应用工厂、服务装配、启动/关闭、平台与模型 HTTP 路由、同源与静态页面边界 |
| `runs/` | 运行请求/结果、SQLite 记录、队列、执行绑定、批次、历史展示与运行 API |
| `evaluation/comparison/` | 当前与历史评测的比较投影、API 和不可变导出 |
| `evaluation/lifecycle.py`、`evaluation/media.py` | 评测删除/恢复边界及历史媒体读取 |
| `data_assets/` | 数据格式、官方源完整性、导出字段映射及数据资产登记、获取、组合、读回 |
| `native/` | 共享进程环境、所有权与租约、资格生命周期、策略校验和执行源码清单 |
| `models/` | 模型控制、原生 profile 路由、策略 RPC 客户端和运行入口 |
| `generation_control/` | 生成请求、结果统计、数据集生命周期/预览、展示缓存与批次协调，不授予执行资格 |
| `generation/` | 原生生成、采集、公共执行合同及 provider；ManiSkill 家族共享源读取、重放循环、PPO 加载和录制，任务参数位于 `config/generation/` |
| `generation_batches/` | 本地多来源生产批次的控制权、预算及收尾 |
| `resources/`、`resource_files/` 等 | 资源登记、文件与原生场景/任务服务；按原职责保留 |
| `*_execution/`、`*_serial/`、`robodojo/` | 原生执行及历史读回；包中共用模型代码仍被当前流程使用 |
| `vla/`、`model_entry/`、`model_registry/`、`external_policy/` | 固定模型、外部推理与资格；公共 profile/检查点映射位于 `integration/` |
| `rpc/`、`integration/`、`benchmarks/`、`runners/` | 协议、观测/动作适配与隔离仿真入口 |

## 依赖方向

应用工厂装配领域服务；运行存储、队列和业务库不反向导入 `server`。
生成展示和协调放在 `generation_control`，与 `generation` 的 worker 身份分开。
展示快照不可用于执行准入；现行严格核验仍由原实现负责。

生成 worker 绑定实际公共执行核心，并在导入所选 provider 前独立核对其身份。
模型和原生 preflight 继续绑定抽出的公共代码；目录和实现变化会使旧资格失效。
本轮按用户授权清空过往运行实例、准备全面重测，保留官方源、环境和模型输入。
HTTP 路由与数据协议保持；不能改写历史摘要复用旧资格。

本轮范围、验证及重测事项见[结构重构记录](../docs/records/2026-11/structure-refactor-20261115.md)。

原生模块分批迁移范围与局部验收见 [独立 provider 整理](../docs/guides/native-provider-layout.md)。

双抽屉的输入绑定修复与包结构验收见 [MimicGen 局部整理](../docs/records/2026-11/mimicgen-binding-repair.md)。
