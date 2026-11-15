# native-modules-progress · 阶段记录 1

[返回章节索引](../native-modules-progress.md)

## 当前任务与顺序

用户于 2026-11-08 要求以持续 goal 完成：先收尾运行环境整理，再完成评测模块，
汇报第一阶段关键结果后直接继续数据合成模块，不等待新的开始指令。
本文件是接续入口；历史验收记录不代表新版已经通过。
用户随后说明休息期间继续推进，不询问或请求新增授权；不可恢复删除仍保留待确认，
不因此停止其他开发、验证和本地版本管理。

2026-11-10用户要求另开窗口并行修改G2，原窗口维持G0/G1推进。合成开发归属独立
`codex/native-synthesis` worktree，详细要求和隔离边界见
[合成交接](../../records/2026-11/native-synthesis-handoff.md)。此后本窗口不重复实施G2；最终集成与验收仍需
覆盖完整目标。G2进度由新窗口写入其`docs/native-synthesis-progress.md`。

开发期间仅执行必要单元、接口和小规模原生验证。全部代码完成后再统一大规模
回归；正式评测计划和合成作业必须通过真实前端创建。完整性校验保留，但避免
重复扫描、宽泛异常吞错及无依据的复杂抽象。禁止自动更换或降级驱动。
永久删除无法正常恢复的数据，必须先给用户具体范围并取得确认；等待期间继续
不依赖删除的工作。此前允许清理历史数据的约定不替代本轮具体删除确认。

## 接续摘要（2026-11-13，完整队列已恢复，ManiSkill全部动作读回对照通过）

本节是当前接续点，下文历史PID、失败与待办保留原时间范围。
分支`codex/native-evaluation`，产品修复e4d8a50、共享测试夹具修复e1a33e3；
main仍为237c458。原生完整验收尚未完成，不合入main、不推送、不删除在用分支。
逐项剩余范围见[新版评测验收清单](../../guides/native-evaluation-acceptance.md)。

- RoboCasa动作、chunk传输和摘要均保留原生float64；17文件429项相关测试通过，
  阈值负对照确认旧float32路径确实能翻转原生控制命令。共享RoboTwin编码未改。
- 首轮完整回归8183通过/1失败，原因是共享测试夹具仍用旧编码；修正后7项局部通过，
  随后独立完整重跑为**8184通过、0失败、1收集跳过、3警告，911.76秒**。
  控制环境无Torch的LIBERO模块复用独立环境2项补验；已核对该模块及相关LIBERO
  源码自448494d无变化。前端未改，保留3093cbc的295项、构建及真实浏览器证据。
- 等RoboTwin首项自然完成后切换服务；新模型`db21bbda04ef4ee3`通过真实前端重新验证，
  READY、action_dtype=float64、50×12。新binding身份`cc40b66145146a5b532a8d5db1beed182c9f98bcc50189ae9ce9836cd8c39a00`；
  环境、权重、驱动未修改。旧资格未回写。
- 新身份GPU图对照6次真实前向，原始float64输出逐字节相同，最大差0、输入9叶和RNG相同。
  仍是共享一次权重加载的图对照，不能替代独立完整模块/跨进程等价；此前独立GPU
  原生重复差异尚未解释，官方流程资格仍为NOT_VERIFIED。
- 前端创建的两任务闭环`rcs-50646e6d904c40dea05cc40f23bf5073`，
  run`e5db83e6335e4f6b`已完成：CloseBlenderLid、CloseToasterOvenDoor各1例、seed7、
  原生horizon900/450；任务成功0，执行异常0，清理完成。两段录像677帧独立完整读回。
  这不是完整评测或成功率达标声明。
- 新pretrain/target各2500例方案均经前端创建与冻结，ID见下表。首次与RoboTwin、
  RoboDojo恢复同时发起预检，05:27:49服务被systemd-oomd终止（峰值44.8G、swap837.8M）；
  四项均未入队。退出后只读DB确认无queued/running，已用相同配置恢复服务，
  改为前端逐基准串行提交并核对内存；四组已全部成功入队。未关闭系统保护、修改环境或弱化身份校验。
- 本轮完整重跑临时目录已按逐文件清单清理：61773文件、2427软链接、8FIFO，
  普通文件路径字节844205968；原始日志、JUnit、清理账本保留。正式数据与缓存未删除。

最新证据：[完整队列恢复](../../validation/validation-evaluation-queue-restored-20261113.json)、
[float64资格、全量回归及闭环](../../validation/validation-robocasa-float64-requalification-20261113.json)。
RoboTwin/RoboDojo冻结定义与维护前逐项相同，原墙钟/日志预算全部核对；已完成首100例不重跑。
历史维护准备见[队列排空记录](../../validation/validation-robocasa-precision-maintenance-20261113.json)，
不能把其“尚未重启/尚未资格验证”当作当前状态。

| 单元 | 已取得证据 | 尚缺内容 |
| --- | --- | --- |
| G0 环境整理 | 6文件a2d11ce、环境分层/OFT独立转换/缓存优先已有记录 | 整条分支最终验收合入 |
| G1 平台与前端 | 当前8184项平台回归、295项前端与构建、真实浏览器多尺寸证据 | 完整原生验收与最终集成 |
| LIBERO | 旧π0.5完整2600例读回、三模型有限前向对照 | 旧执行使用双GPU；OFT/GR00T的20并行环境与策略超单卡，完整200例失败；不能称GPU0验收通过 |
| RoboTwin | 新身份adjust_bottle两条件200例，clean99/100、randomized80/100；零执行异常、200录像完整读回 | 剩余98配置完整结果及全10000例汇总，原生资格验收 |
| RoboCasa | float64资格、6次图对照、2例闭环与录像读回 | 新pretrain/target各2500例；独立GPU差异和官方等价 |
| ManiSkill / SimplerEnv | 520/576例、零执行异常、1096录像读回；ManiSkill全部26绑定35,800步独立原版CLI轨迹及统计精确匹配 | ManiSkill无同身份官方发布分数；Simpler独立数值差异仍未解决 |
| RoboDojo | 驱动580.178.04/Isaac Sim5.1不变，资产身份已核验，旧2配置100例读回 | 162配置6300例完整结果、跨进程差异及资格汇总 |

当前服务`sim-platform-g1-server.service`，恢复后PID1219787、日志server-36，
显式CUDA_VISIBLE_DEVICES=0、MUJOCO_EGL_DEVICE_ID=0；实际状态以API和systemd为准。

| 执行 | ID | 恢复预算与当前状态 |
| --- | --- | --- |
| RoboTwin 10000例 | rws-1e7929a553e3463894c0e930808c9041 | 14400秒/8MiB；当前2完成、1运行、97排队，已完成200例 |
| RoboDojo 6300例 | rdj-eccba66f3d8c4099aff7773cbabc30a8 | 86400秒/128MiB；162项已恢复排队，原预算已核对 |
| RoboCasa pretrain 2500例 | rcs-fe65e9ec05e14eb6a395fc9dd4b1f9a0 | 604800秒/8MiB；已排队，run `ffe66693fea6405a` |
| RoboCasa target迁移2500例 | rcs-4a072a6e976847d8b6225f0d93463db5 | 604800秒/8MiB；已排队，run `7ec9e2f733b34d61`，不是目标域微调成绩 |

99+162个维护取消尝试全部保留，重试只针对这些未完成配置，首项100例不重跑。
对应冻结身份未引用本次修改文件。RoboTwin、RoboDojo和新RoboCasa只读读回监测均已运行；不得把提交中、
READY或局部读回写成全量通过。新RoboCasa计划为pp-fde1e6bb2b0141db9ad536062275fb28
和pp-aba5533cfa8f4f289a5fd91618aebed4，模型均为新资格。
维护目录`.local-data/maintenance/native-modules-20261108/maintenance-window-20261113/robocasa-action-precision/`
保存绑定、切换、预检失败、回归、读回及恢复材料；数据根仍为`robodojo-live`。
历史不可恢复删除尚未取得本轮范围确认，继续保留，不发起问题。

ManiSkill补充核验已完成：CPU两份官方Actor在全部真实观测上逐值一致，但与录制GPU动作
最大差1.25e-6；随后GPU0重载全部26检查点，35,800步输出与全部录制动作逐值一致，
最大差0。显式限制Torch分配为卡容量8%、宿主4GiB，不启动模拟器，审计已退出。
CPU差异原记录保留，未用容差判为相同。没有改变官方资格或旧结果，未产生数据副本。
证据：[CPU真实观测对照](../../validation/validation-maniskill-recorded-actors-20261113.json)、
[GPU全部动作对照](../../validation/validation-maniskill-recorded-gpu-actions-20261113.json)。
ManiSkill独立原生流程完整验证已完成：全26绑定、520回合、35,800步、5,320数组及
4,662,260个值精确匹配；原版CLI的初态/reset元数据、物理状态、动作、终止和统计均一致。
520录像与已完整解码的正式录像逐字节相同；全预检前后均与原冻结身份一致。
`sim-platform-g1-maniskill-independent-native.service`已退出0，session3969终态，
invocation eeea6f220ada467fbe2dbc5517255a33，运行26分15秒，内存峰值4.1G、swap峰值0B。
没有升级为官方发布成绩或回写旧资格字段。572个重复参考文件共114,355,922字节已核对
保留副本，但进程3098/3100引用不可读，未执行删除；清单和阻塞原因随证据保存。
工作目录仍为维护窗口下`maniskill-independent-native/`；`final-audit.json`和`postflight.json`
是本轮最终审计，历史首组报告不再代表当前覆盖范围。
证据：[完整独立原生对照](../../validation/validation-maniskill-independent-native-full-20261113.json)。
其他基准的资源和独立前向差异仍按验收清单处理。

RoboCasa补充CPU抽象图检查：原生TrainConfig模型配置与平台MODEL_CONFIG的全部字段相同，
51个bfloat16形状叶生成的StableHLO文本逐字节相同；去噪步数改为11的负向对照能检出差异。
首次lower因JAX重建Observation时使用ArgInfo而触发类型检查，诊断第二版仅在抽象lower时
使用上游提供的类型检查上下文，退出0；没有修改生产代码、环境或官方源码。
这次没有加载权重、真实前向或CUDA编译，不能解释此前独立GPU差异，也不升级官方资格。
证据：[抽象图对照与明确边界](../../validation/validation-robocasa-abstract-graph-20261113.json)。

RoboCasa独立GPU编译诊断已执行原生A/平台两进程，共12次真实前向；实际采样器51叶
权重、输入和RNG均相同，GPU优化前HLO原始文本逐字节相同，优化后72个后端配置中
25处不同（包含Triton GEMM分块选择）。原始float64输出最大差0.0028879343660587198，
两进程各自相同随机键重放均精确相同。现在已观察到具体编译决策差异，但尚未证明
它是数值差异的唯一原因，官方等价不升级。
诊断服务`sim-platform-g1-robocasa-independent-compiler.service`已退出1，session84862终态，
invocation ae9680affc614b7580eafdaf32bfcbd0。两个子进程均退出0；第三个原生B未启动，
原因是其启动前GPU0余量10370MiB低于12288MiB，资源门禁正常停止后续加载。
正式服务PID1219787仍active；未改驱动、生产编译参数或任何冻结结果。
后续控制实验：同GPU/JAX 0.5.3重载原生A的autotune结果，启用require-complete，
再独立运行平台策略比较原始输出与编译结果。相关flags在本机CPU解析通过，GPU重放尚未执行。
诊断脚本、两组实际输出、完整权重摘要、HLO及autotune缓存均在维护窗口
`robocasa-independent-gpu-compiler/`，是后续复现依赖，不清理。
证据：[独立GPU编译差异](../../validation/validation-robocasa-gpu-compiler-divergence-20261113.json)。

RoboTwin首个任务两条件均已完成并由既有监测完整读回：clean99/100、randomized80/100，
共200例、零执行异常、200录像。第三项beat_block_hammer:easy正在推进，原生日志
已记录61回合、约250KiB，尚未发布正式案例结果；页面明确区分已发布案例与运行中调用。
剩余98配置不计通过；原始正式结果仍是完整验收依赖，不能清理。
证据：[首个任务两条件验收](../../validation/validation-robotwin-first-task-pair-20261113.json)。

## G0：接续运行环境整理

- 起点分支 `codex/runtime-layout-slimming`，HEAD `f4c735e`，main `237c458`。
  已确认 6 个未提交文件是本对话此前安装/隔离修复，非他人修改；暂存区为空。
- 2026-11-08 保存为 `a2d11ce`：相对 Python 导入路径与 no-op 环境也检查隔离；
  不可读的同用户进程不再视为空闲；离线解析明确缺包才允许联网，安装失败不转在线重试。
  三个相关测试文件共 **88 passed**，使用 fixture/mock，没有重装环境或联网。
  临时测试数据清单及精简记录位于
  `.local-data/maintenance/runtime-layout-20261107/resume-20261108.json`。
- 复用上一轮 `f4c735e` 的完整回归：**8104 passed, 3 skipped，558.48 秒**。
  不将该结果冒充后续代码的最终回归。前次沙箱阻塞及缺失临时父目录的失败尝试仍保留。
- 宿主接续检查：没有运行中的 pytest、uvicorn 或遗留生成协调器/验证器；
  两张 RTX 4090 均无计算负载，加载驱动 **580.178.04**。
- 环境分层、OFT 独立 CPU 转换、缓存去重已有材料见 `runtime-layout.md` 和
  `.local-data/maintenance/runtime-layout-20261107/`。不重复安装或扫描全部资产。
- 旧 v4 生成批次：121 项中仅有 71 个终态记录，55 项原生验证通过待独立审计，
  16 项失败或取消。当前准入索引未切换，不能称为迁移全部验收通过。
  本轮用户明确将合成范围改为 benchmark 原生能力，因此不恢复旧全量批次；
  在新版范围中重新验收。旧数据、失败记录、5 份隔离备份均先保留。
- 主线尚未合入：整条迁移分支的最终验收尚不完整。后续开发依赖该实际基点，
  在最终代码和适用验收完成后审查整个待合入范围并 ff-only 合入，不能只凭88项测试合入。

## G1：评测模块（进行中：生命周期与原生接入）

2026-11-08 第一项实现：删除 ModelCenter 内的旧快速试跑表单、批次轮询与创建代码，
移除任务页按钮和 quick 路由模式；模型入口指向固定方案新建。三个 LIBERO 检查点
仅显示 LIBERO，不再给出控制单侧双臂或固定底盘等跨基准实验入口。删除6个无引用
的前端旧类型。`npm --prefix apps/web run build` 通过；实际 TypeScript 函数执行检查
覆盖三个检查点的固定方案链接、四种跨基准拒绝以及旧 quick 参数不再进入执行表单。
真实浏览器验收尚未执行，待新版工作台完整后覆盖，不能以构建代替浏览器验证。

2026-11-08 第二项实现：删除旧 `evaluation_plans.py`、直接 `/api/evaluations`
提交接口及跨基准快速试跑 CLI；通用 `/api/runs` 拒绝绕过固定方案的模型评测请求。
资源评测已有独立 `/api/resource-evaluation` 读写接口，测试已改用它；共享数据表、
`integration.make_evaluation_protocol`、模型准入及协议执行继续保留。
历史真实数据未删除，过时接入设计与开发文档已更新。

定向验证：旧入口/资源评测/运行历史/模型接入等 **87 passed**；共享执行、运行历史与
生命周期 **96 passed**。两组有重复覆盖，不相加为独立测试数。日志和 JUnit 位于
`.local-data/maintenance/native-modules-20261108/`；均为隔离 fixture 测试，未运行
原生 GPU 或全量回归，不代替新版正式验收。

2026-11-08 第三项实现：未完成的 LIBERO 任务会话禁止通过运行删除接口清理控制器
或案例证据，包含取消后的恢复前缀和随机状态；完成或明确删除评测任务后才开放清理。
删除评测任务也必须等待控制器退出及资源清理，不仅检查案例状态。
定向回归 **121 passed**，覆盖取消→拒绝删除→真实服务恢复前缀→停止→显式退役→清理，
以及完整执行后清理、控制器仍活跃/清理时拒绝退役。首次新增测试因 fixture 取错案例
顺序失败（1 failed, 120 passed），修正为冻结顺序后同组通过；两次日志/JUnit 均保留
在上述维护目录。这些是合成 fixture，不是原生闭环或完整 benchmark 验收。

2026-11-08 第四项实现：三类执行服务的只读 preview 不再持有全局生命周期锁；
预检完成后复查方案删除状态。RoboTwin 整任务派发的原生 `_verify` 移出全局锁、
服务锁和进程锁；入队仍原子化，并复查执行身份、任务/来源删除、方案归档和停机状态。
**60 passed**（生命周期与整任务派发）：阻塞预检时其他任务可取消；预检期间发生
删除、归档、停机均不发布新运行；现有并发派发和事务回滚测试继续通过。
记录为 `preflight-locks-{pytest.log,junit.xml}`。此项仅覆盖 preview 与 RoboTwin
整任务派发；执行创建、单流 enqueue、LIBERO execute/resume 及组合评测中的慢工作
仍存在粗粒度锁，下一项继续拆分，不宣称整个停止链路已修复。

2026-11-08 第五项实现：三类执行 facade 的创建和 LIBERO execute/resume、
RoboTwin/RoboCasa 单流 enqueue 在控制锁外完成原生预检；锁内提交复核删除、归档、
停机和冻结身份。创建复用已有幂等结果，不重复探测；新结果只构建一次，RoboCasa
复用已核验的原生 contract。保留 service 的内部直接调用路径及 worker 启动前校验。
正在预检的操作登记取消信号，取消同一任务会阻止迟到预检再次入队，完成/异常后
释放登记；RoboTwin 整任务派发也使用同一取消机制。
定向验证：创建阶段 **173 passed**，派发与共享恢复 **240 passed**，最后的取消竞态
及生命周期补充 **88 passed**；集合重叠，不累加为独立测试数量。测试日志/JUnit
分别为 `freeze-preflight-*`、`execution-preflight-*`、`preflight-cancellation-*`。
尚待处理组合评测外层锁、原生流恢复时的进程清理等待、LIBERO 前缀重放校验成本；
因此仍不把局部并发检查称为整个调度链路最终验收。

2026-11-08 RoboDojo 接续最小验证：保留原 WIP 分支和源码，使用迁移后的独立环境。
实际加载驱动为两卡 `580.178.04`。Isaac Sim 5.1 在默认 fast shutdown 下启动、更新
5次、CUDA 张量运算、IsaacLab/curobo 导入通过；独立父进程确认 **14秒、exit 0**，
随后 PID 消失且 GPU 无计算进程。单独策略环境在 CPU 上完成固定112文件源码闭包、
真实 tokenizer/官方预处理、三相机、14维双臂状态、50×14动作块的合成 fixture 检查。
未重装、下载或改变驱动；没有加载模型或执行任务。原 doctor 因 XPolicyLab 非执行闭包
的文档/资源工作树差异在启动前退出；保持原样。慢关闭诊断曾在180秒退出超时，
日志及清理状态保留，不用默认关闭的成功掩盖该诊断失败。
模型清单18项中仅12项长度匹配（本轮未重算全部模型内容摘要），仍缺完整发布的
7,075,611,753字节；两个分段断点文件和既有下载材料保留，不能把文件占用当完成进度。
证据见 [RoboDojo 最小接续记录](../../validation/validation-robodojo-engine-resume-20261108.json)。
下一步复用 WIP 的固定执行闭包、原生桥和匹配checkpoint，恢复下载断点并完成任务、
相机、双臂动作、录像和平台生命周期；引擎/CPU schema 通过不是 RoboDojo 完整验收。

RoboDojo 下载接续：从原 WIP 原样复用资产下载器、固定组件清单及13项测试，
**13 passed**；保持推理闭包18文件和不下载训练状态的范围。现有两份分段文件约
4.02 GB继续使用，不按稀疏文件长度宣称已完成。因本机无 aria2/缓存包，仅下载约
1.6 MB Ubuntu工具与缺失依赖，SHA核对后解包到工程 tools，原包保留供离线复用，
未改系统或任何虚拟环境。已启动限时30分钟的两 worker续传，工具会话 **40975**，
日志 `robodojo-minimal/checkpoint-resume.log`；后续先检查该句柄/进程，不凭静态记录
重启下载。模型真实前向和原生闭环仍未完成，下载结果须以完整 SHA/安装清单为准。


2026-11-08 RoboDojo 原生启动桥：复用 WIP 的锁定任务目录、布局冻结与独立 Pi05
策略运行入口，更新为当前 envs/sources 布局；不迁入单候选重写评测循环。
新桥直接调用未修改的 `scripts/eval_policy.sh`，保留其原生 main、Kit 扩展、
PhysX 重启、任务预算及 seed 管理。工作目录只以符号链接引用源码，将结果写入独立目录；
完整预算使用 `EVAL_NUM=native`，减少次数显式标为 custom，均不宣称可比官方成绩。
按 Git blob 读取执行闭包，不触发无关 LFS 过滤器；实际核验四个锁定仓库的
171/997/686/21 个文件、54 项任务配置与原生 shell 通过。
审计摘要 `fad8f3e59d9dd85f2114f1759f6990088c64c0c8abc37cca861f587698014f74`，
详细证据位于 maintenance 的 `robodojo-minimal/source-bridge-audit.json`。
布局/源码身份/启动命令测试 **20 passed**；首次测试有2项将 stack_bowls 原生预算
误写为50而失败，已按锁定配置25修正，保留失败日志。此轮没有启动模拟器或模型。
启动桥尚未接入作业生命周期；结果/录像收集、真实闭环、全任务验收继续开发。


2026-11-08 原生结果收集：读取上游 `_result.json` 的案例、原生成功率和过程分数，
核对统计与案例的一致性；以冻结队列索引关联布局摘要，按案例序号关联三路相机录像。
零退出码但缺案例为 incomplete；非零退出或上游未处理异常为 execution_failed，
不将执行异常算作任务失败。缺录像单独列出，文件存在不冒充解码验证。
14 项结果边界测试通过（`robodojo-results-final-pytest.log`/JUnit）；全部使用临时
JSON 与伪视频 fixture，不是原生评测成功证据。临时 fixture 已按清单清理。
权重下载仍在断点续传；观察到个别连接 TLS 中断，其他连接继续，尚未完整校验。


2026-11-08 组合方案预览锁：创建及重新选型复制在组合写锁和外层生命周期锁之外
执行慢 runtime preview，提交时串行复核幂等键与来源删除状态；纯预览也复核迟到结果。
组合服务/生命周期 **100 passed**，包括另一服务实例取消、相同幂等键并发创建、
外层包装的 preview/create/copy 并发取消与删除竞态。一次现有 Starlette 弃用警告，
无测试失败；日志 `composed-previews-final-pytest.log` 与 JUnit 保留，fixture 按清单清理。
限制：组合 create_run/execute/resume 的跨存储持久意图与分发仍在外层锁内，
后续继续拆分，不能把方案预览修复称为整个组合停止链路已经解决。


2026-11-08 LIBERO 任务会话资产摘要复用：一次 `execute_stream` 内缓存已读文件摘要，
每次重新遍历路径并核对设备/inode/大小/mtime/ctime；变化则重读，读期间变化拒绝。
任务结束/异常退出清除，不跨进程或恢复会话共享；源版本与固定资产摘要校验不变。
相关任务/恢复/资产测试 **78 passed**（现有 Starlette 弃用警告1条）。覆盖同大小改写
并恢复mtime、原子替换、增文件、重命名、读中变化和异常退出后不沿用缓存。
真实锁定 LIBERO 身份微测：首次读取970文件/435239420字节，1.808秒；同会话复核
0.034秒、重复内容读取0字节，两次身份完全一致。未运行模拟器或模型。
详细证据 `libero-asset-hash-timing.json` 与 `libero-asset-hashes-junit.xml` 保留于 maintenance。
执行实现身份已变化，后续正式评测须新冻结；不能沿用旧执行身份。


2026-11-08 评测前端刷新：ModelCenter 将全局 refreshToken 传入 LIBERO、RoboTwin、
RoboCasa、组合评测和对比工作台，读取 effect/GET hook 依赖该 token；LIBERO 新建及
详情子组件继续透传，不通过 key 重挂载，不重置用户表单。RoboCasa 证据详情按自身
attempt.running 轮询，并响应种子流状态变化，不再依赖已停用的案例列表提供更新。
`npm --prefix apps/web run build` 通过。首次构建发现通用 hook 中误引入作用域外
refreshToken，已修正；失败与最终构建日志均保留。现有打包大块提示仍存在。
尚未执行真实浏览器交互/尺寸验收，不能用构建结果代替。
RoboDojo 首轮30分钟续传以124退出，已确认宿主无残留 aria2/python 下载进程；
保留 partial/control 文件后启动第二轮，日志 `robodojo-minimal/checkpoint-resume-2.log`。


2026-11-08 真实浏览器小验证：使用已修复组件和隔离 fake API 的 RoboCasa fixture，
观察“案例1·执行中”自动变为“任务成功”，全局刷新后证据请求由6增至7。
390×844视口下 document/clientWidth 与 scrollWidth 均为375，无横向溢出。
保留截图 `robocasa-refresh-narrow.jpg` 与 fixture 源文件/摘要清单于 maintenance；
Vite 临时服务已退出143，临时入口已移出 apps/web，未写入真实评测数据。
首次 fixture 样式路径错误已修正，底层 screenshot API 失败后通过 CUA 截图接口成功。
这不是完整浏览器验收：其余工作台、实际API、缩放、失败/加载组合仍待覆盖。


2026-11-08 组合运行分发：原生预检移出组合文件锁与生命周期锁，完成后以当前运行
文档摘要复核；父运行取消/并发变更、方案归档和子执行取消均拒绝迟到派发。
子执行的预检事件持续到提交结束；LIBERO/RoboTwin/RoboCasa 接收同一已验证冻结
身份，不在入队时再次读取大资产。跨存储意图、已完成子尝试及逐流恢复逻辑保留。
组合/生命周期/两种原生来源测试 **143 passed**；另4项新增并发测试 **4 passed**，
66项被测试选择器排除，不是跳过的失败。日志/JUnit为 `composed-dispatch*`。
测试fixture按逐文件清单清理；没有启动真实模型或任务。
剩余边界：create_run 与不完整创建修复中的子绑定预检仍需从外层锁中拆出。


2026-11-08 组合子绑定创建：保留逐成员持久意图与确定性幂等键，把慢 create/probe
移出组合及生命周期锁。返回后重新读取父记录，仅更新对应成员，保留并发取消状态；
取消后停止创建剩余成员，已创建但未派发的绑定继续可追溯，显式恢复补齐并仅派发一次。
同一创建键并发调用不会重复产生模型子绑定，也不会用迟到失败覆盖成功成员。
首轮相关测试 **145 passed, 2 failed**：重读运行后仍修改旧 operation 对象，原生流
恢复完成标记未写入；已重新绑定当前对象。两个失败用例及三个新增并发用例复验
**5 passed, 70 deselected**。保留失败日志，不将首轮称为全通过；开发定向验收完成。
证据 `composed-creation*` 日志/JUnit；fixture 按清单清理。没有真实原生评测或全量回归。

2026-11-09 共享进程所有权：将 RoboTwin/RoboCasa 已有的 Linux PID/启动时间/会话身份、
父进程退出绑定及孤儿进程组清理提取到 `native_processes.py`，原调用位置保留兼容导出。
新增原生命令启动门：先持久化管道身份，fork 后持久化子进程身份，最后才放行原生命令；
进程异常退出后可依据持久记录清理后代。新增模块纳入两个基准的模型/执行身份闭包，
不会沿用修改前的准入身份。相关测试 **174 passed**，包含真实 Linux 合成子进程的
登记失败、父进程 SIGKILL 与孙进程清理；未调用 GPU/真实模型。
首个测试命令引用不存在的测试文件，退出4，未执行测试；修正文件范围后通过。
证据 `native-processes-checked-*`；完成 fixture 已保存逐文件摘要后清理。

2026-11-09 RoboDojo 内部执行原语：独立策略服务就绪通过其 PID 拥有的监听套接字
判断，不发送会推进策略随机流的探测请求；一任务配置/seed 使用连续策略进程，
原生 shell 管理案例及其原有重启行为。监控取消、墙钟、启动及日志预算，结束后
先清理所有登记进程，再读取原生结果；执行异常与任务失败分开，缺失录像不掩盖。
进度回调失败也执行清理。策略启动明确使用自身环境，清除继承的其他 Python 环境，
仅接入当前已固定的 seed-0 策略权重规格，不宣称全 seed 检查点已覆盖。
合成 TCP/进程/结果与启动桥测试 **29 passed**；新增实际 bash 隔离启动验证及原有
启动命令测试 **9 passed**。两组重叠，不相加为独立测试数。
第一次测试命令引用不存在文件退出4；第二次因临时目录父路径缺失和沙箱禁止套接字
失败（1 failed, 28 errors），修正目录并在宿主运行上述29项通过。失败日志全部保留。
证据 `robodojo-process-*`、`robodojo-bootstrap-*`；fixture 按清单清理。
此处仍是内部桥接，尚未接入公共执行服务/前端，也没有真实权重推理/原生闭环验收。
权重第二轮限时续传退出124，确认下载进程结束后继续第三轮，复用全部 partial/control。

2026-11-09 RoboDojo 当前资产预检：下载器与执行侧共用固定清单/文件摘要校验，读取
当前字节并检测哈希过程中被替换的文件；安装报告也必须与当前内容一致。预检采用
共享下载锁，遇正在安装的组件立即拒绝，不能以旧报告掩盖资产变化。
相关定向测试 **30 passed**，证据 `robodojo-artifacts-*`；合成 fixture 已按清单清理。
实际最小资产组件离线复验 **271文件、464,773,881字节、55个seed-0候选布局**，
耗时1.52秒，清单与当前字节一致；报告 `robodojo-minimal/current-assets-preflight.json`。
这不是 USD 实际加载或任务验收；完整资产及真实闭环仍未通过。未读取仍在下载的权重。

2026-11-09 RoboDojo 冻结预检：组合固定原生/策略源、解释器与包元数据、tokenizer、
当前检查点/资产字节、完整候选布局及平台执行代码身份。多任务共享一次安装核验，
不逐任务重复读取模型大文件。当前只允许已固定的检查点/评测seed0，最小资产组件
仅覆盖 stack_bowls；其余 seed/组件范围明确拒绝。身份完整不等于模型或原生通过。
将已有运行环境元数据探测提取为共享模块，RoboTwin/RoboCasa 保留原调用接口并将
新模块纳入准入身份。相关测试 **103 passed**，日志/JUnit `robodojo-preflight-*`；
fixture 已按清单清理。真实两环境非GPU元数据检查0.87秒通过：Python3.11.16，
模拟环境300个包、策略环境186个包，核心版本符合固定规格；记录
`robodojo-minimal/current-runtimes-preflight.json`。完整冻结与真实权重推理尚待下载完成。

2026-11-09 RoboDojo 持久服务/API：固定计划转换为逐配置/seed的原生调用契约，只允许
已固定匹配的 seed0 与减少案例预算，不接受修改机器人、控制器、warmup或步数。
接入现有 Manager 排队/独占容量、冻结预检、生命周期取消与删除；模型仍明确标为
原生验收待完成，不授予官方成绩。重试从整个配置首例重新开始，不能把新策略随机流
伪装成旧尝试续跑；旧尝试保留，不混入新尝试结果。关联 case_id 与原生布局/录像结果。
未退役评测禁止单独删除其运行结果/录像。取消后的清理阶段与结果通过独立尝试账本
保存，不改变通用 Store 的终态不可改规则。GET 不重新扫描资产或加载模型。
首轮服务/生命周期/进程测试 **93 passed, 1 failed**，发现取消后 Store 拒绝写入结果；
改用尝试账本后新服务 **10 passed**。另调度/容量/停止/现有服务装配 **27 passed**。
日志/JUnit `robodojo-service*`、`robodojo-wiring*`；fixture 已按清单清理。
均为合成进程/SQLite/API验证，不是原生验收；RoboDojo 前端、媒体解码和实际闭环仍待完成。
第三轮权重续传以124结束，最后文件已到80%；宿主确认无残留下载进程后启动第四轮，
继续复用17个完整文件及最后文件的分段缓存，日志 `robodojo-minimal/checkpoint-resume-4.log`。

1. 统一新版入口；移除旧创建/执行 API、页面、深链接、模型默认快速试跑及过期代码；
   先区分共享依赖，避免影响训练、资源管理或合成。
2. 盘点评测计划、结果、录像及数据库关联，生成具体删除范围等待用户确认。
3. 以锁定源码复核官方协议及允许的自定义差异：任务/初态/seed/次数/条件/步数/
   成功判据/统计口径全部可见。LIBERO仓库默认20；OpenVLA常见40×50，130×50为
   明确扩展；RoboTwin官方50×100×2，50×50×2只能作为自定义预算，须重新核实来源。
4. 接入 LIBERO、RoboTwin、RoboCasa、ManiSkill、SimplerEnv、RoboDojo 原生 evaluator；
   原生管理 reset/warmup/频率/动作/终止/成功/统计。无法证明等价不能标官方通过。
5. 参考固定 XPolicyLab adapter/bridge/独立策略通信，明确相机与图像处理、状态顺序、
   动作空间/单位/坐标系/夹爪/chunk/reset；不使用会静默修改上游脚本或相机的辅助脚本。
6. 按 checkpoint、机器人及观测动作语义注册有意义的组合，删除虚假的跨基准适配。
   禁止黑图补齐、不兼容动作拼接及不支持组合误标可用。
7. 接续 RoboDojo WIP，先在现有 Isaac Sim5.1/驱动580环境小验证，复用资产与权重；
   完成任务、相机、双臂、结果、视频、生命周期。单案例不等于完整验收。
8. 修复子运行删除破坏恢复、慢预检阻塞停止、LIBERO重复资产哈希、全局刷新/
   RoboCasa证据状态不更新、案例视频关联；检查调度健康、日志预算、阶段及恢复成本。
9. 整理前端，真实浏览器覆盖窗口、缩放、加载/失败/运行/完成，处理间距和长文本。
10. 每个保留组合验证接口语义、官方模型与adapter输出、同配置原生流程、真实闭环及
    完整评测。只按完全相同配置比较官方成绩；无可比结果明确标注。

已定位：`apps/web/src/ModelCenter.tsx` 汇集多个工作台；`App.tsx` 保留旧运行展示；
旧后端快速评测入口已移除。
现有协议/组合/生命周期/媒体服务可复用，不能整包删除。
RoboDojo独立分支 `codex/robodojo-native` 尚保留三个未合入提交：
`e06b7c4`、`5bb0650`、`a67a118`；原 worktree 已不存在，已从 Git 读取 bootstrap/策略验证/下载器及固定身份，
不直接合并旧路径及旧595驱动结论。主树已恢复 RoboDojo 下载组件、源身份/布局冻结及原生启动桥；执行服务与前端仍待接入。

2026-11-09 RoboDojo 前端与案例录像：新增固定方案绑定、安装预览、冻结、排队、
停止、从配置首例重试及历史尝试页面；接入全局刷新、任务/方案/尝试分页，终态停止轮询。
展示自定义预算、原生范围、步骤/seed、阶段与案例，不宣称官方原生验收通过。
录像接口绑定执行→流→尝试→案例→相机，验证封存文件大小与摘要；未完整解码仍明确提示。
进程非零退出保存诊断，避免仅显示失败而丢失原因。
定向 service/process/results **34 passed**，前端构建通过（保留既有大 chunk 警告）。
证据 `robodojo-media-{pytest.log,junit.xml}`、`robodojo-workspace-build-pagination.log`。
已清理无进程引用的临时测试140文件、2,211,840字节，清单 `robodojo-media-completed-tests-*`。

匹配 seed0 权重18文件共12,440,992,402字节已下载并校验，恢复断点未重新下载完整文件。
安装摘要 `a9fe75523dad2f53f96a1c58acebea6d4d7d60317b7b15d34449062bf55362bd`。
源码 Assets 新建相对链接到固定资产目录；无修改原生脚本或相机实现。
通过真实前端创建方案 `pp-53eccaff99204c9d92f3ea82a64c899d`：stack_bowls、seed0、1例，
属于自定义冒烟，不能替代25例配置或6,300例官方范围。
隔离数据根 `robodojo-live`，未删除历史正式数据。
首执行 `rdj-3479089a8e7f4c4495bd03a6f401d80d` / run `35ba4918fc3047eb`：
策略服务启动，Isaac Sim 因无人值守许可提示 EOF 退出，无案例、无录像。
查明已有 IsaacLab 环境的 LICENSE 与许可检查脚本分别与 RoboDojo 包逐字节相同；
将其已存在的 EULA_ACCEPTED 记录复制为独立普通文件，未接受新条款或建立环境间引用。
逐项摘要见 `robodojo-minimal/existing-license-record-migration.json`。
第二次通过前端重新冻结 `rdj-f09c5cfe0d6b430cabfb217f68f16d8b` / run `a9f9c3647deb44b9`：
当前580.178.04驱动下原生 Isaac Sim 5.1 成功启动，随后缺少官方安装步骤派生的
`Assets/Robots/x5/curobo.yml`，尚未执行案例。上游打印 traceback 但返回0，当前平台记录
未完成而漏计执行异常；下一项修复该诊断及资产初始化预检，不能视为通过。
两次拥有的子进程均已退出，记录 `robodojo-minimal/first-ui-attempts.json`。
真实浏览器验证创建、核验、运行、清理和失败状态；390×844窄屏无横向溢出，长标题换行。
截图 `robodojo-live-second-failed.jpg`；完整缩放矩阵、成功结果和真实三相机录像仍待验证。

2026-11-09 原生启动修复：预检新增派生机器人配置身份，拒绝缺失、内容修改或跨环境
符号链接。安装器 `--initialize-native` 仅处理验证过的模板，保留模板、拒绝覆盖不一致文件；
完全离线支持已下载资产。实际使用锁定上游 `utils/update_embodiment_config_path.py`
生成 x5/curobo.yml，并与平台生成规则逐字节比对，证据
`robodojo-minimal/official-robot-configuration.{json,log}` 与 `initialize-native-offline.log`。
未改变机器人运动规则、相机或原生评测脚本。
异常扫描现识别没有 Eval 标记的 Python traceback，包含 Kit 返回0的情况；有原生标记的
traceback及异常链不重复计数。重新只读解析第二次原始日志得到1次 FileNotFoundError，
保留原封存结果不追写历史。新的执行身份必须重新创建。
定向 **48 passed**，覆盖资产派生/预检/结果/真实进程fixture/安装器；
证据 `robodojo-bootstrap-config-{pytest.log,junit.xml}`。128个临时fixture文件、495,616字节
已按清单清理，清单同前缀 `completed-tests-*`。
证据维护失误：本轮最初使用了旧 `robodojo-bootstrap-*` 输出名，替换了早前同名原始
pytest/JUnit日志；已将本轮日志移到独立名称。早前提交中的验收摘要与清理清单仍在，
不能把本轮48项日志当作早前 bootstrap 验证原始证据。后续新证据文件先检查名称未占用。

2026-11-09 第三次真实最小尝试：前端重新冻结
`rdj-9269f0a5d8934f4d8130a4bb18bcc722`，run `3412c87427454625`。
原生机器人/场景构建与渲染初始化完成，首个观测录制时缺少 PATH 中的 `ffmpeg`；
上游重试后还暴露最小资产包缺少其他布局对象元数据。通过前端停止，0案例、0任务失败，
未进行模型前向，不能称为闭环通过。已拥有的进程组退出；原始日志及取消封存结果保留。
`robodojo-minimal/third-ui-attempt.json`、`robodojo-live-third-cancelled.jpg` 记录该次状态。
旧封存的67次执行异常包含重复日志与取消事件；修复去重后只读重算为45次原生异常
（24次原生循环异常及21次析构异常），另有取消事件，不追改旧记录。

取消验证暴露容量锁释放竞态：原生组已退出，但辅助进程短暂继承租约；旧实现仅在
关闭服务时重试。新增明确的 `InheritedLeaseBusy` 异常，仅对此状态在控制锁外等待并重试，
保持真实租约直到所有继承者退出；身份变化、权限及其他清理错误仍抛出，停机可中断等待。
真实 FD 继承测试证明等待时控制锁可用、容量仍占用、子进程退出后自动释放并允许下一任务。
前端在取消后的清理阶段继续读取晚到结果，终态不再持续轮询；长异常详情默认折叠。
此次旧服务通过已有关闭流程释放租约，重启隔离 API 后浏览器显示已取消、已结束及证据。
当前隔离服务为 `robodojo-live-server-4.log`（127.0.0.1:8080），没有原生 GPU 作业在运行。

定向队列/容量/结果 **37 passed**，前端构建通过。
证据 `native-lease-retry-{pytest.log,junit.xml}`、`robodojo-cancel-evidence-build.log`。
无引用临时fixture241文件、7,188,480字节已清理，清单 `native-lease-retry-completed-tests-*`。
已为 RoboDojo 环境内现有 imageio_ffmpeg 7.0.2 二进制添加同环境的相对 `bin/ffmpeg` 链接，
无下载、无其他虚拟环境引用；摘要与版本见 `robodojo-minimal/ffmpeg-local-entry.json`。
下一步仍需将该工具绑定纳入可重复安装与冻结预检，不能只依赖此次手动配置。

完整资产固定清单已再次核对：15,365文件、41,269,513,111字节，摘要
`64a2047e1a683a8d87d053a91d761658b113650c23d03795b1b1809f8ff916cd`。
已启动 `setup_robodojo_assets.py assets --workers 8 --transport aria2 --initialize-native`，
复用已有410个文件和规范化清单，缺失40,802,958,084字节；单次进程1800秒预算，
日志 `robodojo-full-assets-download-1.log`。尚未完成下载/校验，不能标记完整资产已就绪。
下载持有资产根的专用锁，期间不运行同一资产的冻结预检或更改其内容。
后续在下载进行时继续代码与非GPU验证；完成后再从前端创建新执行做闭环。

2026-11-09 录像工具冻结：新增 `python -m local_platform.robodojo.runtime_tools`，
只使用本环境固定 imageio_ffmpeg 二进制；`--initialize` 创建缺失相对入口，不覆盖已有外部
入口。固定7.0.2版本及 SHA256，冻结预检记录命令路径、真实文件及摘要。
首次真实核验触及通用JSON证据16MiB大小限制而失败，已为编码器明确使用128MiB上限；
真实79,826,272字节文件随后核验通过，证据 `robodojo-minimal/native-tools-verification-fixed.json`。
定向工具与预检 **11 passed**；随后修正大文件fixture为真正超过JSON上限，工具组 **4 passed**，
为重叠覆盖，不相加。日志/JUnit `robodojo-runtime-tools-fixed-*`、`robodojo-runtime-tools-large-*`。
83个无引用临时文件、24,420,352字节已清理，清单 `robodojo-runtime-tools-completed-tests-*`。
当前 API 进程在此项代码修改前启动；完整资产到齐后，先优雅重启验证服务再创建新的冻结执行。

2026-11-09 缓存安装边界修正：ManiSkill TensorBoard 首次离线尝试暴露 uv 的特殊行为：
`--offline --dry-run` 在仅 registry 元数据已缓存时可成功返回，却报告 `Would download 3 packages`。
原安装助手随后离线安装失败；检查确认四个新包均未写入，原 grpcio/protobuf/Torch 保持原版本。
现在解析明确的非零下载数量，在安装前转入已授权的缺失包联网路径；真实安装一旦失败仍不自动重试。
定向 `tests/test_setup_runtime_paths.py -k 'offline_install_helper or cache_miss or cached_metadata'`
**11 passed, 32 deselected**，覆盖标准输出/错误输出、ANSI、零下载及原错误分类。
日志/JUnit 位于 `maniskill-native/cache-probe-*`；本组未创建临时 fixture 目录，无大产物待清理。

2026-11-09 ManiSkill 原生执行基础：新增固定26组 PPO checkpoint 候选清单、未改动上游
`ppo.py` 的调用准备和原生 HDF5/JSON/统计采集，详细范围见[ManiSkill原生接入](../../benchmarks/maniskill-native-evaluation.md)。
CPU actor 对照26/26（每组17个人工state）一致，明确不等于循环等价或全量闭环。
原生 CLI 导入通过；缓存优先补装4个固定包，未引入 wandb 或其他虚拟环境引用。
PushCube单回合、两个连续回合正常退出；两回合实际seed为1791095845、2135392491，
原生 success_once=1.0、success_at_end=0.0，轨迹/统计交叉核验一致，两录像均完整解码51帧。
调用/安装57 passed、结果10 passed，最终调用/结果24 passed，均为重叠组不累加。
证据 `maniskill-native/*`；316个无引用fixture文件、1,572,864字节已清理，清单
`maniskill-native-completed-tests-*`。保留两回合小产物供后续API/前端绑定验证。
这不是前端正式评测，不授予26组组合就绪；后续仍需协议、预检、队列、前端及统一全量验收。
本轮核对 RoboTwin 现行 v2 已为50任务×100次×两条件=10,000例，已有自定义预算区分；无需重复改写。
Simpler 固定源码存在，但当前独立环境没有 Octo/RT1 依赖及匹配权重，不能宣称执行已接入。

2026-11-09 ManiSkill 协议与计划能力：新增官方README调用示例20例，以及26组固定权重自定义
520例目录；两者不混称官方榜单。19个上游文件与完整Git revision摘要一致。合同按配置/seed
保持连续原生RNG流，只允许回合预算与seed调整，固定机器人、控制模式和原生horizon。
前端分离可创建方案与可执行入口；无执行入口的新协议不再误标为“仅历史查阅”，保留固定参数展示。
宿主协议/规划器/API/合同 **122 passed**，最终合同7项为重叠；前端编辑器16项、状态6项及build通过。
首次沙箱测试停在TestClient启动、诊断超时；已终止并记录，宿主复测通过，未将中断记作通过。
111个临时fixture文件、19,476,480字节已清理，清单 `maniskill-protocol-completed-tests-*`。
真实浏览器已读取新协议和官方示例20例；旧临时标签页离页confirm使IAB输入阻塞，
新标签可读/选择但点击未生效，未保存方案。截图 `maniskill-native/protocol-visible-browser.jpg`；
后续恢复浏览器再验保存与响应布局，此项不记作完整验收。

RoboDojo完整资产第一轮1800秒预算退出124，日志最后5000已验证文件；无遗留下载任务后启动
第二轮 `robodojo-full-assets-download-2.log`，同一固定清单、8 workers、1800秒，继续复用断点。
第二轮开始时缺失40,749,930,625字节，当前仍在运行，不得冻结/预检此资产根。
隔离API已优雅重启到 `robodojo-live-server-6.log`，仅监听127.0.0.1:8080，数据库仍为
`robodojo-live`；本任务没有在运行的原生评测/GPU任务。第三次RoboDojo尝试仍为取消，旧证据未改写。

## G2：benchmark 原生数据合成（G1完成后自动继续）

1. 仅专家脚本/专家策略、示范回放、示范扩增；移除自研能力、旧配置/入口及未用代码。
   分别标明官方提供、平台接入、当前已验证；不存在或未核实的能力不补造。
2. 固定版本核实任务/机器人范围：ManiSkill专家与回放、RoboTwin专家、RoboCasa
   MimicGen与回放、LIBERO回放；SimplerEnv/RoboDojo继续核实。
   43项RoboCasa MimicGen历史待重验仍不能视为通过。
3. 不实现跨引擎合成；任务定义、原生方法、引擎适配、统一作业/数据接口职责分清。
4. 配置→预检→冻结→生成→质检→发布；明确来源、预算、成功/失败/执行异常。
   修复恢复误报成功与资产关联失败无提示，不把执行异常计入任务失败。
5. 质检读回、T/T+1、图像/动作/状态/时间戳对齐、动作语义、原生成功与来源；
   修复格式转换后同源跨训练/验证划分、实际资产变化但provider身份不变。
6. 至少支持锁定官方 LeRobot v3 写入和读回，核对episode/帧/任务/相机/维度/时序，
   保留语义和来源；实现数据集删除及关联范围。旧数据具体清单获确认后清理。
7. 合成前端明确原生方法/状态/错误/进度/质检/数据集，修复过期预检、离页迟到跳转、
   重试含义；真实浏览器检查响应式和文字布局。
8. 代码全部完成后从前端统一提交：每项声明支持的能力有有效成功数据、通过质检、
   LeRobot v3可读写即可；不另增成功率门槛，不要求不存在的原生方法。
