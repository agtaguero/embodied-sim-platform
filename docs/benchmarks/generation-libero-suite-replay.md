# LIBERO 跨 suite 官方示范重放

本单元为 `libero_goal`、`libero_object`、`libero_10`、`libero_90` 各接入一个固定官方
示范文件，使用独立 provider `libero_suite_source_replay`。它是有限来源的
`SOURCE_REPLAY`：只恢复一次原始场景模型和初态，随后执行原始动作，并重新记录
当前原生成功、失败、RGB、动作和 T+1 观测，不生成新场景或新动作。

现有八个官方源的 provider、登记与源码身份保持不变。本单元的新身份单独冻结
源清单、实际使用的运行依赖、LIBERO 原生源码/资产以及软件渲染绑定。

## 来源与安装

来源为 [官方 LIBERO 数据集](https://huggingface.co/datasets/yifengzhu-hf/LIBERO-datasets)，
固定 revision `f13aa24a3da8c43c7225569f28c562979fa0e35a`。精确地址、文件长度、
SHA-256、原始 BDDL 元数据和当前原生任务 BDDL 摘要见
[`libero-suite-sources.json`](../../config/generation/libero-suite-sources.json)。

| 源 ID | suite / 任务 | 下载字节 |
|---|---|---:|
| `libero-suite-goal-stove` | goal / turn_on_the_stove | 447,509,922 |
| `libero-suite-object-salad-dressing` | object / pick_up_the_salad_dressing_and_place_it_in_the_basket | 664,188,039 |
| `libero-suite-10-book-caddy` | 10 / STUDY_SCENE1_pick_up_the_book_and_place_it_in_the_back_compartment_of_the_caddy | 940,528,916 |
| `libero-suite-90-close-top-drawer` | 90 / KITCHEN_SCENE5_close_the_top_drawer_of_the_cabinet | 377,038,880 |

四份文件共 2,429,265,757 字节。下载要求有限 Range 请求、长度及 SHA-256 全部
符合，提前 EOF 或摘要错误不会发布为可用来源。原始缓存保留在
`.cache/downloads/source-replay/libero-suite-expansion/`，安装在
`.local-data/source-replay/<source-id>/`。新安装在同一文件系统使用普通硬链接，
因此源内容约占 2.43 GB；跨文件系统回退为复制，需要约 4.86 GB，另加运行产物。
不改动旧数据，不使用符号链接绕过检查。

```bash
PYTHONPATH=. .venv/bin/python scripts/setup/prepare_generation_sources.py \
  libero-suite-goal-stove --runtime-root /home/byd/Projects/sim-platform
```

可用 `--archive <已下载的普通HDF5文件>` 离线安装；仍校验完整字节和原生任务绑定。
已有目标目录不被覆盖。每次 worker 启动重新读取完整源摘要和轨迹索引，拒绝在
冻结计划之后变化的文件、来源绑定、任务、控制器或候选预算。

## 控制与渲染边界

固定 Panda、20 Hz、7 维 `OSC_POSE`，原始输入的 dtype 与每个值全部保留。
这些数值是提交给原生控制器的请求；robosuite 会按其配置进行裁剪和缩放，不能
把输入称为实际末端位移。候选从固定的 50 条示范中有限选择，不循环复用来源
凑数量；同一来源 episode 通过其文件摘要、任务和 episode key 获得稳定源家族，
继续受跨划分防泄漏检查保护。

当前本机绑定 MuJoCo CPU 物理和 Mesa llvmpipe 软件渲染。worker 在导入原生环境前
设置 Mesa vendor、`MUJOCO_EGL_DEVICE_ID=2`、`LIBGL_ALWAYS_SOFTWARE=1`、空
`CUDA_VISIBLE_DEVICES` 和两个 llvmpipe 工作线程。空 CUDA 值隐藏全部 GPU，并
避免 robosuite 1.4 把 CUDA 编号与 EGL 编号强行等同的兼容问题。

执行前重新校验已登记 Mesa vendor、libEGL、libEGL_mesa、swrast 驱动文件摘要；
检查所选 EGL 设备含 `EGL_MESA_device_software`、Torch 的 CUDA 设备数量为 0，
再从任务实际 GL context 读取并要求 `GL_RENDERER` 含 llvmpipe、vendor 为 Mesa。
缺失、设备编号变化或读到硬件渲染器时直接拒绝，不自动选择其他设备。实际
renderer、版本、设备扩展与 CUDA 数量写入数据 profile 和逐条 provenance。

这是本机的明确绑定；其他机器应重新检查其设备枚举、驱动与执行身份并重新验收，
不能照抄 device 2 即宣称使用软件渲染。已通过的旧 LIBERO 两源仍保留其原执行绑定。

## 验证状态

首条真实软件任务诊断已通过：LIBERO-90 关抽屉 1/1、71 个原始 float64 动作与
72 帧观测，原生成功及独立原动作审计通过。实际渲染器为
`llvmpipe (LLVM 15.0.7, 256 bits)`，vendor Mesa，CUDA 设备数为 0。
原始记录在 `.local-data/validation/libero-suite-renderer-diagnostic-20261024-v2/`。
此前 `CUDA_VISIBLE_DEVICES=-1` 的 v1 失败记录保留，未改上游源码规避断言。

上述诊断保留，不计入正式门禁。执行树 `3ff6bc4` 在完整来源清单和当前 provider
身份下分别完成每项 2 条小批，再使用新输出目录完成每项 20 条正式重放：

| 来源 | 正式成功／候选 | 原始 float64 命令 |
|---|---:|---:|
| goal / stove | 20 / 20 | 1,570 |
| 90 / close top drawer | 20 / 20 | 1,262 |
| object / salad dressing | 20 / 20 | 2,504 |
| 10 / book into caddy | 20 / 21 | 3,546 |

正式批共 80 条成功／81 个候选、8,882 条原始命令和 17,924 个 RGB 相机观测样本；
小批的 8 条单独保留，不重复累加成独立源数。book 任务 candidate-000004 对应
源 demo_46，在原命令耗尽时未达到当前原生成功，按
`source_actions_exhausted_without_native_success` 拒绝；没有修改动作、阈值或中途恢复状态。

逐条原动作审计核对完整源 SHA、dtype／数值、规范源家族、划分及 T+1。
独立审查另外核对源初始物理状态（最大误差小于 1e-10）、模型 XML 摘要、20 Hz
实际时间、两路 128×128 RGB 和每条实际 llvmpipe／CUDA 0 事实，80 条均通过。
原始批次、候选失败账本、三类审计和冻结摘要在
`.local-data/validation/libero-suites-20261024-v1/`，精简入口见
[跨 suite 验收记录](../validation/validation-generation-libero-suites-20261024.json)。

本单元冻结前及同步主线 `79214df` 后均通过完整 CPU 回归 976 项和前端构建；
门禁身份核对结果记录在上述 JSON。旧 130 项配方与 11 个 provider
身份不受新增 provider 影响。新增四项通过本次真实证据开放，剩余 124 个 LIBERO
来源的元数据研究不构成接入或验收；有限重放也不代表新场景扩增或训练收敛。
