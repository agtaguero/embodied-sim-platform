# Simpler 原生 Octo 接入进度

当前为开发准备，不授予原生评测准入。环境安装正在进行；权重安装、模型前向、
原生闭环、生命周期、前端与完整回归尚未完成。独立策略通信及原生 evaluator 调用基础已实现，
目前仅有控制面/传输测试证据，不能授予模型或基准准入。

## 固定来源与独立环境

Simpler revision `eddb5690749a1e34267807c0f7b5eede323918d7` 的 README
明确指定 Octo 1.0 commit `653c54acde686fde619855f2eac0dd6edad7116b`。
保留 `.runtimes/envs/simpler` 模拟器环境，策略单独安装到
`.runtimes/envs/policy-octo`，源码为 `.runtimes/sources/policy-octo-source`。
两者不共用 site-packages；策略环境不导入 ManiSkill2/SAPIEN。

[`source.json`](../config/runtime-specs/policy-octo/source.json) 固定公开来源及逐文件摘要：

| 输入 | revision | 范围 |
| --- | --- | --- |
| rail-berkeley/octo-small | `03d88976c54a58e10480d2043a8c762b35bc2611` | 270000 checkpoint，共8文件 |
| rail-berkeley/octo-base | `39d6c88fdbbcf6f841481a7d732f68c612d04609` | 300000 checkpoint，共8文件 |
| google-t5/t5-base | `a9723ea7f1b39c1eae772870f3b547bf6ef7e6c1` | config、tokenizer.json、spiece.model |

两个 checkpoint 的原生配置均使用 `HFTokenizer(t5-base)`，`encode_with_model=false`，
因此只安装三份 tokenizer 输入，不安装无关的 T5 模型权重。
模型下载优先已有文件/Hub缓存，缺失才联网；逐文件校验大小及 LFS SHA256/Git blob SHA1。
既有内容损坏或目标路径穿越软链接会报错，不自动覆盖。

依赖锁包含100个包，使用工程 CPython 3.10.12；JAX 0.4.20、CUDA jaxlib 0.4.20、
Flax 0.8.1、TensorFlow 2.15.0。原始旧依赖范围会选择不兼容的新 Orbax/TensorStore
及 cuDNN 9，因此固定 Orbax 0.4.4、TensorStore 0.1.45、cuDNN 8.9.7.29。
依赖解析成功不代表 GPU 运行兼容；真实导入与前向仍待验证。

```bash
bash scripts/setup/setup_octo.sh
# 安装完成后，在工程运行环境变量下获取固定公开模型与tokenizer：
source scripts/lib/runtime_paths.sh
sim_platform_runtime_environment "$PWD"
.runtimes/envs/policy-octo/bin/python scripts/setup/setup_octo_models.py octo-small octo-base t5-base
```

安装脚本先使用现有缓存安装助手；只有明确缺失安装包才进入联网路径。
源码必须已在固定 revision，安装器不自动切换或覆盖源码。

## 原始策略边界

[`vla/octo.py`](../local_platform/vla/octo.py) 直接加载上游 `OctoInference`，
仅省略 `simpler_env/__init__.py` 的模拟器注册导入；子模块仍从干净固定源码正常加载。
原生 TensorFlow Lanczos3 图像处理、JAX RNG、历史帧、4步预测/1步执行、
动作集成、RPY转轴角与夹爪处理都由上游代码负责。
当前只登记 WidowX Bridge，不把 LIBERO 微调权重或其他机器人强行接入。

上游 checkpoint 中的字面 tokenizer 名称 `t5-base` 通过独立
`.cache/huggingface/octo-native` 快照映射到固定 revision。缓存内三份小文件逐字节核验，
不改写 checkpoint config 或共享 Hub 的 main 引用；推理设置 offline。
加载前检查源码版本、checkpoint 和 tokenizer 当前内容，不以安装报告代替字节核验。
这只是加载入口，尚无真实推理验证，不宣称与原生输出等价。

## 当前证据

证据根 `.local-data/maintenance/native-modules-20261108/simpler-native/`：

- `octo-bridge-native-invocations.json`：用原脚本的 shell 变量/循环展开并用原始参数定义解析，
  Python执行器替换成只打印argv的函数，没有运行模型或模拟器。
  共4任务×2权重×3策略RNG（0、2、4）=24次独立调用，每次原生episode范围[0,24)，
  合计576例；保留脚本调用顺序、机器人、场景、四元数和全部参数，不把策略RNG当环境seed。
  三个桌面任务原生horizon=60，茄子入篮任务=120；控制5Hz、仿真500Hz。
  这是锁定脚本的静态协议证据，不是已完成576例评测。
- `compile-offline.log`：缓存缺失；`compile-online.log`：旧栈依赖冲突，未安装。
- `compile-online-fixed.log`、`compile-cudnn8.log`：兼容约束解析；
  `compile-final.log`：最终锁使用已有元数据离线生成。
- `install-octo.log`：仍在下载缺失安装包，尚未报告安装完成。
- `model-setup-final.log/xml`：7项定向测试通过，包括缓存优先、摘要拒绝、路径边界、
  私有 tokenizer 映射不覆盖、策略加载不执行模拟器初始化。此前5项为重叠覆盖。
- 两个真实源码 checkout 的版本及干净状态检查通过；非模型前向或原生闭环。
- 两轮测试临时目录已核验无引用后清理27文件、90,112字节；日志与逐文件清单保留，
  清单 `../octo-model-setup-completed-tests-files.jsonl.gz`（相对本证据根）。

后续先完成环境/权重和最小前向，再接独立策略通信及原生 evaluator；
保留脚本定义的任务、场景、初态、相机、控制频率、horizon、seed及统计。
不采用上游 `OctoServerInference` 的远程公共服务入口：该入口对 WidowX 明确
抛出未实现异常，也不能保持本机固定版本与独立执行身份。

## 独立进程调用基础（2026-11-09）

[`native_policy_rpc.py`](../local_platform/native_policy_rpc.py) 提供单连接、顺序调用的本地
Unix socket 通信，仅传送原生 `reset`、`step`、`visualize_epoch` 的参数与返回值。
数值数组保留dtype、形状及原始字节，图像不压缩、不补图、不缩放；不使用pickle或动态远程导入。
就绪检测不发送warmup或reset，异常保留原始traceback并终止该策略流，不重试不确定推理调用。
256MiB消息上限用于原生回合末动作图；超限为执行异常，不改变回合或录像配置。

[`octo_worker.py`](../local_platform/vla/octo_worker.py) 每调用创建一个原始Octo实例。
[`simpler_execution/worker.py`](../local_platform/simpler_execution/worker.py) 在模拟器环境中
直接运行原始 `get_args()` 和 `maniskill2_evaluator()`，仅将模型对象替换为上述代理。
控制模式、原生环境/相机、初态、循环、终止、成功及视频/动作图均仍由原始代码执行；
保持main_inference的输出checkpoint标签处理，不引入平台评测循环。
仅在原生返回全部布尔案例后写结果；异常或缺少案例不写成功结果。

调用构造的24组完整argv及顺序与此前原脚本捕获逐项一致，
`native-invocation-parity.json` 记录对照；自定义次数只允许从episode零开始的1..24例，
不改变任务原生horizon。模拟器独立解释器的worker `--help` 导入通过。
通信/原生委托定向组13 passed；最终原生委托4 passed为重叠覆盖，不相加。
证据 `policy-rpc.*`、`native-foundation.*`、`native-invocation-final.*`；
12个无引用临时fixture文件、8192字节已清理，清单
`../octo-native-foundation-completed-tests-files.jsonl.gz`。
这些测试使用控制面fixture，不是Octo模型前向或真实模拟器闭环。
