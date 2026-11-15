# RoboDojo 原生接入前提审计

> 本文主体是 **2026-11-02 历史审计**，其中“尚无环境/权重”、595 驱动和延期状态
> 不再代表当前工程。2026-11-09 当前接入进度见
> [原生模块进度](../progress/native-modules-progress.md)及下方更新；历史结论保留作为来源记录。

## 2026-11-09 策略真实推理开发验证

当前加载驱动为 **580.178.04**，未改动驱动。独立 `policy-robodojo-pi05`
环境已加载固定 seed-0 / step-59999 的 18 个推理文件，当前字节核验身份为
`a9fe75523dad2f53f96a1c58acebea6d4d7d60317b7b15d34449062bf55362bd`。
原生 `Model` 及原生 `WsModelClient` / `PolicyServer` 均完成 CUDA 推理：
三路不同的 480×640 RGB 合成图像、14 维双臂关节/夹爪状态，三次输出均为
50×14 有限数值。序列包含连续推理及 reset 后推理，没有改写上游方法或 RNG。

- 首轮跨进程严格比较 **失败**：2100 个值中 1522 个不相等，最大差异
  `0.0038311931947954125`。未放宽阈值或将失败标为通过。
- 新进程重复原生直接调用，与首轮 WebSocket 的 2100 个值 **逐值一致**；
  与第一次直接调用出现相同的差异。差异不只出现在通信路径，底层原因尚未定位，
  因此不宣称跨进程数值完全可复现。
- 原生消息编码/解码、图像解码及模型 `encode_obs` 的 CPU 对照通过：同一 fixture
  的三个相机、状态、dtype 和 prompt 均保持一致；此项没有加载权重。
- 第一条推理约 8.6–9.7 秒，其后约 0.078–0.082 秒；这是合成 fixture 的诊断耗时，
  不代表真实任务吞吐或成功率。reset 后输出未复现初始输出，符合原生连续 RNG 语义。

可重复工具：`scripts/validation/validate_robodojo_policy_transport.py`。
证据在 `.local-data/maintenance/native-modules-20261108/robodojo-policy-transport-1/`，
保留三个实际进程的原始输出/日志、逐值比较及 `diagnostic-summary.json` 摘要。
首次工具退出 1、直接调用复测退出 0；最终工具另补充失败摘要落盘和 CPU `wire` 检查，
后者退出 0，尚未以最终工具重跑模型。
这些约 200 KB 的材料用于解释未解决的数值差异，暂不清理。

此项只验证已加载模型的实际调用，不是原生任务闭环、相机实拍或完整评测验收。
完整资产仍由既有安装任务下载，不能绕过安装锁使用半成品。此前原生场景已经初始化，
首个任务尚未完成模型闭环；缺失编码器与配置问题已修复，但仍需新执行证明。

## 2026-11-09 同模型原生通信成对诊断

工具新增`--paired`：在同一个原始Model实例中分别执行直接/原生WebSocket序列，
仅在两个诊断分支之间恢复初始JAX key，不更改官方Model.reset、生产策略、原生
执行器或回合间RNG行为。此方法隔离通信路径，不能证明跨进程数值复现。

固定seed0检查点18文件重新核验后，GPU0执行六次真实CUDA推理。两分支各3×50×14，
2,100个动作逐值一致、最大差异0，最后JAX key一致；回合reset仍不回退RNG。
`robodojo-policy-transport-paired-1/summary.json`状态same_model_transport_passed，
进程退出0。当前完整安装身份为23106c245c6f49207dd6855d788dccdb9ef4899f5ae7733d6760d3ef0a07feea，
脚本摘要及当前固定源码版本、原始输出/日志均保留。

新进程直接输出与历史第一次直接调用最大差异0.00532160、1531项不同；与历史
第二次直接/WS最大差异0.00375552、1528项不同。该差异已在原生直接路径之间出现，
原因仍未确认；不放宽阈值，也不据此将模型原生闭环或官方成绩标为通过。
证据同目录`historical-output-comparison.json`。这些小型输出是保留的必要诊断材料，
非真实RoboDojo相机输入，未启动模拟器、未评测任何任务。

## 2026-11-09 三 seed 绑定范围

官方同一资产 revision 的 seed0/1/2 推理清单已锁定，各自匹配
`pi05_base_aloha_full_sim_arx-x5_seed_{0,1,2}`。新执行按配置与 seed 拆分，
完整方案仍为42基础任务、54配置、3种seed，共6,300案例。v2预检保存各检查点、
布局与训练配置，资产与环境只做一次共享核验；旧冻结执行只读，不沿用旧资格。

三个真实训练配置的独立 CPU 观测/动作结构检查通过，后端84项、前端27项及构建
通过；真实浏览器已核对三个候选登记。seed1/2权重和完整资产仍在下载，不能据此
宣称加载、原生闭环或全量评测通过。安装来源、精简结果及未覆盖项见进度文档。

## 历史审计正文

审计日：2026-11-02；工程基点：`edb7f35`。本次只读检查本机目录与固定官方源码，
未安装环境、下载资产或权重、启动原生引擎、执行模型评测。以下静态结论不赋予原生
执行资格。范围沿用[评测目标](../design/benchmark-evaluation-scope.md)与
[前三项目标](../design/platform-first-three-goals.md)的 G2.1–G2.2。

## 固定来源

| 内容 | 固定版本与依据 |
| --- | --- |
| RoboDojo | [`f57e1633ffed59761bc8e568cfe7530c4b33381c`](https://github.com/RoboDojo-Benchmark/RoboDojo/tree/f57e1633ffed59761bc8e568cfe7530c4b33381c) |
| XPolicyLab 子模块 | [`5d0be1499634d3176258c8f2e31f5fe816497b0a`](https://github.com/XPolicyLab/XPolicyLab/tree/5d0be1499634d3176258c8f2e31f5fe816497b0a) |
| IsaacLab 子模块 | [`yuechen0614/IsaacLab@afca7b09d60d8beb9c1cb28b43066499940b969b`](https://github.com/yuechen0614/IsaacLab/tree/afca7b09d60d8beb9c1cb28b43066499940b969b) |
| CuRobo 子模块 | [`yuechen0614/curobo@d17b54ce32cba095c0b000c4c58777075d11de0e`](https://github.com/yuechen0614/curobo/tree/d17b54ce32cba095c0b000c4c58777075d11de0e) |
| 官方 HF 数据、资产与检查点仓库 | [`RoboDojo-Benchmark/RoboDojo@63fcc045f2e974902eb7800d29de48004cf86016`](https://huggingface.co/datasets/RoboDojo-Benchmark/RoboDojo/tree/63fcc045f2e974902eb7800d29de48004cf86016)；审计时公开、非 gated |

子模块来自顶层固定提交的 Git tree/gitlink，HF revision 来自审计时官方元数据；
尚未建立本机文件摘要清单。官方 [install.sh](https://github.com/RoboDojo-Benchmark/RoboDojo/blob/f57e1633ffed59761bc8e568cfe7530c4b33381c/scripts/install.sh)
要求 Python 3.11、Isaac Sim 5.1.0、Torch 2.7.0/cu128、NumPy 1.26.0、SciPy 1.15.3
及 CuRobo v2。脚本会执行 `submodule update --remote`；平台安装必须另行固定 gitlink，
不能以顶层 commit 代替完整依赖身份。

## 本机前提与可复用范围

- `/home/byd/Projects/sim-platform/.runtimes`、`.models`、`.cache/downloads` 未发现
  RoboDojo/XPolicyLab 专用源码、运行环境、资产或模型；平台只有协议元数据及通用计划展开，
  尚无 RoboDojo benchmark、runner、provider、安装规格与模型准入。
- 已有 `.runtimes/isaaclab` 的包元数据为 Isaac Sim 6.2；外部
  `/home/byd/miniconda3/envs/alpha-seed-isaacsim` 为 6.1，均不能代替官方 5.1。
  `.cache/isaacsim-6.2` 是保留缓存，不是合格运行环境。
- `.models/{pi05-libero,groot17-libero10,oft-libero10}` 对应 LIBERO，不能复用为双 X5
  检查点。现有缓存可按精确版本与摘要复用，不能通过改动现行环境凑齐依赖。
- 宿主只读检查快照：RTX 4090、24564 MiB 显存、驱动 595.99.02，约 24066 MiB
  空闲；工程所在磁盘约 430 GiB 可用。此为审计当时快照，不是后续资源预留或容量保证。
  沙箱内 `nvidia-smi` 不可见已通过宿主检查排除，不能列为硬件故障。

## 已核定的静态协议与待验证边界

- 完整范围仍为 42 基础任务、54 配置、seed 0/1/2，共 6300 回合；泛化任务的
  standard/random 配对、success/progress 分开聚合，沿用[协议目录](../guides/evaluation-protocol-catalog.md)。
- [SeedManager](https://github.com/RoboDojo-Benchmark/RoboDojo/blob/f57e1633ffed59761bc8e568cfe7530c4b33381c/env/seed_manager/seed_manager.py#L27)
  读取 `Assets/Eval_Layout/RoboDojo/<config_name>/<eval_seed>/<task>_<n>.json`，
  按末尾数字排序；`layout_id` 为排序后的从零索引，不是文件名后缀。
  接入需冻结索引、相对路径和文件 SHA256 的映射，不能仅冻结目录或 slot 编号。
- 逐个读取固定 54 项任务源码，均有同名任务类及整数 `self.step_lim`，范围 200–1900；
  尚未 import 或运行。`stack_bowls` 与 `stack_bowls_random` 均为 800 次动作。
  `dt=0.004`、`collect_freq=25` 不能直接当作模型动作频率。
- [原生 eval_env](https://github.com/RoboDojo-Benchmark/RoboDojo/blob/f57e1633ffed59761bc8e568cfe7530c4b33381c/src/eval_client/eval_env.py)
  在布局稳定检查后执行 10 次 render、200 次 sim step；环境 reset 与策略 deploy
  的 episode 入口均调用策略 reset。需保留真实顺序，不能折算成现有零动作 warmup。
  成功由原生 reward 判定，失败或动作上限结束；同时保留原生 progress。
- 双 X5 每臂六关节；joint target 或七维 EE pose 加夹爪经原生控制/IK 执行，
  使用 `left_*`/`right_*` 字典。夹爪 `[0,1]` 再映射物理范围，不适用 Panda delta action。
  `imitate_sorting_sequence`、`make_kong`、`play_tic_tac_toe` 另含辅助 Franka，需单独验收。
- eval seed 选择布局目录并由 XPolicyLab shell 传入模型配置；模型内部 RNG 与
  reset 消费仍待追踪，不据参数传递认定恢复或串并行一致。

## 资产与首个可落地单元

官方 [init_assets.sh](https://github.com/RoboDojo-Benchmark/RoboDojo/blob/f57e1633ffed59761bc8e568cfe7530c4b33381c/scripts/init_assets.sh)
默认拉取 `Assets/**`；需要 Robots、Object、Material、Eval_Layout 等依赖，
尚无任务级资产闭包；不需要为评测先下载完整训练集。
官方 HF 固定版本提供 `ckpt/RoboDojo/Pi_05/RoboDojo-sim-arx_x5-joint-{0,1,2}`；
[Pi_05 deploy](https://github.com/XPolicyLab/XPolicyLab/blob/5d0be1499634d3176258c8f2e31f5fe816497b0a/policy/Pi_05/deploy.yml)
使用 joint、checkpoint 59999、专用 ARX X5 配置。模型仍需新身份及原生准入。

2026-11-02 补查仅4次有界HF元数据请求，未下载文件；大小依据上述固定revision。
[Assets汇总](https://huggingface.co/api/datasets/RoboDojo-Benchmark/RoboDojo/treesize/63fcc045f2e974902eb7800d29de48004cf86016/Assets)
为41,269,513,111字节；[seed0完整文件树](https://huggingface.co/api/datasets/RoboDojo-Benchmark/RoboDojo/tree/63fcc045f2e974902eb7800d29de48004cf86016/ckpt/RoboDojo/Pi_05/RoboDojo-sim-arx_x5-joint-0?recursive=true&limit=1000)
共42文件、无后续分页，44,704,837,751字节，其中train_state占32,263,845,349字节。

| 文件范围 | 一份文件的逻辑大小 |
| --- | ---: |
| 全部Assets | 41.270 GB / 38.435 GiB |
| seed0检查点全部文件 | 44.705 GB / 41.635 GiB |
| seed0排除train_state的候选推理文件 | 12.441 GB / 11.587 GiB |
| 全部Assets + seed0完整检查点 | 85.974 GB / 80.070 GiB |

完整下载上述两目录的逻辑量已知；若推理只需params、norm_stats和元数据，候选量为
53.711 GB / 50.022 GiB，尚须沿模型加载代码核定，不能据目录名称认定足够。
若Git LFS缓存与checkout各保留一份，完整两目录约需160.140 GiB，另加Git元数据。
此范围不含Isaac/Python/CUDA安装、包缓存、JIT和模型额外依赖；总安装峰值上界未知，
430 GiB快照不能作为全部依赖必能容纳的保证。先核定加载闭包与安装预算，再下载。

1. 建立版本/下载清单与安装规格，固定全部源码、资产 revision、相对路径及摘要；
   在新目录创建 Python 3.11/Isaac Sim 5.1 环境，保持现行模型与环境不变。
2. 核算并获取实际资产依赖和一个匹配检查点，先完成官方 doctor 与单环境原生加载；
   保存引擎、GPU、配置、模型、观测和动作身份，检查真实相机与双臂控制。
3. 接入 `stack_bowls`、seed 0、一个固定布局、Pi_05 joint 的真实案例；保留 800 次
   动作上限、原生初始化与终止、RGB、动作、success/progress 和失败原因。
   一回合只证明执行链路，不能称完整官方成绩或将该子集改写为完整分母。
4. 重复同案例并验证任务边界恢复，再补配对 random、其他种子和完整计数。
   上游会跳过 unstable/abandoned 布局并补充后续布局；平台必须保留逐布局 attempt、
   拒绝原因与替补映射，先明确固定 slot 与实际布局关系，禁止静默换例或缩小原分母。
5. 按工程流程运行适用回归、重新验证受影响身份、线性合入及合后复核；清理无用途
   测试副本，保留正式资产、缓存及有效复现输入。

当前阻塞是环境/资产/检查点未就绪、原生执行桥与布局账本未实现，以及尚未完成
模型 RNG、辅助机器人和恢复语义验证。此记录不更新现有协议的执行资格。

## 2026-11-02 用户暂缓（user_deferred）

用户明确选择不降低宿主驱动，暂时跳过全部 RoboDojo 实施，继续其他工程目标。
本单元状态为 **user_deferred**，不等于完成、原生支持或 READY；未验收的原生实现未合入主线。
前文“待下载完成后继续”的安排由本决定替代，恢复须有后续明确指示。

驱动保持 **595.99.02**。三次真实 doctor 均在 `SimulationApp` 构造/viewport
启动阶段以 **139 / SIGSEGV** 结束，涉及同一 `librtx.scenedb` 栈：初始 64×64、
移除 `CUDA_VISIBLE_DEVICES` 的 64×64，以及恢复默认 1280×720 均未通过。
因此默认分辨率已不能作为现成修复，具体根因仍未证实。保留
[官方 issue #912](https://github.com/isaac-sim/IsaacSim/issues/912) 与
[Isaac Sim 5.1 requirements](https://docs.isaacsim.omniverse.nvidia.com/5.1.0/installation/requirements.html)
作为后续调查参考，不据此继续更改驱动或系统。

引擎 CPU 安装阶段已完成；独立策略环境补齐冻结 pytest 导入依赖后，CPU
imports/schema 通过，真实推理及原生任务仍未执行。原始 Rerun/NumPy metadata
冲突与严格 `uv pip check` 失败保留；拟议的精确例外检查器仅为 `/tmp` 中未测试、
未部署的 WIP 草稿，未改安装门禁。已完整 SHA 校验的 **12 个权重文件，
5,365,380,649 字节（5.365 GB）**，专用环境、wheel/uv/构建缓存及原始断点均保留。

本次延期记录见[精简收尾证据](../validation/validation-robodojo-deferred-20261102.json)。
不再启动 RoboDojo 下载、原生或驱动测试；半成品和剩余未验收事项保持明确 WIP。
