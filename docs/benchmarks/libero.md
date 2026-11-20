# LIBERO

任务目录保留五套件共 130 个任务，任务、BDDL、初态及固定源码见[规格](../../config/runtime-specs/libero/)。
模型评测默认只选 Spatial、Object、Goal、Long 四套件，40 任务×50 回合，共 2,000 回合。
入口为 `/api/libero-executions`，使用 [`libero-vla-default.v1`](../../config/evaluation-protocols/libero-vla-default.v1.json)。
完整参数以[已确认默认协议](default-evaluation-protocols.md#libero)为准；旧 `libero-benchmark-default.v2`
只保留历史身份，不提供新建或重试入口，不自动升级旧方案或成绩。

## 评测语义

原生 LIBERO 环境负责物理、官方初态与 BDDL 成功判断，平台按已确认 VLA 协议执行串行循环，
不再委托终身学习 `metric.py` 的向量循环。每任务按初态 0–49 顺序评测，两路原生相机为 256×256。
设置初态后执行 10 步 `[0,0,0,0,0,0,-1]`，预热不调用策略、不计评分预算；从最后预热观测开始推理。
Spatial/Object/Goal/Long 的评分上限分别为 220/280/300/520；逐步检查原生成功，成功立即停止，
最后允许动作上的成功有效，未消费动作块不跨回合延续。

每套件有独立环境与策略进程，全局/策略 seed=7，环境 seed=0。环境底层使用 NumPy 全局 RNG，
执行器隔离保存该环境随机流，防止它覆盖全局随机流；同套件内跨任务及回合连续消费，
只清空模型历史和动作队列，不重新播种。模型适配独立负责图像预处理与动作转换。

套件间可通过统一资源池并行，套件内任务和回合串行。取消或异常后的重试从该套件所选任务序列
首例开始，使用新策略会话，不拼接旧尝试。环境检查、数据合成入口不随默认评测协议改动。
π0.5 支持默认四套件，OFT/GR00T 当前检查点仅用于 LIBERO-10；部分覆盖不生成四套件默认总分。

每任务分母 50、套件分母 500。四套件完整完成且资源回收后返回四套件等权均值，等价于总成功数/2,000。
执行结果保留逐任务、套件及完成度；异常、取消、子集或自定义预算不会发布完整默认总分。
模型与来源身份的可比性仍需单独确认，不把平台默认成绩称为上游官方榜单复现。

## 验证与数据

原生固定动作对照及正式服务完整评测分别由
[`validate_libero_vla_default.py`](../../scripts/validation/validate_libero_vla_default.py) 和
[`run_libero_vla_acceptance.py`](../../scripts/validation/run_libero_vla_acceptance.py) 执行，
用法见[验收脚本](../../scripts/validation/README.md)。
2026-11-18 已完成 π0.5 新身份下全部 2,000 回合与 2,000 段录像读回，零执行异常，
四套件均值 96.35%；详细范围和摘要见[本次验收](../validation/validation-libero-vla-default-20261118.json)。
OFT/GR00T 尚未完成本次新身份验收；当前验证边界见[工程状态](../status.md)。

当前合成使用官方示范回放，固定来源见 `config/generation/`。
源初态只在初始化使用，执行实际控制并重新判定原生成功；不能用中途恢复源状态替代回放。
回放不会增加独立原始示范数量，源与派生样本保持同一家族和划分。

对一个已发布的合成回合，可用以下两个入口复核。第一个按源动作索引比对官方 HDF5 中的动作、物理状态、标签与采后观察。第二个在固定的 LIBERO 环境、同一场景 XML、源初态和成功候选种子下调用上游 `env.step`，运行到源动作末尾。两者均对齐相机纵轴，记录每个字段首次差异的帧、坐标和值。平台在首次成功时结束回合，参考报告同时保留公开轨迹长度及直接回放的首次、末步成功结果。

```sh
.venv/bin/python scripts/validation/compare_released_source_replay.py "$DATASET" "$RELEASE_REPORT"
.runtimes/envs/generation-libero/bin/python scripts/validation/compare_libero_native_replay.py "$DATASET" "$NATIVE_REPORT"
```
