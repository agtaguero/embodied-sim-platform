# Simpler 原生 Octo 接入进度

当前不授予原生评测准入。独立策略通信、原生 evaluator 委托、冻结预检、队列与生命周期、
前端入口和按尝试查看日志已接入，并有控制面/传输测试及部分真实浏览器证据。
独立 Octo 环境及两个 checkpoint 已安装，small 的真实前向、独立通信对照和四任务各一例
原生闭环已完成；base 的接口对照和四任务各一例原生闭环也已完成。
两个权重的运行、完成状态已在浏览器核对，small 案例录像已实际播放。
24次原生调用、576例完整回归已完成，零执行异常，576段录像完整读回。
RNG2跨进程严格动作比较存在差异，原生直接重复也存在差异；同实例RPC的
small/base × RNG2/4四项逐值对照通过，但不能替代独立进程重复性验证。
下文带日期的早期状态是开发记录，最新状态见
[模块进度](../progress/native-modules-progress.md)，不能将接口已接入当作模型或基准验收通过。

真实策略对照入口为 `scripts/validation/validate_octo_policy_transport.py`，复用四项已保存
首帧。它依次加载原生直接调用与平台独立 worker，核对输入摘要、初始 RNG、连续历史帧、
reset 及原始/处理后动作；严格保存数值差异，不放宽容差。Octo-small 的 GPU 对照已覆盖
四项首帧、每条路径12次推理，原始和处理后动作逐值一致；
这只证明本组输入/seed 的传输一致，不授予原生闭环或完整评测资格。

## 固定来源与独立环境

### 已完成运行与发布参考的边界

完整运行的原生输出、案例/录像/动作图关联及全部43,776帧读回见维护目录
`native-modules-20261108/g1-simpler-full-readback.json`。固定版本的
[原始脚本](https://github.com/simpler-env/SimplerEnv/blob/eddb5690749a1e34267807c0f7b5eede323918d7/scripts/octo_bridge.sh)
规定四任务、两个权重、策略RNG 0/2/4、每次24例，本次覆盖这一范围。
[原始参考表](https://github.com/simpler-env/SimplerEnv/blob/eddb5690749a1e34267807c0f7b5eede323918d7/simpler_env/utils/metrics.py)
中的 `SIMPLER_PERF` 是仿真参考；不使用 `REAL_PERF` 的真实机器人成绩作为仿真基线。

| 任务 | small 本次成功/72 | small 发布参考 | base 本次成功/72 | base 发布参考 |
| --- | --- | --- | --- | --- |
| 勺子放毛巾 | 33（45.83%） | 47.2% | 6（8.33%） | 12.5% |
| 胡萝卜放盘子 | 7（9.72%） | 9.7% | 7（9.72%） | 8.3% |
| 叠方块 | 2（2.78%） | 4.2% | 0（0%） | 0% |
| 茄子放篮子 | 39（54.17%） | 56.9% | 32（44.44%） | 43.1% |

这是来源明确的并列表，不是同身份官方成绩复现。原始加载器按模型名从HF加载，
未固定revision；发布表未提供checkpoint、资产和运行环境摘要，不能证明与本次身份相同。
本次独立进程重复性也尚未通过，不能用接近参考值代替流程等价验证。
`g1-simpler-published-reference-review.json` 保存静态提取、来源摘要及缺口，
`published_reference_exists=true` 与 `official_score_comparable=false` 分开记录，
不修改既有封存结果或授予官方资格。

Simpler revision `eddb5690749a1e34267807c0f7b5eede323918d7` 的 README
明确指定 Octo 1.0 commit `653c54acde686fde619855f2eac0dd6edad7116b`。
保留 `.runtimes/envs/simpler` 模拟器环境，策略单独安装到
`.runtimes/envs/policy-octo`，源码为 `.runtimes/sources/policy-octo-source`。
两者不共用 site-packages；策略环境不导入 ManiSkill2/SAPIEN。

[`source.json`](../../config/runtime-specs/policy-octo/source.json) 固定公开来源及逐文件摘要：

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
依赖解析成功本身不代表 GPU 运行兼容；本机真实导入、small 前向和四任务开发闭环已另行验证。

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

[`vla/octo.py`](../../local_platform/vla/octo.py) 直接加载上游 `OctoInference`，
仅省略 `simpler_env/__init__.py` 的模拟器注册导入；子模块仍从干净固定源码正常加载。
原生 TensorFlow Lanczos3 图像处理、JAX RNG、历史帧、4步预测/1步执行、
动作集成、RPY转轴角与夹爪处理都由上游代码负责。
当前只登记 WidowX Bridge，不把 LIBERO 微调权重或其他机器人强行接入。

上游 checkpoint 中的字面 tokenizer 名称 `t5-base` 通过独立
`.cache/huggingface/octo-native` 快照映射到固定 revision。缓存内三份小文件逐字节核验，
不改写 checkpoint config 或共享 Hub 的 main 引用；推理设置 offline。
加载前检查源码版本、checkpoint 和 tokenizer 当前内容，不以安装报告代替字节核验。
加载入口本身不授予等价性；已执行的真实对照范围和限制见文末。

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

[`native_policy_rpc.py`](../../local_platform/native/policy_rpc.py) 提供单连接、顺序调用的本地
Unix socket 通信，仅传送原生 `reset`、`step`、`visualize_epoch` 的参数与返回值。
数值数组保留dtype、形状及原始字节，图像不压缩、不补图、不缩放；不使用pickle或动态远程导入。
就绪检测不发送warmup或reset，异常保留原始traceback并终止该策略流，不重试不确定推理调用。
256MiB消息上限用于原生回合末动作图；超限为执行异常，不改变回合或录像配置。

[`octo_worker.py`](../../local_platform/vla/octo_worker.py) 每调用创建一个原始Octo实例。
[`simpler_execution/worker.py`](../../local_platform/simpler_execution/worker.py) 在模拟器环境中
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

## 原生首帧与安装缓存修正（2026-11-09）

首帧诊断首次因缺少matplotlib而在原生evaluator导入阶段失败，日志
`first-camera/native.log`保留。原始visualization还依赖mediapy；新增固定
`evaluation-requirements.in/lock`及 `bash scripts/setup/setup_simpler.sh --evaluation-only`。
安装器先检查缓存，只在明确缺包时联网；默认完整安装也使用同一缓存助手，editable构建
使用本环境已有构建工具且不联网。实际新增27包，numpy 1.24.4、scipy 1.10.1、
Pillow 12.3.0、SAPIEN 2.2.2、Gymnasium 0.29.1均保持原值。

新目录 `first-camera-retry` 的原始evaluator初始化和reset成功，随后在第一次策略step
保存图像并主动结束诊断，没有发出任何动作。叠方块任务、WidowX、3rd_view_camera，
uint8 RGB 480×640×3，画面已目视检查。它仅证明此任务首帧可取得，不是模型或回合成功。
`evaluator-runtime-imports.json`核验导入仅来自本模拟器环境及其固定源码，没有导入TF/JAX/Octo。
首帧NPY/PNG保留供后续真实模型前向使用。宿主PATH没有ffmpeg；本环境已有
imageio-ffmpeg 0.5.1的4.2.2静态编码器，后续须固定其摘要与原生录像调用路径，不能跳过录像。

安装器定向4 passed（42 deselected）；32个无引用fixture文件、131,072字节已清理，
清单 `../simpler-evaluator-setup-completed-tests-files.jsonl.gz`。`install-evaluator.log`
记录真实缓存优先安装；`compile-evaluator-offline.log`保留mediapy元数据缓存缺失原因。

随后发现uv缓存以外的wheelhouse保留了可兼容旧JAX的6个CUDA大包，约1.75GB。
原Octo安装尚未向site-packages写入任何依赖；先在独立候选锁中离线验证100包解析，
再核对本任务uv PID身份并发送SIGINT，原会话明确退出130。
新锁仅改变cuBLAS、cuFFT、cuSOLVER、cuSPARSE、NCCL、NVRTC六个版本，复用
`.cache/wheels/robodojo-pi05`中的安装包；这不是跨环境引用，安装仍使用copy模式。
缓存目录不存在时可联网获取同一固定版本。编译输出中可选本地find-links移交安装器按存在性添加，
锁文件保留JAX官方wheel索引，不绑定其他机器未必存在的本机缓存目录。
证据 `octo-cache-candidate-comparison.json`、`octo-install-cached-replan.json`、
`compile-cache-reuse.log`；新安装 `install-octo-cache-reuse.log`仅需下载cuDNN 8和TensorFlow，
当前尚未完成或执行模型前向。候选dry-run曾因未带JAX专用索引失败，最终锁已保留该索引。

## 录像工具及其余任务首帧（2026-11-09）

共享工具绑定收口至 `local_platform/native/runtime_tools.py`，RoboDojo保留原入口并将
共享实现纳入冻结摘要；后续RoboDojo执行仍须重启服务、重新冻结，不能复用旧身份。
Simpler固定本环境imageio-ffmpeg 0.5.1内的4.2.2-static编码器，SHA256为
`700073daef5c23bbcb18c2eae60553a454a5221ec19b4a88c8c367a664671a7c`。
安装器只创建缺失的相对 `bin/ffmpeg` 入口，拒绝外部二进制、外部bin目录或被替换内容；
执行worker只将此已验证目录加入自己的PATH，不修改宿主PATH或借用其他环境。

`native-tools.json`记录真实绑定，`robodojo-shared-tools-recheck.json`核验原RoboDojo绑定不变。
原生 `write_video` 对同一真实首帧重复3次写入H.264、640×480、5fps，随后完整解码3帧，
见 `native-video-smoke.json`；这是编码器诊断，不是评测录像或任务成功。
共享工具/预检/调用/安装定向49 passed（13 deselected），日志 `shared-native-tools.log/xml`；
168个无引用fixture文件、17,494,016字节已清理，清单
`../shared-native-tools-completed-tests-files.jsonl.gz`。

其余carrot、spoon、eggplant三任务也分别由原始evaluator完成初始化并取得首帧，
各自在第一次策略step保存图像即结束，没有发出动作。四任务均为原生uint8 RGB 480×640×3，
桌面任务使用widowx，水槽任务使用widowx_sink_camera_setup；相机均为原生3rd_view_camera。
三个新增画面已目视检查，分别保存在 `first-camera-carrot/spoon/eggplant`，
原始报告、日志和NPY供后续真实策略对照保留。仍不等于任何模型闭环或正式评测通过。

## 版本化方案与原生调用合同（2026-11-09）

新增 `simpler-octo-bridge.v1`：4任务×2固定权重×3策略RNG×24原生episode ID，
共576例、24次独立进程调用。桌面/水槽分别保持60/120步、5Hz控制、500Hz仿真。
自定义仅开放次数和策略RNG，次数为从episode 0开始的1..24例前缀。
策略RNG每次调用只初始化一次、跨回合连续，不作为环境reset seed或按episode递增。
合同保留原脚本桌面/水槽、seed/权重/任务调用顺序，重试从首例和新策略实例开始。

协议记录相机、TF缩放、历史/chunk/集成、ee_align2旋转、夹爪、终止及统计口径；
20个锁定源码文件逐项摘要匹配，见 `protocol-source-inspection.json`。
这不代表执行等价或官方成绩。前端允许保存/复制方案和任务集，显示接入验证中，
不开放执行链接。ManiSkill文字区分26组单回合开发冒烟与完整验收。

后端定向123 passed（1 warning），`protocol-plan-final.log/xml`；最终合同子集7 passed
为重叠覆盖，`contract-final.log/xml`。前端23 passed，`protocol-web-final.log`，
生产构建通过，`protocol-web-build.log`；已有大chunk提示保留。
首轮旧目录数量及前端文案断言失败已修正，失败日志保留。未做本单元真实浏览器验收、
Octo前向或闭环。160个无引用fixture文件36,143,104字节已清理，清单
`../simpler-protocol-completed-tests-files.jsonl.gz`。

共享工具/planner身份改变后，确认隔离数据库无活动运行，再停止旧服务并启动第9轮，
见 `api-server-restart-9.json` 和 `../robodojo-live-server-9.log`；后续须新冻结，旧记录不改写。
环境安装与RoboDojo资产下载仍进行中；G1及依赖链未验收，暂不合入main。

## 独立进程监督与案例证据（2026-11-09）

新增双进程监督，复用OwnedProcesses的启动门、PID身份和进程组回收；先等待Octo原子发布
就绪记录，再启动原始evaluator，未发送任何探测推理/reset。短私有Unix socket目录避开
Linux路径长度限制。策略随最终RPC关闭正常退出；两进程均成功退出且完成回收后才收集结果。
取消、启动/总时限、日志预算或任一进程非零退出均保留执行异常，不伪造任务失败；
回收异常向上传递以阻止过早释放容量。具体队列/冻结接线仍待完成。

结果收集核对调用身份、完整布尔结果与原生均值，按原生episode ID关联唯一录像及动作图，
拒绝缺失、重复、成功状态不一致或外部软链接。保存各文件摘要；动作图不冒充可读回轨迹，
录像完整解码另行验证，当前collector不自行标记已解码或官方成绩可比。

定向35 passed，`supervision-host.log/xml`，包括真实子进程与通信fixture，非模型验收。
首轮沙箱socket受限，测试未完成并退出130，`supervision-tests.log`保留；宿主限时测试退出0。
清理两轮无引用fixture 254文件、892,928字节，
清单 `../simpler-supervision-completed-tests-files.jsonl.gz`，日志/JUnit保留。
Octo环境安装与RoboDojo第六轮资产下载仍有实际I/O，未重复启动。

## 冻结预检基础（2026-11-09）

新增无GPU的输入冻结：核对两个独立解释器、Python基座、固定依赖、sys.path、editable
模块实际解析位置及本环境metadata；拒绝其他环境/源码映射。读取当前模型和tokenizer字节，
安装锁持有时立即拒绝，不把旧installation报告当当前证明。固定原生源码、实际资产、SAPIEN、
编码器及执行实现摘要；其余依赖绑定安装metadata，明确不是整个venv/操作系统逐字节审计。
原生worker显式绑定当前ManiSkill2_real2sim/data，避免继承外部资产环境变量。

文件/树/驱动身份助手由ManiSkill提取为共享 `native_input_identity.py`，其内容核验行为不变，
ManiSkill冻结将新共享实现纳入摘要，后续仍需重启隔离服务并生成新身份。
预检/原生委托定向最终21 passed，`preflight-final.log/xml`；此前16项为重叠覆盖。
真实Simpler环境50项固定依赖检查通过、65项已安装metadata及两处editable源码位置已记录，
`preflight-simulator-runtime.json`。这不是Octo环境完成、模型前向或整个执行准入。
清理两轮fixture 360文件、1,921,024字节，
清单 `../simpler-preflight-completed-tests-files.jsonl.gz`。模型安装尚在进行，冻结/队列接线未完成。

补充拒绝源码目录软链接后，最终覆盖22 passed（`preflight-canonical.log/xml`），包含上述21项；
新增一轮fixture 221文件、1,220,608字节已清理，
清单 `../simpler-preflight-canonical-completed-tests-files.jsonl.gz`。服务第9轮尚未为本次共享预检实现重启。

## 队列、生命周期与真实前端（2026-11-09）

SimplerExecutionService复用共享原生账本/API，接入Manager容量租约、取消、清理、显式重试、
父任务删除与子记录保护。每配置/策略RNG创建独立调用，重试从episode 0和新策略开始。
结果保留原生成功口径，按case ID提供3rd_view_camera录像并在读取时核对摘要。
执行仍标记原生资格未验证，不将固定输入检查等同于模型或官方流水线通过。

共享前端新增Simpler页，方案入口指向当前预检；参数和案例清单明确区分策略RNG与环境seed，
原生episode ID独立展示。结果展示最终done成功率，不混用ManiSkill的success_once/success_at_end。
核验环境未完成时保持创建禁用；实际浏览器发现100包错误列表过长后，改为总数及前6项示例。

队列/API/生命周期/预检定向110 passed（1 warning），`service-tests.log/xml`；
结果类型标记后的服务子集5 passed（`service-final.*`）和提示修正后预检11 passed
（`preflight-ui.*`）为重叠验证。前端40 passed（`service-web-tests.log`），固定参数表改动后
方案详情11 passed（`plan-detail-ui.log`）；生产构建通过（最终 `service-web-final-build.log`），
保留已有chunk大小提示。测试只使用控制面fixture，不授予模型资格。
已确认进程退出后清理957个fixture文件、58,040,320字节，
清单 `../simpler-service-completed-tests-files.jsonl.gz`，日志/JUnit保留。

隔离服务无活动任务时依次重启第10/11轮；当前第11轮加载最新实现，日志
`../robodojo-live-server-11.log`。真实前端新建开发方案
`pp-e74956b7327744c1958079ec958d022d`：8配置×1例、策略RNG 0，共8例，明确自定义。
已核对创建、案例ID语义、空列表、预览加载及预检失败/禁止创建；1280×900与390×844
截图和DOM检查无重叠，窄屏scrollWidth=390。记录 `frontend-service-check.json`，
截图 `frontend-preflight-desktop.png`、`frontend-preflight-narrow.png`、
`frontend-preflight-narrow-controls.png`。全页截图能力失败，改为实际视口截图并滚动检查底部。
未验收浏览器缩放、Simpler运行/完成状态或模型闭环；本方案不是576例全量验收。

为并行获取固定模型文件，复用OFT环境中已有的huggingface-hub 0.36.2作为独立下载工具，
不修改OFT环境、不向Octo添加任何库路径引用。`model-download-tool.json`记录用途，
`install-octo-models.log`记录缓存优先下载。T5 tokenizer三个固定文件和私有离线映射已完成，
两个checkpoint仍在下载；Octo执行环境仍由自己的100包锁独立安装。RoboDojo第七轮下载继续。

## 当前环境与首次真实策略对照（2026-11-09）

缓存续装第2轮完成：100个锁定依赖加独立 editable Octo，共101个distribution；
`uv pip check`通过，`-I`路径检查未引用其他venv且user site关闭。首次检查因未指定项目
缓存而被沙箱只读目录拒绝；指定`.cache/uv`后通过，未写用户缓存。
证据 `octo-installed-isolation.json`、`octo-installed-pip-check-project-cache.log`。
Small 固定8文件完成，安装清单SHA为
`9051e704f0b29de3007b8cdaeb4d25ee2f9f80d77e921e6a70790b27a5350a01`；base仍在断点下载。

`octo-small-transport-1/summary.json`记录真实GPU对照通过：seed0，四项原生480×640首帧，
每项两次连续推理、reset后再一次，共12次/路径。原生direct与独立worker的初始RNG、
原始动作和处理后动作逐值一致，无容差、额外warmup或推理重试；两组进程均已回收。
保留首次真实对照的小型输出和日志供后续原生闭环比较；尚未执行base、其他seed或闭环。

## 四任务首次原生闭环（2026-11-09）

前端创建方案 `pp-9bc6cf9784ac4c12a356cc2140800d43` 和执行
`spl-7725f15338224c979ab30e765cfb4f2c`：small、策略RNG 0、四任务各取原生episode 0，
显式自定义子集，保留原生horizon、频率、场景和动作处理；每配置墙钟预算600秒。
批量入队后四项均正常完成，执行异常0：积木/胡萝卜原生失败，勺子/茄子原生成功。
三个桌面任务各60步，茄子120步；共300步。未因提前观察到成功而截断原生循环。

`small-four-case-execution.json` 保存控制面结果，`small-four-case-readback.json`
核对原生结果、连续步号和对应录像摘要；四份640×480、5fps录像完整读回，共304帧，
各为步数+1。未改写封存结果的读回标记。全部登记进程组已退出，
`small-four-case-cleanup.json` 保留确认；四例作为当前开发证据保留，无重复大数组副本。
实际浏览器1280×900核对结果和勺子案例录像，播放后readyState=4，时长12.2秒；
截图 `small-four-case-browser.png`。未将初始preload=none时的未加载状态判作录像失败。

base第4轮断点下载完成，固定8文件安装清单SHA为
`534bf7112893678a0bb8a7139c2955ddf0d22bf77d4a33ec649708416d705f90`，
见 `install-octo-models-4.log`。接口对照首次命令参数格式错误，未启动模型；
改为重复 `--input-directory` 后开始真实对照。安装完成不代表base模型或闭环已通过。
上述4例不是576例全量验收，也不是可与官方成绩比较的结果。

base对照 `octo-base-transport-1/summary.json` 随后完成：四任务、seed0、每路径12次调用，
原始/处理后动作逐值相同，差异为空；`cleanup-check.json`确认两个进程组均退出。
前端方案 `pp-6213d3f1b1fc4d618524ffa4e7c5454c`、执行
`spl-1b4bbee890f44d5d8c46fc4f625d49ce` 采用相同的四任务首回合开发范围和600秒预算。
四项均正常完成，茄子任务成功，其余三项任务失败，执行异常0。300步、304帧，
原生结果/步号/四份录像完整解码与摘要核对通过，封存结果未改写。
`base-four-case-{execution,readback}.json`、`base-four-case-browser.png` 保存证据；
进程回收见上级 `current-closedloops-cleanup.json`。其他RNG、完整576例与官方比较仍待验收。
