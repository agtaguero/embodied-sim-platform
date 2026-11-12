# 原生评测与数据合成改造进度

## 当前任务与顺序

用户于 2026-11-08 要求以持续 goal 完成：先收尾运行环境整理，再完成评测模块，
汇报第一阶段关键结果后直接继续数据合成模块，不等待新的开始指令。
本文件是接续入口；历史验收记录不代表新版已经通过。
用户随后说明休息期间继续推进，不询问或请求新增授权；不可恢复删除仍保留待确认，
不因此停止其他开发、验证和本地版本管理。

2026-11-10用户要求另开窗口并行修改G2，原窗口维持G0/G1推进。合成开发归属独立
`codex/native-synthesis` worktree，详细要求和隔离边界见
[合成交接](native-synthesis-handoff.md)。此后本窗口不重复实施G2；最终集成与验收仍需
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
逐项剩余范围见[新版评测验收清单](native-evaluation-acceptance.md)。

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

最新证据：[完整队列恢复](validation/validation-evaluation-queue-restored-20261113.json)、
[float64资格、全量回归及闭环](validation/validation-robocasa-float64-requalification-20261113.json)。
RoboTwin/RoboDojo冻结定义与维护前逐项相同，原墙钟/日志预算全部核对；已完成首100例不重跑。
历史维护准备见[队列排空记录](validation/validation-robocasa-precision-maintenance-20261113.json)，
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
证据：[CPU真实观测对照](validation/validation-maniskill-recorded-actors-20261113.json)、
[GPU全部动作对照](validation/validation-maniskill-recorded-gpu-actions-20261113.json)。
ManiSkill独立原生流程完整验证已完成：全26绑定、520回合、35,800步、5,320数组及
4,662,260个值精确匹配；原版CLI的初态/reset元数据、物理状态、动作、终止和统计均一致。
520录像与已完整解码的正式录像逐字节相同；全预检前后均与原冻结身份一致。
`sim-platform-g1-maniskill-independent-native.service`已退出0，session3969终态，
invocation eeea6f220ada467fbe2dbc5517255a33，运行26分15秒，内存峰值4.1G、swap峰值0B。
没有升级为官方发布成绩或回写旧资格字段。572个重复参考文件共114,355,922字节已核对
保留副本，但进程3098/3100引用不可读，未执行删除；清单和阻塞原因随证据保存。
工作目录仍为维护窗口下`maniskill-independent-native/`；`final-audit.json`和`postflight.json`
是本轮最终审计，历史首组报告不再代表当前覆盖范围。
证据：[完整独立原生对照](validation/validation-maniskill-independent-native-full-20261113.json)。
其他基准的资源和独立前向差异仍按验收清单处理。

RoboCasa补充CPU抽象图检查：原生TrainConfig模型配置与平台MODEL_CONFIG的全部字段相同，
51个bfloat16形状叶生成的StableHLO文本逐字节相同；去噪步数改为11的负向对照能检出差异。
首次lower因JAX重建Observation时使用ArgInfo而触发类型检查，诊断第二版仅在抽象lower时
使用上游提供的类型检查上下文，退出0；没有修改生产代码、环境或官方源码。
这次没有加载权重、真实前向或CUDA编译，不能解释此前独立GPU差异，也不升级官方资格。
证据：[抽象图对照与明确边界](validation/validation-robocasa-abstract-graph-20261113.json)。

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
证据：[独立GPU编译差异](validation/validation-robocasa-gpu-compiler-divergence-20261113.json)。

RoboTwin首个任务两条件均已完成并由既有监测完整读回：clean99/100、randomized80/100，
共200例、零执行异常、200录像。第三项beat_block_hammer:easy正在推进，原生日志
已记录61回合、约250KiB，尚未发布正式案例结果；页面明确区分已发布案例与运行中调用。
剩余98配置不计通过；原始正式结果仍是完整验收依赖，不能清理。
证据：[首个任务两条件验收](validation/validation-robotwin-first-task-pair-20261113.json)。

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
证据见 [RoboDojo 最小接续记录](validation/validation-robodojo-engine-resume-20261108.json)。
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
`ppo.py` 的调用准备和原生 HDF5/JSON/统计采集，详细范围见[ManiSkill原生接入](maniskill-native-evaluation.md)。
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

## 下一步与验收纪律

接续在途完整资产下载（`robodojo-full-assets-download-5.log`，1800秒预算）；先检查进程与
安装状态，使用同一固定清单和已有断点继续，勿重复下载或在锁持有期间做同资产预检。
RoboDojo 接下来重启隔离服务并从前端新建执行，验证首个真实模型闭环、原生三相机录像读回；
再补全官方任务/seed/checkpoint范围、模型登记、组合/比较入口与正式验收，不以最小成功替代全量。
下载期间继续接入 ManiSkill 前端与真实队列闭环，以及 Simpler 匹配策略环境。
ManiSkill已补齐输入身份冻结和单流监督，26组输入预检通过，定向14项通过；
不等于26组闭环或完整评测。第二轮RoboDojo下载因单文件TLS握手中断以1退出，
第三轮也在另一文件遇到同类TLS握手中断；第四轮改用已有HTTPS传输、4 workers，
复用完成文件并保留aria2断点材料，未改动上游文件或关闭证书校验。
ManiSkill队列/API已接入并与RoboDojo共享原生账本；118项服务/生命周期/预检定向测试通过，
新增无封存结果不误报完成、显式重试及结果篡改检测。已随后完成前端两回合真实队列冒烟，详见 ManiSkill 专项记录。
浏览器临时标签清理后已恢复可操作；ManiSkill已从前端新建两回合自定义方案并完成真实队列闭环。
两案例录像可播放且各51帧完整解码，指标/seed与独立原生同配置冒烟一致。32项前端定向测试与构建通过。
桌面/390px窄屏检查完成，缩放快捷键未生效，不能记为缩放验收；全量回归仍未完成。随后26组各1回合前端接口冒烟24完成、两个双臂配置采集失败；
已修复多机器人控制器映射校验，21项定向测试及旧输入只读诊断通过，旧失败记录未重写。
已重启隔离服务并从前端新建双臂子集方案/冻结执行，两项均完成；26个绑定现各有单回合闭环，
全部录像完整解码1816帧。详见专项记录；这是两个执行身份的开发冒烟汇总，仍非正式全量验收。
RoboTwin现行v2已核对为官方10,000例；ManiSkill的26组CPU输出对照和PushCube闭环不等于完整验收。勿恢复旧121项自研合成；G1完成后直接继续G2。
新功能使用依赖 `a2d11ce` 的独立任务分支并记录基点；旧分支在完整合入前保留。
所有阶段记录实际命令、结果、跳过/失败/未执行范围；开发阶段不提前反复全量回归。
不可恢复删除的具体授权尚未请求或取得。没有推送、PR或主线合并。

Simpler接入准备：本机源码/模型/下载缓存顶层未找到Octo或RT1材料。已按锁定Simpler README
获取官方Octo 1.0源码commit `653c54acde686fde619855f2eac0dd6edad7116b`，保存于
`.runtimes/sources/policy-octo-source`；未安装策略环境、未下载checkpoint、未授予准入。
后续须匹配Octo 1.0权重版本，缓存优先建立独立策略环境，保留原生TensorFlow图像缩放、
JAX采样RNG、动作集成与夹爪语义，不把当前HF默认权重版本未经核验当作固定源码兼容。

2026-11-09 接续下载：RoboDojo第四轮完整资产下载以1800秒预算退出124，未完成文件保留；
确认进程退出后启动第五轮同清单、HTTPS、4 workers，日志 `robodojo-full-assets-download-5.log`。
第五轮仍在进行；不在持锁期间运行同资产预检。Simpler策略环境独立安装正在进行，
固定Octo 1.0、两套权重revision及T5 tokenizer清单，不引用现有Simpler模拟器环境。

Simpler独立Octo准备已形成固定来源清单、100包依赖锁、缓存优先安装器与原始策略加载入口。
详见[Simpler原生接入](simpler-native-evaluation.md)。7项定向测试通过，两个源码版本检查通过；
27个临时fixture文件、90,112字节已按清单清理。环境安装仍在下载缺失包，真实推理与闭环未验证；
本单元按WIP保存，不标记官方原生通过。尚未接入策略通信、冻结/队列及前端执行。

2026-11-09 Simpler调用基础：已实现共享本地策略通信、Octo原生策略worker和原始
parser/evaluator委托入口。24组argv/调用顺序逐项匹配固定Bridge脚本，原生循环未复制。
13项通信/调用测试通过，最终委托4项为重叠；清理12个无引用fixture文件8192字节。
环境下载仍在进行，真实前向/闭环、冻结/监督/队列、前端及全量验收未完成，继续保持WIP。

2026-11-09 Simpler原生首帧：首次导入因缺matplotlib失败，补齐原生mediapy/可视化固定依赖，
仅新增27包，既有模拟器数值栈保持不变。新诊断通过原始evaluator取得叠方块任务真实
640×480 RGB首帧，未发出动作；没有导入策略框架或其他环境，仍非模型/闭环验收。
发现宿主无ffmpeg，后续使用本环境已有4.2.2编码器并固定摘要；不能跳过原生录像。
安装器4项通过，清理32个fixture文件131,072字节。详见Simpler专项记录。
Octo安装进一步复用wheelhouse的6个兼容CUDA大包（约1.75GB），候选锁离线解析100包成功后，
确认原安装未写依赖并中断本任务uv，原会话退出130；新会话日志
`simpler-native/install-octo-cache-reuse.log`，目前仅下载缺失的cuDNN 8与TensorFlow。
RoboDojo第五轮资产下载以预算退出124；确认结束后启动第六轮同清单/HTTPS/4 workers，
`robodojo-full-assets-download-6.log`。缺失字节从第五轮38,443,976,349降至37,067,322,854，
已完成文件持续复用。第六轮仍持锁，期间不对该资产根做冻结预检。

2026-11-09 原生录像工具收口：Simpler和RoboDojo复用同一按环境验证的工具绑定实现，
固定Simpler自身4.2.2编码器，worker使用已验证入口。原生录像写入/完整读回3帧通过，
不是任务回合；49项定向工具/预检/调用/安装测试通过，清理168个fixture文件17,494,016字节。
Simpler其余三个Bridge任务也取得真实首帧，四任务/两种WidowX配置当前仅完成初始化/相机验证，
尚无Octo真实前向或闭环。RoboDojo共享实现摘要改变，完整资产到齐后仍需服务重启和新冻结。

2026-11-09 Simpler版本化方案：Bridge脚本576例/24次调用及连续策略RNG语义已固定，
20个源码文件摘要匹配。可保存/复制方案，执行入口尚未开放。后端123项、前端23项及构建通过，
最终合同7项为重叠覆盖；清理160个fixture文件36,143,104字节。失败日志保留，
真实浏览器/模型闭环未验收。隔离服务在无活动运行时重启为第9轮，后续使用新冻结身份。
下一步接监督/结果/冻结及队列；Octo安装和RoboDojo第六轮下载仍在进行，详见Simpler专项记录。

2026-11-09 Simpler监督/结果单元：OwnedProcesses持有独立策略和模拟器，原子就绪、
退出/取消/预算/回收边界与原生结果—episode录像/动作图关联已实现。35项宿主定向通过；
沙箱首轮socket受限未完成记录保留。已按清单清理临时fixture，详见Simpler专项记录。
尚未接冻结/队列/API，未声明模型或正式原生验收；两项大型安装/下载保持当前任务继续。

2026-11-09 Simpler预检基础：独立环境/固定依赖/实际editable位置、当前模型/tokenizer/资产字节
及执行身份已实现；共享文件/树/驱动摘要助手与ManiSkill复用，后者冻结身份随实现更新。
21项定向通过，真实Simpler 50项固定依赖与源码位置核对通过；未宣称Octo安装或模型通过。
测试fixture已清理，下一步接服务/生命周期/API及前端，重启后新冻结才能执行。
RoboDojo第六轮预算退出124，确认进程结束和锁释放后续传第七轮（HTTPS、4 workers、7200秒），
缺失完整文件从37,067,322,854降至35,454,725,014字节，另有84,934,656字节HTTPS断点。
这些是下载进度，正式摘要由安装器完成后核验。日志 `robodojo-full-assets-download-7.log`，
续传记录 `robodojo-download-round7-resume.json`。Octo下载解包I/O仍增长，当前任务继续，不重复安装。

Simpler预检补充源码目录软链接拒绝后最终22项通过（包含前21项），新增fixture已清理。
此单元仍按WIP提交；服务第9轮尚未加载最新共享预检实现，正式执行前必须重启并新冻结。

2026-11-09 Simpler队列与前端：共享原生服务/生命周期/API及Manager调度已接入，保留原生
每调用连续策略RNG、首例重试与案例录像关联。110项后端定向通过，最终5项服务/11项预检
为重叠；前端40项与方案详情11项、构建通过。真实前端创建8配置×1例开发方案
`pp-e74956b7327744c1958079ec958d022d`，预检正确阻止未完成Octo环境，100包错误提示已精简。
桌面/390px窄屏检查通过，缩放及真实运行/完成界面待模型就绪；未授予原生资格或全量通过。
已清理fixture并保存清单，当前隔离服务第11轮加载最新实现，详见Simpler专项记录。
固定模型下载改用已有OFT环境的Hub工具（仅下载，不跨环境引用），T5三个文件已验证，
small/base继续下载；Octo100包环境安装、RoboDojo第七轮资产下载保持原任务继续。
下一步在下载期间完善新原生服务的组合/模型入口；就绪后真实Octo前向对照、闭环/录像及前端运行验收。
G1尚未完成，G2仍按原顺序随后自动推进，不合入未完成依赖链。

2026-11-09 RoboDojo策略真实前向：固定seed0权重当前18文件核验后，原生直接/WS
两条路径均完成3次CUDA推理（每次50×14，三相机合成fixture）。首轮严格数值对照失败，
最大差异0.00383119；独立重跑直接路径却与WS逐值一致，与首次直接路径出现同样差异。
保留失败和复测证据，不放宽阈值、不认定跨进程完全可复现或原生闭环通过。
可重复脚本与失败摘要已加入，详见RoboDojo接入记录的新顶部更新。首轮和复测任务均退出，
无模拟器启动；小型输出作为必要差异复现材料保留。最终工具CPU wire检查通过，
同一fixture三个相机/状态/dtype/prompt经原生通信编解码和模型编码后完全一致。
Octo首次模型下载连接中断退出1，确认原进程结束/锁释放后续传small/base；保留
136,314,880字节Hub断点和已完成T5，第二轮日志`install-octo-models-2.log`。
环境安装已下载TensorFlow，cuDNN继续；RoboDojo第七轮下载继续。
下一步定位数值复现边界，并在Octo/完整RoboDojo资产就绪后开展真实闭环；G1仍未完成。

2026-11-09 固定模型目录：模型页新增“基准固定模型”，复用三个原生服务的候选绑定，
展示ManiSkill 26个检查点/26项登记、Octo 2个检查点/8项登记、RoboDojo seed0 1项登记。
任务、机器人、控制模式与已提供的checkpoint摘要可见，明确仍待原生验收；不把候选目录
当作安装或官方资格。保留既有LIBERO/RoboTwin/RoboCasa版本入口，原生目录停用无关模型轮询。
两条模型页旧快速试跑测试已改为新版路由/固定模型目录行为；相关28项前端测试通过，
构建通过（仍有既有chunk大小提示）。新增测试首轮因fixture文字空白断言失败，修正后通过。
日志`native-model-bindings-tests[-final].log`、`native-model-bindings-build.log`。
真实浏览器核对三个目录、桌面和390×844窄屏；长任务名/摘要可换行，无观察到的重叠。
缩放快捷键未改变DPR/scale，仍不计缩放验收。记录`native-model-bindings-browser.json`，
截图`native-model-bindings-{desktop,narrow}.png`。本轮仅内存fixture，没有新增待清理测试数据；
保留截图/日志为必要验证材料。无后端执行身份改动，不需重启第11轮隔离服务。
Octo环境和RoboDojo资产安装继续；Octo模型第二轮再次连接中断退出1，断点保留待续传。
原生闭环和正式完整评测仍待完成，依赖链不合入main。

Octo断点续传修复：两次真实`ChunkedEncodingError`均来自Hub响应中断。安装器现在只针对
这一异常最多重进同一个固定下载5次，复用Hub保留的`.incomplete`文件；缓存命中不联网，
其他HTTP错误/本地异常不进入重试，完整文件仍执行原有固定摘要验证。10项定向测试通过；
首轮4失败是控制面测试环境未模拟独立下载环境的requests异常类，修正fixture后通过，
未向控制面或其他环境补装依赖。实际下载环境requests 2.34.2 / Hub 0.36.2导入核对通过。
清理两轮36个fixture文件、122,880字节，逐文件清单`octo-resume-completed-tests-files.jsonl.gz`；
日志/JUnit `octo-resume-tests[-final].*`保留。第二轮退出/锁释放后，第三轮从230,686,720字节
已有片段继续small/base，日志`simpler-native/install-octo-models-3.log`，墙钟上限7200秒。
这是恢复下载的机制检查，尚不代表第三轮下载、Octo GPU或完整安装通过。

接续重点：等待原任务安装/下载的同时，清理其他前端测试中仍引用已退役
`EvaluationWorkbench`/quick模式的旧断言（已发现`libero-task-workspace.test.cjs`和
`polling.test.cjs`），保留当前执行/恢复/停止等共享行为覆盖。代码完成前不重复全量扫描。

异步任务状态核对：Octo原安装工具会话返回143，旧uv PID 637434确已退出，环境仍为0个
dist-info；已通过同一setup脚本缓存优先恢复，日志`simpler-native/install-octo-cache-resume-2.log`。
新日志只下载cuDNN，已完成TensorFlow无需重下；未完成UV临时目录保留，未称为有效安装包。
恢复记录`simpler-native/install-octo-resume-2.json`。RoboDojo旧工具会话也返回143，但
宿主timeout PID 641140/下载PID 641141仍存活，故第七轮继续原进程，绝不因外层退出重启。
后续应按这两个PID和下载锁观察其真正终态。Octo模型第三轮进程继续，独立API PID 642507仍活着。

2026-11-09 旧评测前端测试清理：两个已定位文件首轮59项中55通过、4失败，失败均依赖
已删除的快速试跑路由/组件。将迟到保存与旧深链接检查改为新版固定任务行为，删除一条
仅服务旧兼容性页面的轮询断言；共享资源、环境检查、恢复、停止和证据覆盖保留。
最终58 passed，构建通过，日志`legacy-evaluation-tests-{before,final}.log`及
`legacy-evaluation-build.log`。前端源码/测试中`EvaluationWorkbench`和旧`/evaluation-plans`
引用已无；`page=quick`仅留在拒绝旧入口的回归测试中。本单元无文件fixture需清理。

2026-11-09 原生尝试诊断日志：ManiSkill/Simpler/RoboDojo共用按执行/配置/尝试绑定的
只读尾部接口，固定native/policy通道，每次最多64 KiB并禁用HTTP缓存。拒绝错误尝试、
已删除产物、路径软链接与非普通文件。日志读取只核对尝试身份，不读取/授予结果资格；
结果摘要损坏仍由结果接口拒绝，诊断日志可读。前端按需展开，运行时轮询，收起/离开即停；
已删除尝试不再误称等待结果，终端颜色码仅在显示时去除，不改原生日志。
三个原生服务定向32 passed；最终no-store标头后的11项为重叠复验。前端12 passed，
显示修正后的同组12项及构建通过。日志/JUnit `native-log-tests.*`、`native-log-final-tests.*`、
`native-log-web-{tests-final,display-tests,display-build}.log`。301个fixture文件9,625,600字节
已按`native-log-completed-tests-files.jsonl.gz`清理，真实日志/缓存/资产保留。
真实浏览器只读检查历史开发尝试：ManiSkill日志2065字节；RoboDojo原生日志611789字节
仅返回末65536字节，策略日志367字节可切换。390px窄屏无横向溢出，最终日志无ANSI杂字符。
截图`native-log-robodojo-narrow.png`和记录`native-log-browser.json`保留；首张ManiSkill
桌面截图用于记录发现的颜色码问题。运行中浏览器轮询仍待真实新任务，不冒充本轮原生验收。
第12/13轮隔离API重启前均检查精确PID/数据目录、零活动运行与零子进程；当前第13轮
PID 649420加载最终实现。共享服务改动会改变三类执行冻结身份，后续必须重新冻结，旧记录
只供历史查看。RoboDojo下载仍按原PID观察；Octo模型第三轮已实际触发有界断点续传事件，
环境/权重安装仍未完成。G1未完成，不合入整条未验收依赖链，G2仍按原顺序随后自动推进。

2026-11-09 Octo真实策略对照准备：新增 `validate_octo_policy_transport.py`，复用四项
保留的480×640原生首帧；直接调用与平台实际worker依次在独立策略进程中加载同一权重。
每任务连续两次推理再reset后推理，保留原始/处理后动作dtype与值、输入与实现摘要；
不做预热、不重试推理、不容忍数值差异。已有进程所有权工具负责登记、限时等待与清理。
CLI、四项真实输入读回、比较器相等/差异/调用数量拒绝及语法检查通过，记录
`simpler-native/policy-transport-tool-check.json`；无文件fixture或模拟器/GPU测试产物。
环境与模型仍在安装，真实GPU对照未执行，因此按WIP保存，不能称为输出等价验证通过。
当前安装uv PID647960、Octo模型PID647736、RoboDojo资产PID641141继续原任务；
模型下载已出现第3次有界续传事件。代码未改原生worker或冻结实现身份，无需重启API。

2026-11-09 后端无意义跨基准适配退役：发现旧绑定工厂仍允许三个LIBERO检查点生成
四基准实验绑定，虽无前端入口仍与本版边界不符。现从工厂与策略映射两层拒绝，移除
虚拟Panda坐标/手指、复用相机、单臂/固定底盘转换和无生产调用的v1张量转换函数。
保留外部物理策略、通用几何和资源评测仍引用的 `SOURCE_REFERENCE`。与提交
`e361793`逐字段对照，3模型×5套件默认绑定、原生观测映射和共享参考均未改变。
定向最终182 passed（1项既有warning），包括原生LIBERO、RPC、结果、派发及资源评测；
首轮164项中2条旧fixture篡改断言没有实际改值，修正后通过。一次测试命令使用不存在
的测试文件而退出4，未执行测试，日志保留。51项早期检查为重叠，不累加。
日志/JUnit `retired-transfer-{unit,tests,final,final-2}.*`，字段对照
`retired-transfer-preserved-contracts.json`；三轮fixture按逐文件清单清理。
没有运行真实模型或正式全量；变更会影响LIBERO模型/执行代码身份，旧资格不能直接复用。
隔离API尚需在下一次真实执行前重启加载；下载/安装进程继续，Octo-small的8文件现已
完整校验，base仍在下载，Octo环境仍等待cuDNN。G1和整条依赖链仍未完成。

2026-11-09 原生配置批量派发：ManiSkill/Simpler/RoboDojo工作台新增“执行全部未开始配置”
与“停止全部”。一次慢预检后原子保存未尝试配置，发布到原有资源队列；重复请求不重复
入队，已有失败/取消不自动重试。停止撤销进行中的派发预检，并停止各配置当前尝试。
定向109 passed；真实浏览器又发现列表摘要省略streams而前端仍按streams轮询的错误，
改用服务端活动配置计数，补测13 passed（与109项重叠）；前端最终15 passed，构建通过。
Node默认隔离输出曾仅报告文件级通过，最终用 `--test-isolation=none` 明确执行15条。
证据 `native-batch-tests.*`、`native-batch-summary.*`、`native-batch-web-summary-*`。

真实前端拒绝旧规划器身份后，复制双臂两案例为新方案
`pp-e6b257eba0024176884a7d63c05c418b`，冻结执行
`msk-d6735a0fa45748afbec4645112a6384b`。每配置600秒，批量入队后停止：第一项在停止前
完成，第二项取消；再显式重试第二项后完成，两项各100步，成功指标均1，执行异常0。
取消尝试保留，不计入新结果；三次尝试的登记进程组均已退出，GPU无计算进程。
两份录像分别完整读回101帧、512×512、30fps且SHA匹配，未修改已封存结果的解码标志。
这只是本次生命周期开发冒烟，不是26配置完整520例、官方成绩或六基准验收。
桌面1280×900和窄屏390×844检查通过，窄屏scrollWidth375，无观察到的按钮/长文本重叠；
缩放仍未验证。记录 `native-batch-browser{,-api}.json`、`native-batch-video-readback.json`
与 `native-batch-{desktop,narrow}.png`。本轮821个fixture文件61,779,968字节已按
`native-batch-completed-tests-files.jsonl.gz`清理，三次真实尝试作为当前功能证据保留。
隔离API第14/15轮均确认无活动运行/子进程后重启，当前PID653415加载最终实现。
共享原生服务/生命周期代码身份改变，其他执行须新冻结；G1仍未完成，不合入main。

2026-11-09 旧 VLA HTTP 验收入口补清：`validate_vla_http.py` 仍调用已退役的
`/api/evaluations`，且未被其他模块或测试导入；已删除其214行独立旧流程。
模型说明改为前端固定方案入口，修正两个旧环境路径；共同案例协议和旧案例成绩
明确标为历史资料。新原生执行、动作证据及共享 RPC 实现未改动。
`tests/test_retired_evaluation_entrypoints.py` **5 passed，1 warning**；差异和文档链接
核对通过。证据 `retired-vla-cli-tests.{log,xml}`；测试结束后清理138个临时fixture文件、
8,503,293字节，逐文件清单和清理摘要 `retired-vla-cli-completed-tests-files.jsonl.gz`、
`retired-vla-cli-cleanup.json`。本次未运行全量回归。

2026-11-09 迁移后模型资格重验：仅在隔离 `robodojo-live/settings.json` 接入主设置的
runtimes、RoboTwin、RoboCasa路径；主设置不变，摘要与备份见 `native-qualification-settings*`。
从前端提交的 LIBERO 三检查点真实前向均通过：π0.5 `4fac43f115aa4044`（10/5），
GR00T `0f47942f55dd48c8`（16/8），OFT `ffcb73b623fb4bcb`（8/8）；证据
`libero-current-forward-summary.json`、`libero-current-forward-browser.png`。仍不是闭环或全量验收。
旧 RoboTwin/RoboCasa 绑定因桥接代码摘要改变被拒绝，失败记录保留。使用正式绑定生成器
重新验证文件完整性、发布新文件；只有 RoboTwin bridge、RoboCasa transport_helpers
摘要改变，其他权重/归一化/解释器身份未改写。记录 `native-qualification-binding-refresh.json`。
RoboCasa 新记录 `ec9449ddc38e49f6`完成原生三相机/state16和50×12前向并READY；
`robocasa-current-qualification.json`保留资格，尚未证明原生控制或完整成绩。
RoboTwin `a7fdeb460d9e4d7f`在原生采集时出现OIDN非法显存访问，进程CPU时间不再推进、
未生成原生观测报告；通过前端取消后PID658539退出，未修改上游相机/去噪或驱动。
`robotwin-current-qualification-cancelled.json`记录故障及环境；当前是未通过，不能沿用历史READY。
下一步在空闲GPU上用最小未改动SAPIEN渲染检查定位，特别核对进程动态库解析；
主服务继承系统CUDA13的LD_LIBRARY_PATH只是排查线索，尚未证明因果。参考
[SAPIEN故障讨论](https://github.com/haosulab/SAPIEN/issues/258)和
[RoboTwin官方问题说明](https://robotwin-platform.github.io/doc/common-issue/)，不据此擅自换驱动。

从前端新建 LIBERO 开发方案 `pp-1498c239f06543a6b2cfa9895107f980`：基准默认协议，
LIBERO-10第0任务/初态0，回合数20→1并固定初态列表为[0]，保留600步/5步等待/seed10000。
这是自定义子集。OFT执行 `pe-74c470b3d0fe479a8884b87c14e306ac`已完成，案例运行
`c55b8cc027a6405e`原生成功，287控制步；控制器 `2ea9085695c74736`正常结束。
287条动作形状/有限值/模拟时间及288帧128×128/20fps录像完整读回通过，前端案例证据关联
同一录像且readyState=4、时长14.4秒。证据 `libero-oft-current-{execution,case-readback}.json`、
`libero-oft-current-case-browser.png`。GR00T/π0.5同方案闭环尚未执行；保留小型真实案例
供后续接口与结果关联验收，不将该1例计作正式全量成绩。

Octo独立环境续装完成，101包兼容性和路径隔离检查通过；small权重完整、base仍下载。
GPU空闲后执行 `simpler-native/octo-small-transport-1`：四个原生首帧、seed0、每路径12次
调用，direct与实际独立worker的原始/处理后动作逐值一致，两个进程组均回收。
尚未验证其他seed、base、Simpler闭环或576例全量；详见[Simpler记录](simpler-native-evaluation.md)。
RoboDojo下载PID641141、Octo-base下载PID647736仍在运行，继续复用断点；无需重启已完成的
Octo安装。隔离服务仍为PID653415、第15轮；本轮未改实现身份，当前仍无正式全量回归。
G1及依赖链未完成，继续保留功能分支，不合入main或推送；完成G1后自动转G2。

2026-11-09 RoboTwin OIDN故障定位与GPU冻结：最小探针复用未修改上游
`scripts/test_render.py` 的光追32采样/8深度/OIDN设置，增加几何体和三次取帧。
双GPU可见、去掉系统LD路径、先初始化CUDA、仅PCI排序四种检查均在第一帧报错并超时；
仅设置`CUDA_VISIBLE_DEVICES=0`即可正常取得三帧，带PCI排序的单GPU也通过。
6个诊断进程均已退出，摘要 `robotwin-render-diagnosis.json`；未改上游、去噪或580驱动。
据此新增服务端可选非负整数 `robotwin_execution.cuda_device`，冻结到资格请求和执行绑定，
资格四阶段、批量身份探针、执行worker及其策略进程使用同一选择。未设置时仍继承启动环境。
渲染环境同时写入原生身份和资格请求；配置或动态库搜索环境改变会撤销当前资格投影，
保留历史记录。RoboCasa继承的通用进程生命周期继续保持原行为；不默认将其他服务固定到GPU0。
定向初版156 passed，最终资格/派发/共享RoboCasa/原生边界/探针/worker **192 passed**
（1 warning，重叠组不相加）。日志/JUnit `robotwin-gpu-{tests,final}.*`；4043个fixture文件、
170,732,487字节已清理，清单 `robotwin-gpu-completed-tests-files.jsonl.gz`。
仍需在新服务中显式设置GPU0并通过前端重新资格验证；这不是完整RoboTwin验收。

2026-11-09 当前小规模闭环接续：隔离服务第16轮PID667380，RoboTwin显式GPU0；
前端新资格 `511e966c96164a6a` 已READY，原生三相机采集和50×14真实模型前向完成。
模型子进程668140退出，GPU计算占用清空；仍未证明原生控制/完整成绩。
`robotwin-gpu-current-qualification.json`、`robotwin-gpu-current-qualification-browser.png`
和 `native-gpu-server-restart-16.json` 保存当前证据。共享资格实现摘要改变，因此前轮
RoboCasa资格需重新生成，不把历史READY当作当前通过。

Simpler前端创建small四任务各1例的开发方案/执行，均正常结束，任务成功2、失败2、
执行异常0。共300控制步、304帧，四份录像完整读回，浏览器实际播放案例录像并核对关联；
全部登记进程组退出。详见[Simpler闭环记录](simpler-native-evaluation.md)，
`simpler-native/small-four-case-*.json/png`。不是576例完整验收。
Octo-base固定8文件已下载完成，开始真实接口对照；环境无须重装。
RoboDojo第7轮下载进程退出后以相同固定目录续传第8轮，PID666863仍有下载I/O；
原缓存和断点全部复用。官方固定revision的1MiB Range探针返回206、8.93秒，
不将此前错误命名空间的401误报为权限阻塞；临时探针已留摘要后清理。
G1及依赖链仍未完成，不合入main，不运行正式全量回归；完成后继续G2。

2026-11-09 当前闭环与精确案例媒体：前端创建RoboTwin方案
`pp-fe5d2778ef784a57aaad0d18ba2f4fb4`、执行 `rwe-c8394175bc3d4467bc1332795d4660d7`，
`stack_blocks_two`双条件各请求1有效位置，保留800步和seed100000。每配置候选5、
累计1800秒、单候选1200秒；Easy 283步/6次前向，Hard 306步/7次前向，均原生成功。
未拒绝候选、未出现执行异常。动作14维/有限值/步号/模拟时间、12份首尾相机图及录像
摘要检查通过；两份320×240、10fps录像完整读回817/877帧，按模拟时间重采样，
不把编码帧数当动作数。证据 `robotwin-gpu-two-case-{execution,readback}.json`、
`robotwin-gpu-{easy,hard}-candidate.json`。两配置仍分别缺少99个官方位置。

Octo-base接口对照12次/路径逐值一致，四任务首回合原生闭环正常结束，1成功/3任务失败，
执行异常0；300步/304帧全部读回。详见[Simpler记录](simpler-native-evaluation.md)。
六项闭环的全部登记进程组已退出，`current-closedloops-cleanup.json`；保留真实证据。

真实页面暴露RoboTwin/RoboCasa证据页只有首尾图片的遗漏，现复用已有播放器，按精确
执行/流/尝试提供直接媒体入口；其归属来自已核验账本，不依赖可清理的普通运行记录。
保留摘要、范围请求、错误状态和历史归属说明，不改原生执行身份或封存结果。
后端媒体/生命周期/删除兼容检查 **102 passed，1 warning**（包含初版26项），
前端交互 **31 passed**、最终生产构建通过。沙箱首轮TestClient没有进展，精确中止并
确认PID677385退出，未计通过；宿主有时限检查通过。日志 `case-media-{host,final}.*`、
`case-media-web-final-{tests,build}.log`。清理1378个fixture文件76,917,126字节，
清单 `case-media-completed-tests-files.jsonl.gz` 和 `case-media-tests-cleanup.json`。
补齐旧候选只读响应字段和缺归属录像拒绝后，本媒体API文件 **20 passed**，为上述重叠覆盖；
日志 `case-media-legacy.*`，追加fixture清单 `case-media-legacy-files.jsonl.gz`，已清理。

隔离服务第17轮PID677872在47条运行均无活动、无子进程后替换第16轮。
真实浏览器核对Easy/Hard切换不会保留旧录像，二者播放readyState=4；1280×900与
390×844截图 `case-media-desktop-final.png`、`case-media-narrow.png`，窄屏scrollWidth375。
修正录像参数9px浅字为12px深色文字，未观察到重叠。Ctrl+plus没有产生可确认的浏览器缩放，
已恢复Ctrl+0和临时视口，因此仍不宣称缩放验收通过。RoboCasa当前真实案例展示待后续重验。

后续优先项：RoboTwin当前runner仍由平台组织原生环境步骤，而不是直接委托锁定的
`eval_remote_policy`；现有结果继续 `reference_pipeline_conformance=NOT_VERIFIED`。
必须完成原生evaluator责任边界与同配置流程对照，并审查LIBERO/RoboCasa对应边界，
不能仅跑完10000例就称为官方原生通过。RoboDojo完整资产仍续传，其他原生流程和正式
全量验收尚未完成。G1继续，整条分支不合入main；G2仍按原顺序自动接续。

### 原生serial参考入口与当前RoboCasa资格（2026-11-09）

- 隔离服务第18轮PID679243加载案例媒体提交 `f9c73a3`；前端新建RoboCasa资格
  `6bcd95dc58d14276` 已READY，真实50×12前向通过，`native_control_verified=false`。
  `robocasa-current-qualification.json` 和 `robocasa-current-qualification-ready.png` 保留结果。
- RoboTwin新增直接调用锁定 `eval_remote_policy` 的策略边界与验证命令，未复制或修改
  上游循环。Easy与Hard原生 `test_num=1`、seed100000分别282/309步成功，6/7次前向；
  原生320×240、10fps录像283/310帧完整读回。结果目录
  `robotwin-serial-reference-easy-2/`、`robotwin-serial-reference-hard-1/`，
  读回记录 `robotwin-serial-reference-{easy,hard}-readback.json`，进程退出已核对。
- 首次Easy因PATH缺ffmpeg失败，未执行策略回合；失败日志和目录保留。
  从已有imageio-ffmpeg安装复制独立7.0.2二进制到 `.runtimes/tools/bin/ffmpeg`，
  SHA256 `e7e7fb30477f717e6f55f9180a70386c62677ef8a4d4d1a5d948f4098aa3eb99`，
  79,826,272字节，未联网、无跨环境链接；清单 `robotwin-shared-ffmpeg.json`。
- 36项小测试通过，包含完整锁定上游模块的替身控制流回放：专家关闭后检查、拒绝种子、
  chunk内观测刷新、五次零动作错误、动作返回后错误计失败、reset异常退出。
  此回放不是GPU验收。第一次包含不存在测试路径未执行；随后32通过/4个fixture错误
  （平台环境无yaml）已修正为测试内未使用的配置依赖替身；最终
  `robotwin-serial-reference-unit-2.log` 为36通过，原失败日志保留。
- 重要差异：原生 `test_num` 也控制指令生成；上面两例与旧平台固定100语言生成的
  自定义单例不能互换。前端v2执行器、官方模型路径数值对照及完整10000例仍待改造验证。
  下一步复用现有 `NativeExecutionService` 整次原生调用/重试边界接入，避免在上游循环
  注入恢复游标；旧候选证据保持可读，不能把这两例标为全平台原生流程通过。
- RoboDojo资产续传第8轮正常推进后，明确停止自身PID666863，确认退出后第9轮以默认
  8并发续传；PID684653、timeout PID684652。启动时仍缺26,401,551,183字节。
  所有缓存和已校验资产保留，记录 `robodojo-download-round9-transition.json`。
- 后续结果边界增加原生 `test_num` 回调索引、动作计数器、步数上限及指令。
  原生在排除零返回动作异常前也会调用trial_end，因此不能把回调次数当成完成数；
  按原生episode索引取最后一次回调，并核对原生总成功数，保留被排除的rollout。
  完整锁定脚本替身回放确认索引 `[0,0,1]` 只计后两例。相关39项小测试通过，日志
  `robotwin-serial-result-unit.log`。前述真实Easy/Hard证据来自 `f6dde33` 的较早结果格式，
  不改写为新格式，也不把替身结果说成新增GPU验证；生产入口及前端整合仍待完成。

### RoboTwin v3 原生串行服务接入（2026-11-09，开发验证中）

新增 `robotwin-serial-native.v3`，复用原生通用作业账本、生命周期和前端；整次调用
锁定 evaluator，不注入候选恢复游标。每配置独立策略进程，持久登记进程所有权及租约，
原生异常计为执行异常；中断重试重新运行整个配置，保留旧尝试。原生回调索引与总计
决定入选案例，精确绑定 episode 录像，不把回调数量误作完成数。
官方参考仍为50×100×两条件=10000例；减少次数同时改变原生指令生成数量。
旧v2从当前协议目录隐藏，历史冻结描述仍可读取；旧后端写入口、组合来源和未使用前端
尚待退役，不能将当前接入描述为旧链路清理完成。

本轮后端服务/生命周期/进程/原生边界定向检查145通过（1 warning），协议与结果检查
93通过；最终前端52通过，生产构建通过。日志 `robotwin-serial-service-tests.log`、
`robotwin-serial-contract-tests-2.log`、`robotwin-serial-web-tests-final-3.log`、
`robotwin-serial-web-build-final-2.log`。前端首次轮询函数身份不稳定导致反复渲染已修复；
历史LIBERO描述的绑定摘要检查改为明确验证当前漂移，不改历史摘要。失败日志保留。
这些检查包含替身，不是新增GPU验收。

隔离服务第19轮PID689069在旧服务47条运行全部终态、无子进程后加载本轮代码。
浏览器重新提交模型资格 `60f10a766abf46df`，当前前向READY；前端创建方案
`pp-b580c4032de2420ab8ab22053baea157`，stack_blocks_two easy/hard各1例、seed0。
此方案只用于开发闭环；全量方案尚未创建执行，G1未完成，G2继续按原顺序等待接续。

前端冻结并执行 `rws-a47ecb4578ce46388a7b24600a1b02c1`，每配置墙钟900秒。
Easy/Hard两项均原生成功、执行异常0、排除rollout为0；原生动作计数281/307，
策略前向6/7次。两份320×240、10fps录像完整读回282/308帧。浏览器切换证据后
两段录像均readyState=4、URL绑定各自案例；390×844窄屏scrollWidth375，无横向溢出，
截图 `robotwin-serial-narrow.jpg`。本轮未完成浏览器缩放验证。
冻结账本及读回/退出记录为 `robotwin-serial-frontend-{execution,readback}.json`，
四个原生/策略进程均已退出。首次读回检查脚本遇到已退出PID的FileNotFoundError，
按接口约定修正后完成，不重跑GPU，也不把该脚本异常说成评测失败或忽略。
本次动作数与此前独立参考开发运行不同，未宣称轨迹数值等价或完整原生验收。
当前结果面板仍说明完整解码未在执行结果内认证；外部读回记录不回写冻结结果。

前端补充模型资格加载状态并阻止未READY的选择提交预检；新v3移除误指向旧候选
对比器的链接，通用结果对比尚待扩展。旧v2创建、执行、批量来源及未使用页面仍需
下一单元清理。已结束fixture清理793文件60,497,740字节，逐文件清单
`robotwin-serial-completed-fixtures.jsonl.gz`、摘要 `robotwin-serial-fixtures-cleanup.json`；
真实原生证据与安装缓存保留。此单元可提交，整个G1依赖链未验收，不合入main。

### RoboTwin v2 公共写入口退役（2026-11-09）

- 删除未再挂载的 `RobotwinEvaluationsPanel.tsx`、旧整任务派发器及其专用测试。
  CSS仍由RoboCasa使用，保留。旧HTTP新建、预检、逐流执行/恢复、整任务执行路由移除；
  共享模型资格、历史证据读取、取消和生命周期删除接口保留，读响应明确retired且不可执行。
- 退役协议仍可读；HTTP预览、新建方案/任务集及复制返回410。旧批量成员从新建请求
  类型和来源选项移除；旧定义新运行、未完成创建重放、执行/恢复（含allow_partial）
  均在产生子执行前阻断。Manager也拒绝遗留v2队列启动，仍按所有权完成清理。
  历史结果/批量链接转到只读方案，避免将旧ID送进v3执行页。
- 队列故障测试迁到 `test_native_queue_integration.py`，覆盖现行串行来源的租约、取消、
  清理失败和遗留队列拒绝。RoboCasa改为直接引用 `native_processes`，移除对旧RoboTwin
  worker的间接导入及源身份依赖；这会改变RoboCasa执行身份，旧资格不是当前验收。
- 后端首轮202通过/5失败（退役协议预期仍旧）；更新后215通过/1个fixture遗漏父记录字段。
  补全当前队列fixture，最后相关56项全部通过（与主批次重叠），无未解决失败。
  日志 `robotwin-retirement-tests{,-2,-3}.log`；前端58项及追加34项通过（有重叠），
  `robotwin-retirement-web-tests-{2,3}.log`。首次构建暴露已移除类型的旧预算分支，删除后
  `robotwin-retirement-web-build-2.log`通过。仅定向检查，不替代最终平台全量回归。
- 隔离服务第20轮PID696235：旧PID689069的49条运行全部终态、无子进程后正常退出。
  `robotwin-retirement-live-routes.json`核对旧POST路由消失、资格与v3创建仍存在；真实浏览器
  观察v3结果读取、旧批量选项disabled并显示退役，截图 `robotwin-retirement-browser.jpg`。
  未新跑GPU，不把旧原生证据重标为本轮身份验证。
- 清理已结束测试fixture4905文件330,433,653字节；逐文件摘要
  `robotwin-retirement-fixtures.jsonl.gz`、摘要 `robotwin-retirement-cleanup.json`。
  原生证据、环境、模型、下载缓存及真实历史记录保留。

尚未完成：旧service内的候选创建/执行核心、worker/runner和依赖它们生成历史fixture的
测试仍需拆除；当前公共入口已断开，不因此宣称旧代码清理完成。历史只读账本/录像模块
需与仍在用的RoboCasa媒体及生命周期代码区分。继续原生LIBERO/RoboCasa边界审计、
RoboDojo下载/数值对照、全部支持组合和最终全量验收；G1未完成，不合入main，G2随后接续。

### RoboTwin 旧执行核心拆除（2026-11-09）

移除 v2 候选 runner、配置 worker、旧 service 的预检/新建/排队/执行实现及旧请求模型。
只读历史查询、冻结摘要、候选媒体与取消/进程回收仍保留；读取历史不再依赖当前模型
资格。历史 ledger 的元数据格式及校验器仍保留，测试专用静态写入夹具独立于任何
模拟器/策略循环。共享 IPC、进程租约测试继续覆盖当前代码，不为测试保留退役执行器。

原生身份与资格输入清单移除已删除 runner/worker，纳入现行 reference/probe；旧资格
因此失效，后续必须新验证。没有改写已有 manifest 或原生结果。CPU 旧候选对照脚本
撤去 RoboTwin 已删除循环；现行 RoboTwin 使用 `test_robotwin_locked_evaluator.py`
直接加载锁定原模块的控制流测试，RoboCasa 原 CPU 对照保留，不宣称物理/模型等价。

定向首轮174通过、1失败和6个setup错误：历史图片夹具遗漏，以及单元素tuple拆除错误。
修正后追加相关102项全部通过（与首轮部分重叠）；中间一次命令引用不存在的测试文件，
未运行任何测试。日志 `robotwin-core-removal-tests{,-2,-3}.log`。未运行新GPU闭环或
浏览器回归，本单元无前端变更，不将之前闭环视为更新身份的验收。

已结束的独立测试fixture按逐文件摘要清理，清单 `robotwin-core-removal-fixtures.jsonl.gz`、
摘要 `robotwin-core-removal-cleanup.json`；真实历史、原生证据、下载与安装缓存保留。
RoboDojo第9轮资产下载继续进行，未停止或重复启动。G1仍待LIBERO/RoboCasa原生流程、
RoboDojo完整接入/数值对照及最终全量验收，不合入main；G2按原顺序接续。

### RoboCasa 原始 evaluator 委托边界（2026-11-09，在途）

新增 `robocasa_execution/reference.py`，校验固定 OpenPI evaluator 和 client 文件后加载
完整上游模块，通过独立策略进程替换策略调用端点；不重写 episode/reset/成功判定循环。
锁定脚本的 `eval_main` 读取 Args 未声明的 task_soup，因此传入明确任务顺序调用原始
`eval_env`，NumPy只在整段开始seed一次，策略RNG跨任务/episode连续，不插入reset/reseed。
原始代码只向Gym传split和seed；与旧边界额外传horizon等参数的做法区分，记录实际调用
参数，不能沿用旧控制流对照冒充等价。现有EGL旧模拟器释放保护继续明确记录在身份中。

`native_input.py` 传递原始 evaluator 已处理的三路224×224 uint8图像、16维float32状态
和prompt；策略worker新增 `predict_native`，直接使用输入，不二次resize、翻转或归一化。
复用现有模型实例、动作块传输、请求/模型/输入摘要、RNG连续性和进程所有权验证。
旧资格用的256×256原始观测入口仍保留。新输入模块摘要纳入模型binding，依赖文件及
已安装包版本纳入运行身份；修复RoboCasa资格清单残留的已删除RoboTwin worker路径。

原始stats与逐episode原生录像文件对应，缺失/矛盾拒绝；执行异常不计任务失败，失败
出口回收已构造环境及独立模型进程。当前是内部委托边界和开发CLI，尚未切换平台服务/
前端，旧RoboCasa执行核心仍待替换与拆除，不宣称G1完成或官方原生通过。

定向158、152、114项通过，最后调整实际Gym调用身份后的7项通过（这些批次有重叠），
日志 `robocasa-native-boundary-tests{,-2,-3,-4}.log`。已清理2338个临时fixture文件，
157,676,987逻辑字节，逐文件清单 `robocasa-native-boundary-fixtures.jsonl.gz`。
脚本语法检查通过，无前端改动。原生完整回归尚未执行。

依赖按 `reference-requirements.txt` 和 `setup_robocasa_reference.sh` 离线优先安装。
第一批10包全部来自本机缓存，712个安装文件无共享inode/其他环境导入路径，记录
`robocasa-native-reference-install-isolation.json`。首次冻结被本轮测试/安装导入生成的
6个pyc阻断；记录清单后仅删除这6个生成文件，改为禁止向固定源码写bytecode，再冻结
成功。未修改上游源码或旧manifest。新开发binding为
`robocasa-pi05-native-reference-binding.json`，不代表当前正式资格。

最小真实开发运行 `robocasa-native-reference-dev-1` 在原始模块导入阶段因缺torch失败，
没有执行任务或生成成绩；原生/模型进程700255/700257均退出，记录 `*-dev-1-exit.json`。
本机CPU wheel为cp312，离线解析证实不能供cp311使用；为避免重复安装整套CUDA库，
补取官方torch2.7.1+cpu（167.8MiB）。首次联网尝试受沙箱DNS限制；宿主安装已开始，
日志 `robocasa-native-reference-install-3.log`，当前安装及真实闭环尚待完成。


### 2026-11-09 G1：RoboCasa v3 原生任务序列服务（开发中）

新增 pretrain/target v3 冻结协议及 `robocasa_serial`，每个seed整段调用原始任务列表，
保留连续策略RNG，重试从全段首例重新开始。共用原生任务队列、取消、生命周期和录像接口；
将RoboTwin的进程监督器提取为 `native_policy_invocation.py`，保留双层进程所有权、
日志/时间预算、清退后读取结果规则。模型前向资格仍由现有独立模型注册表管理。
原生stats、每任务每episode录像和任务总数交叉核对，异常不计任务失败。

前端RoboCasa页切换v3，展示每划分50×50、target迁移成绩边界及整段重试规则，
录像按25案例分页。历史v2深链接不跳入v3执行。真实浏览器确认资格变化阻止创建，
760px标准缩放表单正常；截图 `robocasa-sequence-narrow.jpg`。完整运行/结果页面
尚待新资格及平台闭环验证；旧API/组合来源/旧核心仍待退役，不能称整模块完成。

定向后端45、21、3项通过（含重叠）；协议117项首次115通过2失败，仅目录预期条数
过期，修正后2项通过。沙箱中一批TestClient挂起已停止，不计通过。前端59项通过，
构建通过（仅现有大chunk提示）；最后调整RNG文案不改变运行语义。
日志前缀 `robocasa-sequence-*`。清理403个可再生pytest临时文件，50,957,099字节，
保留逐文件清单 `robocasa-sequence-fixtures.jsonl.gz`；未动真实数据、权重和缓存。

CPU torch2.7.1安装完成，JAX不进入仿真环境。真实dev-2在原生录像写入时缺少
imageio-ffmpeg而失败，没有发布成绩；进程清退已确认。按上游uv.lock锁定0.6.0，
本机缓存离线安装，安装脚本增加一帧录像写入/读回检查通过。dev-3原始CloseBlenderLid
单回合成功，独立开发CLI记录；不作为前端完整验收或官方成绩等价证明。
server-21 PID702453服务隔离开发目录；上一个服务49条运行均终态后正常退出。
当前协议/运行身份变化使历史正式资格失效，不能复用旧通过标记。


### 2026-11-09 G1：RoboCasa v2 公共执行入口退役

删除旧RoboCasa页面/专属样式及不再适用的页面测试，统一使用原生v3工作区。
旧HTTP创建、preview、execute、resume路由撤销；历史列表、案例媒体、取消和共享模型
验证保留，读取结果明确retired且禁止执行/恢复。v2从当前方案目录隐藏，描述文件仍供
锁定源码和历史证据读取。组合来源不再接受新RoboCasa/RoboTwin旧成员，旧批量不能
复制启动，历史子链接转为只读方案，旧预算编辑控件移除。调度器拒绝遗留v2入队记录。
v3方案不再跳往只支持旧来源的对比入口；统一原生结果对比仍是后续工作。

186项后端定向通过；55项前端通过，构建通过。首轮前端旧RoboCasa仍可选断言失败，
更新为不可选后通过。日志 `robocasa-retirement-*`；方案页面检查首条命令文件名写错，
没有执行测试，后续使用实际 `protocol-plan-workspace.test.cjs`。旧内部runner/service
执行方法及其fixture依赖仍待下一单元拆除，不宣称旧核心已完全清理。

原生dev-3完整读回317帧256×256/20fps，模型127次前向，两个所属进程均已退出；
`robocasa-native-reference-dev-3-readback.json`仅为单例开发证据。没有运行全量评测，
G1仍未完成，G2尚未开始；资格重验应在本轮核心删除稳定后执行，避免无效重复验证。

补充：方案页面11项检查通过；本轮649个临时fixture文件、61,385,491字节已清理，
逐文件清单 `robocasa-retirement-fixtures.jsonl.gz`。


### 2026-11-09 G1：RoboCasa 旧执行核心拆除

删除v2逐案例runner、worker、probe、创建/执行/恢复服务方法及对应重放测试。
原有控制流差异审计CLI仅针对已删除runner，也一并退役；当前原始evaluator测试
继续直接加载锁定源模块，补充只消费动作块前5步、不消费后部NaN的行为检查。
模型资格所需路径/JSON校验保留在model_registry，不再导入旧worker。历史服务移除
启动时录像后端检查和当前模型READY依赖，保留摘要/账本/媒体读取及残留进程清退。
新 `robocasa_history_fixture.py` 直接创建模拟历史文档，不调用模拟执行器；媒体、
比较和删除测试复用此fixture。原生能力、模型IPC及合成引用的native.py未删除。

154项相关检查通过。第二批30通过2失败，是旧调度来源测试尚未切换；改到现行
serial服务后9通过1失败，为删除保护需要的测试替身字段缺失，修正后12项通过。
日志 `robocasa-core-removal-tests{,-2,-3,-4}.log`。全仓仅做收集检查，8,201项可收集，
没有运行全仓回归。已保存清单并清理本轮四批可再生fixture；未清理真实历史产物。
说明文档改为当前v3责任边界和整段重试，旧run3/run4/run5不再作为当前已通过说明。

server-22 PID706412已验证当前方案目录只显示两套RoboCasa v3，截图
`robocasa-retirement-browser.jpg`；核心删除后仍需重载服务并生成新模型资格，随后
从前端创建开发小方案验证平台闭环。RoboDojo资产下载PID684653仍存活，不能因日志
停在9500文件而重启；以进程终态和完整下载报告判断结果。

### 2026-11-09 G1：RoboCasa v3 前端开发闭环与证据布局

server-23 PID708567加载拆除旧核心后的代码；前端重新验证模型资格
`595a212e38c54378`为READY，并创建方案`pp-0ee2d18db4d749569ed10abd3168bee7`、
执行`rcs-31377c877ba84307ae960185a875b071`。选择CloseBlenderLid、
CloseToasterOvenDoor各1次、seed7，保留原生900/450步上限；这是明确标记的自定义
开发预算，不是50×50正式全量方案。运行`8525fbeb3f3349c2`正常完成，成功0/2、
任务失败2、执行异常0，策略270次前向；不能将执行完成说成任务成功或官方等价。

两段录像分别完整读回451/226帧，256×256、20fps；HTTP Range返回206且字节一致，
浏览器分别播放到结尾。原生和策略子进程均已退出；外层registry的worker_identity
是仍在服务的主进程，不属于应退出的子进程。首个读回脚本误将其视作子进程而报错，
纠正检查对象后通过；没有修改冻结结果冒充平台内部已解码。
证据`robocasa-v3-frontend-readback.json`、`robocasa-v3-frontend-qualification-status.json`。

页面自动更新到完成状态；760px窄窗口核对通过，真实浏览器缩放尚未证明有效，
不记作通过。证据标题改为中文任务序列名，重试文案说明整段从头运行；录像显示高度
限制360px且保持图像比例，避免一段录像挤占整个结果页。构建通过，真实浏览器核对
两段录像显示高度均为360px。截图`robocasa-v3-result-narrow.jpg`保留开发页面证据。

RoboDojo第9次下载任务已确认退出124，未完成文件和断点均保留；已完成9898文件、
22,290,901,139字节。第10次下载继续复用本地文件和7个Range断点（session62613），
缺5467文件、18,978,611,972字节；不能把当前已占用磁盘空间当作完整下载通过。
G1原生等价审计、RoboDojo完整接入及正式全量验收仍待完成；G2尚未开始。


### 2026-11-09 G1：RoboCasa 全量方案身份规模修复

发现逐任务重复源码身份使50任务请求超过worker的4MiB上限；改成序列级公共运行身份
加有序任务/步数，预检一次采集公共信息，启动时独立重采并比对，不跨调用缓存。
多seed预检复用同次公共采集但保留各自Gym seed。旧冻结执行身份不会被原地升级，
之前两任务闭环仍是该提交前开发证据。正式新方案须在当前代码上重新冻结。

18项原始evaluator/IPC/结果检查及10项服务/冻结/生命周期检查通过，包含50任务
仅采集一次、第二次调用不复用旧源码身份、任务顺序/步数/seed/schema漂移拒绝。
实际独立RoboCasa环境50任务只读预检输出156,041字节、约0.23秒，未构造环境、
未加载模型、未执行评测；见`robocasa-compact-full-probe.json`。
两批pytest临时产物已保存逐文件清单并清理，见`robocasa-compact-cleanup.json`。
RoboDojo续传进程PID711257仍运行，未重启。当前server-23尚未重载此提交，
后续前端验证前需在全部运行终态后重载；不把旧进程视为已使用本次实现。


### 2026-11-09 G1：LIBERO 原始完整模块与独立依赖

原生产benchmark路径仍由平台重写回合循环，旧对照脚本仅提取metric函数AST并替换
观测转换；本轮补上完整原始模块加载边界，脚本保留原始ObsUtils图像/状态预处理。
核实锁定默认n_eval20、use_mp=true、num_procs20；当前serial方案不等于官方默认。
下一步需将生产评测委托给原始evaluator并重做协议/模型边界；本轮不是G1完成。

原libero环境缺robomimic；首次原始导入明确失败。优先复用官方pi05参考环境的依赖
版本及安装缓存，约束现有NumPy1.22.4、MuJoCo2.3.7、robosuite1.4.0、CPU Torch2.2.2。
首次补包因egl-probe缺CMake在构建阶段失败，未安装；从已核验缓存wheel提取独立
CMake4.0.2工具，设置其CMAKE_POLICY_VERSION_MINIMUM=3.5后构建通过，未改上游源码。
第二次安装38包，6包需准备（包括构建），仅torchvision和tokenizers实际下载，其他
复用缓存；完整metric导入通过。100包兼容检查通过，独立性审计changed=false。
pip check首次误用用户默认缓存权限失败，改项目缓存后通过，两个日志均保留。

48项定向测试通过；GPU空闲确认后，固定动作带2回合×12计分步对照完整原始模块，
38个记录事件的动作、state和RGB摘要逐项一致，进程exit0；未加载模型、未运行全量。
结果`libero-whole-metric-dev-1/result.json`，明确custom_serial_action_tape；
日志`libero-reference-install{,-2}.log`、`libero-reference-tests.log`、
`libero-reference-{pip-check-2,isolation}.log`。临时pytest文件清单和清理结果已保留。

新增包改变运行身份，旧模型/执行资格须重验；不改写旧证据或在途冻结。server-23
仍为旧服务进程，后续前端验证前需安全重载。RoboDojo下载PID711257已推进至
10000文件、23,488,902,362字节，继续运行，未重复启动或删除断点。

### 2026-11-09 G1：LIBERO 原始向量循环的策略与证据边界

新增MetricAlgorithm→本地RPC→MetricPolicy/独立worker，复用三checkpoint的既有模型
适配器；原始ObsUtils输出保持不变，严格校验相机/状态，精确恢复uint8像素，再做已声明
的模型侧resize。各向量环境独立动作队列，按环境索引推理；原生reset仅清队列和历史，
不重播模型seed。不跳过原生仍在执行的已成功或尾批多余环境；不做黑图/动作拼接回退。
新策略文件和RPC源码加入模型资格身份，旧资格不能作为本次正式通过。

metric_evidence整段调用完整原始metric.py，只观察原始向量调用，核对逐案例done累积
与原始返回成功率；保留原生初态摘要、完整控制步数、首次成功步及尾批排除记录。
视频采集不插入物理步或渲染调用；原生失败时录像标记partial，清理错误保留为异常原因链，
不遮蔽原始执行错误。生产API/新协议/调度/前端切换仍待完成，不宣称已替代旧执行器。

测试：75通过、1跳过（需显式开启的旧真实原生测试）；专用LIBERO解释器中完整原始模块
的合成双lane/尾批/预处理测试1通过；模型注册26通过；最后清理异常链和resize复用32通过
（重叠集合不相加）。沙箱模型注册TestClient挂起，已确认PID718506、SIGINT未退出后
SIGTERM终止；宿主重跑26通过，原未完成日志保留，不计通过。

真实开发冒烟第一次使用默认fork，两个原生子进程在eglCreateContext报EGL_BAD_ALLOC，
父进程exit1；失败日志`libero-metric-native-dev-1.log`保留。锁定main.py明确使用spawn，
新增启动方式检查和主入口摘要后，第二次以原生SubprocVectorEnv执行2环境各3计分步，
0/2任务成功、0执行异常，两段录像各4帧128×128完整读回，父进程exit0，子环境和ffmpeg
均退出、GPU无计算进程。证据`libero-metric-native-dev-2/result.json`，明确零动作fixture，
没有真实checkpoint前向或正式完整评测。未改变580驱动、上游脚本或相机实现。

本轮287个pytest临时文件、4,608,559字节已按清单清理，保留原生录像和失败复现记录。
后续顺序：新冻结协议区分上游20并行默认与自定义serial；新增原生worker/通用进程监督
及NativeExecutionService接入，冻结任务语言、运行身份和兼容checkpoint范围；前端切换
后退役旧写入口及重放核心，再做真实模型语义/原始流程对照和最终前端全量验收。
RoboDojo资产续传仍由PID711257执行，最后已确认10000文件；不因日志间隔重启。
G1未完成，G2尚未开始，整条依赖分支继续保留，不合入main或推送。

### LIBERO连续任务的原生入口（2026-11-09）

从63a5eb4继续，干净工作区。完整原始`evaluate_success`现可按冻结顺序连续调用任务；
只包装任务边界的语言选择与向量观察器，保留原始`task_str`引起的状态读取。
一次调用只播种一次，所有任务复用同一策略；失败重试整段序列，分套件报告。
策略worker升级v2冻结语言映射，不在切换语言时重置模型或动作队列。

15项策略/失败清理检查及独立LIBERO环境2项完整metric检查通过；后者使用合成向量
环境，验证跨任务推理顺序、warmup done排除、尾批额外lane、原始状态读取和恢复包装。
日志`libero-sequence-{unit,reference}-tests.log`。
真实原生开发调用`libero-metric-native-sequence-dev-1/result.json`：两个任务，各两
spawn环境、3计分步，4案例全部完成，0成功、0执行异常；4段128²录像各4帧全部读回。
父进程exit0，子进程/ffmpeg退出且GPU无计算进程。只使用零动作checkpoint fixture，
没有真实模型前向，也未运行正式默认预算。源码、驱动、原生相机实现未修改。

生产冻结协议、原生worker/服务与前端切换仍待完成，不能宣称LIBERO新版已验收。

### 复用独立策略进程监督（2026-11-09）

Simpler现有socket策略/原生进程生命周期抽到`native_rpc_invocation.py`，保留启动握手、
取消、总时限、日志预算、异常归类、进程组清理及清理后结果收集。基准仅提供工作目录
准备和结果收集；Simpler冻结身份新增公共实现摘要，旧身份不继续冒充当前验收。
相关23项检查通过（`native-rpc-supervisor-tests.log`），包括真实fixture子进程的失败、
取消、超时和清理失败传播；未重跑大规模基准。此次3个专用pytest目录208文件、
412,780字节已确认无运行引用后按逐文件计划清理，清单与日志为
`libero-sequence-fixtures-plan.json`及`libero-sequence-fixtures-cleanup.jsonl`。
上述真实原生开发录像、模型/安装缓存及历史数据保留。G1/G2及主线合入状态不变。

### LIBERO独立worker与真实OFT开发检查（2026-11-09）

新增`libero_execution/{native,worker,process,results}.py`，复用完整metric、向量观察器
和共用socket监督器；不复制原生rollout循环。冻结输入含源码/资产摘要及精确任务语言，
连接策略前重新校验；配置区分每任务次数与序列总数。进程解释器分别为libero和模型
自身环境，OFT/GR00T限LIBERO-10。按任务/原生lane复核完整结果和计分分母，排除额外
lane成功对分数的影响；每案例录像绑定具体清单及实际字节，解码状态不虚报。

最终21项相关检查通过（`libero-native-invocation-final-tests.log`），覆盖配置拒绝、
独立解释器、模型任务范围、结果/计分/录像身份、资产及语言漂移、异常关闭策略且不
发布成功结果。初轮19项也通过，新增检查后使用独立目录重跑；不是额外40项独立测试。

实际开发脚本`libero-native-oft-dev-1.py`使用本机已有OFT权重和模型manifest，独立
策略进程真实前向；原始evaluate_success连续两个LIBERO-10任务，各2个spawn环境、
3计分步。报告`libero-native-oft-dev-1-report.json`：4/4完成、0/4成功、0执行异常，
4次模型前向、2次原生algorithm reset、6批动作；只播种一次，未插入模型warmup。
4段录像各4帧、128²、20fps均完整解码。父进程及两个受监督进程exit0，登记进程组
已回收且GPU无计算进程。该短预算不能证明模型完整任务能力或官方评测数值等价，
也没有升级旧模型准入状态；正式记录须在后续前端流程新建。

待续：新版协议/配置冻结、模型准入身份、服务和调度派发、前端切换；之后再删除旧
LIBERO写入口和平台循环，复核共享依赖。全部代码完成后统一从前端执行完整回归。
RoboDojo下载PID711257仍在续传，最后确认11000文件、26,013,053,615字节；未重启。
G1未完成，G2尚未开始；保留依赖分支，不合入main、不推送。

本次两处pytest临时目录23文件、33,498字节已核对无打开引用后按清单清理；
`libero-native-invocation-fixtures-{plan.json,cleanup.jsonl}`保留逐文件记录。
真实OFT开发结果、录像及重现脚本仍是后续原生对照依赖，继续保留。

### LIBERO v2并行默认方案与序列契约（2026-11-09）

新增`libero-benchmark-default.v2`描述及目录摘要，直接绑定锁定main/metric/venv和
默认配置文件；本机列出的7项来源文件摘要匹配。每任务20次、20并行、spawn、600步、
5步零warmup；五套件130任务目录的2600案例只作分套件覆盖，不标为官方混合分数。
原始算法负责已成功lane继续执行、尾批额外lane排除和任务顺序。官方模型发布成绩的
可比性仍需逐模型验证，此描述不授予执行资格。

规划器仅在描述明确许可时接受use_mp/num_procs，旧LIBERO或其他基准不能误用这些
参数。新版次数/seed/步数/并行变化标为custom，拒绝任意初态子集和warmup改写。
新contract每seed生成一整段任务流，共享配置和策略；拒绝旧v1计划与缺依赖案例。

`libero-native-protocol-tests.log`记录131项规划/元数据/接口检查通过；含已有基准
回归及新契约检查，没有执行任何大规模原生评测。仅一个既有Starlette弃用警告。
专用pytest目录55文件、26,399,480字节在确认无打开引用后清理，逐文件记录为
`libero-native-protocol-fixtures-{plan.json,cleanup.jsonl}`。正式结果及模型资产保留。
下一步接通当前模型准入冻结、NativeExecutionService、调度与前端，再退役旧入口。
G1未完成、G2尚未开始，整个依赖链尚不满足合入main条件。

### LIBERO原生后端、准入与调度接线（2026-11-09）

从d7e27a4干净工作区继续。新增原生preflight/probe/service/API和严格请求预算，
挂载`/api/libero-executions`及共享生命周期。每seed的整段任务共用策略；队列保存实际
所选model_id，支持取消、完整重试、逐案例录像Range读取和删除引用保护。共用服务
身份/运行字段钩子现在接收冻结预检/执行上下文，其余四个服务保持原有行为。

提取`ModelControl.pretrained_binding`供原生准入使用，不再为此构造旧评测协议；
保留旧接口行为直到前端切换。新预检验证当前模型、权重实际字节、源码/资产和原生
任务语言，冻结模型及LIBERO独立解释器/元数据、驱动、代码和ffmpeg。复用Simpler
原有环境检查为公共实现。版本按PEP440比较；LIBERO安装THOP的旧拼写与锁文件
post版本等价，不需要重装。LIBERO通过显式已核验source路径导入，不依赖空editable
finder；模型环境按已登记Python版本验证，而非错误套用3.10.12。

当前只读环境检查：LIBERO100包/3.10.12、OFT104包/3.10.12、π0.5 203包/3.11.16、
GR00T82包/3.12.14，均通过自身环境路径和元数据边界检查；对应
`libero-service-native-environment.json`及`policy-*-native-service-environment.json`。
未修改环境、未安装依赖。130任务原生输入probe一次完成，21,046字节、约1.52秒，
无环境构造/模型/评测回合，报告`libero-service-130-inputs-summary.json`。

最终针对性检查`libero-service-final-tests.log`：120通过，覆盖新服务/预检、模型准入
与其他四个原生服务回归。随后进程启动排除继承PYTHONHOME/PYTHONUSERBASE并强制
禁用用户site，相关真实fixture子进程12项再次通过（`libero-supervisor-environment-tests.log`）。
完整应用挂载/启停另1项通过（`libero-service-application-tests.log`）。
初轮共享99项通过；新测试初写时错误调用旧通用执行函数及错误录像URL，分别2失败、
1失败，已修正测试后纳入最终120项通过；初始日志保留，不计作通过或原生执行故障。
仅既有Starlette弃用警告；没有运行平台全量或原生大预算回归。

6处pytest目录1,386文件、24,402,610字节已确认进程退出且无打开引用后按清单清理，
`libero-service-fixtures-{plan.json,cleanup.jsonl}`保留逐文件证据。真实OFT开发录像、
历史数据、安装缓存和模型保留。RoboDojo下载PID711257确认仍活跃（约1小时28分），
不得因日志间隔重启；开发服务器PID708567仍是旧代码实例，前端验证前需安全重载。

后续：将完整原生metric/观察器依赖移出旧protocol_execution，再切换前端和退役旧
LIBERO写/重放入口；为当前模型生成新准入记录，核对真实模型与原生流程后，待全部
代码完成统一前端全量回归。G1未完成、G2尚未开始，不合入main或推送。

### LIBERO原生依赖独立（2026-11-09）

完整原生metric加载器和逐lane证据观察器已移到`libero_execution`。新版预检身份
不再冻结旧protocol_execution三个文件；旧契约暂复用新加载器的来源清单，便于随后
退役旧写入口而不误删新版执行依赖。迁移不改变原生评测算法或策略调用语义。

`libero-native-relocation-tests.log`32项通过；独立LIBERO解释器加载原始metric的
`libero-native-relocation-reference-tests.log`另2项通过（14项上游弃用警告）。
完成的134个临时fixture文件共627,784字节已按清单清理，保留
`libero-relocation-fixtures-{plan.json,cleanup.jsonl}`；正式数据、缓存不变。
G1继续前端切换及旧写入口退役，尚未执行完整回归；G2未开始。

### LIBERO前端原生工作台切换（2026-11-09）

LIBERO页改用六基准共用NativeEvaluationsPanel，连接`/libero-executions`，冻结所选
checkpoint而不调用RoboTwin/RoboCasa的模型验证接口。新版方案默认v2，显示并支持
原生use_mp/num_procs许可调整，严格解析布尔值。展示整段任务序列、每任务次数、
并行数、选定套件统计、逐案例初态摘要/成功步/agentview录像，录像失败单独说明。
旧前向记录显示“待当前身份核验”，不把READY历史记录当作当前原生通过。模型验证
链接携带实际算法；安装说明更新为独立envs路径。旧组件和写API下一步统一退役。

`libero-native-ui-tests-final.log`73项通过，`libero-native-ui-build-final.log`构建通过
（既有大chunk提示）。首轮两个新测试失败分别为文本空格断言和测试harness未加载
external-models，已修正；初轮日志保留。未运行全量平台或大预算回归。

真实浏览器前端创建`pp-e98ac682745b41079172d16af2826a9e`：2个LIBERO-10任务×2次×
3评分步、2并行，自定义差异清楚展示。OFT预检准确拒绝代码/环境变化前的旧资格，
没有创建执行或启动回合；该计划保留给后续当前模型验证。760×900和1265×900截图
及可见DOM检查无横向溢出/文字重叠，响应式过渡动画完成后侧栏正确收起。加载和
资格失败状态已检查；运行/完成、案例视频的真实UI检查与浏览器缩放仍待完成。
证据`libero-native-ui-development.json`及`libero-native-ui-{narrow,wide}.jpg`。
开发服务器确认50条运行均终态后安全重启，当前server24/PID733945；下载10/PID711257
仍活跃约1小时46分，未打断。G1未完成、G2未开始；不合入main、不推送。

### 旧LIBERO前端代码移除（2026-11-09）

在新版工作台替换后，删除不再被产品引用的LiberoTasksWorkspace、ProtocolExecutionPanel、
libero-task-state及专用CSS；删掉仅覆盖这些组件的测试和harness导入。方案删除/导航、
共享轮询与新版工作台的检查保留，77项针对性检查通过，构建再次通过。共享task-workspace
样式仍供方案/对比/旧批量页使用，仅去除已无组件引用的LIBERO/RoboTwin旧选择器。
日志`libero-legacy-ui-retirement-tests.log`和`libero-legacy-ui-retirement-build-final.log`。

执行说明改为当前原生版本及验收边界，历史长说明可从Git恢复，未删除实际历史数据。
剩余旧写接口/组合批量入口/协议目录资格需一起退役；对比模块还需接入新原生结果。
此次不声称完成后端退役或大规模验收，不合入main；G1继续，G2未开始。

### 旧LIBERO与组合批量写入口退役（2026-11-09）

从003c26c干净工作区继续。删除旧`protocol-executions`的options/preview/create/
execute/resume以及`composed-evaluations`的新建/复制/创建运行/启动/恢复接口。
历史查询、案例、导出、归档、取消和共享删除引用保护保留；读取投影显式retired并
关闭父记录和成员可执行/恢复字段，不改写冻结原文。真实服务1条旧执行仍可读取。
旧内部编排/执行代码仍被历史账本、对比及生命周期引用，下一步拆分后移除。

旧批量评测页及其专用状态、样式、组件测试已删除，旧深链接清空旧组合ID并返回
当前方案页。资源模块的组合场景任务不受影响。三份旧LIBERO协议标为retired，
目录仅展示8份当前协议；HTTP预览、新建、复制拒绝旧版本，历史快照仍可读。
新版方案和前端测试改为LIBERO v2每任务20次，不再默认引用历史50次串行档案。

后端`legacy-evaluation-api-retirement-tests-final.log`224通过、2失败；两个测试适配
问题为误删仍被保留测试引用的import、跨协议冲突测试仍选已退役档案。修正后仅重跑
这两项，`legacy-evaluation-api-retirement-recheck.log`2通过，其他224无需重复。
初轮104通过、1失败来自旧平台档案已失配的源码摘要；该旧执行准入测试随旧写入口
退役移除，未修改历史摘要或将旧源码检查冒充通过。旧HTTP写路由测试删除，新增
退役边界、只读结果、历史取消/归档和分页检查；相关历史生命周期检查继续保留。

前端`legacy-evaluation-ui-retirement-tests-final.log`70通过；首轮69通过、1失败是
默认fixture改为v2后旧测试重复使用同ID，已改为真实退役描述与当前描述的选择检查。
`legacy-evaluation-ui-retirement-build-final.log`构建通过，仅既有大chunk提示。
没有运行全量平台或原生大预算评测。

确认50条运行均终态后重启为server25/PID738209。真实HTTP核验10个旧写路径均405、
三份旧LIBERO预览均410、新原生options200、目录8项；证据
`legacy-evaluation-retirement-http.json`。真实浏览器核对旧批量链接回到方案页、侧栏
不再出现旧批量入口，新建下拉仅含当前8份协议，默认LIBERO原生v2；截图
`legacy-evaluation-retirement-browser.jpg`。此前创建的4案例开发计划继续保留待新模型资格。

测试进程结束且递归lsof无打开引用后清理3处临时fixture目录，1300文件169,379,290字节，
逐文件清单`legacy-evaluation-retirement-fixtures-{plan.json,cleanup.jsonl}`。实际历史、
模型、安装缓存未删除。下载10/PID711257仍活跃约2小时，已验证11,500文件29,542,025,892
字节；没有因日志间隔重启。G1未完成、G2未开始，依赖链未合入main、未推送。

### 旧组合编排核心移除（2026-11-09）

从66ff49e干净工作区继续，移除ComposedEvaluationService的新建/预检/复制/版本选取、
跨存储创建重放、派发/恢复及相应请求模型；生命周期包装器不再维护这些旧写分支。
RoboTwin/RoboCasa组合来源桥仅保留历史读取和取消，删掉已无调用的旧派发验证辅助函数。
没有移动旧执行器到测试中继续维护，旧编排测试直接退役；账本读取用小型明确伪造的
SQL fixture验证，不含模型或原生运行资格。

保留定义/来源/运行摘要校验、完整历史导出、独立子项结果、错误显式呈现、取消重试、
归档及删除源方案后的解除归档保护。内部历史读取也关闭can_resume，已不存在任何
create/create_run/execute/resume或_finish_creation/_dispatch方法。未改写真实历史记录
或删除历史数据库中的旧幂等键；新建空库不再创建无用途的keys表。

`composed-history-retirement-tests.log`64项通过；继续删除来源桥无调用辅助函数后，
`composed-history-final-tests.log`43项通过，覆盖历史结果桥、完整应用挂载与新版LIBERO
服务。仅既有Starlette弃用警告；没有运行全量平台或原生大预算回归。本次无前端改动。
完成的两处fixture目录1032文件214,775,923字节，经递归lsof确认无引用后清理；
`composed-history-fixtures-{plan.json,cleanup.jsonl}`保存逐文件清单，实际历史、模型和
安装缓存保留。下载10/PID711257仍活跃约2小时9分，保持同一进程；server25/PID738209
尚未加载本批内部清理，完成旧LIBERO核心拆分后再统一安全重载。

下一步移除旧LIBERO内部启动/重放，同时保留其历史账本及对比读取共享依赖；随后
接通新原生结果对比、生成当前模型准入并完成真实闭环与正式完整验收。G1未完成、
G2未开始，整条依赖链仍不满足合入main条件，不推送。

### 旧LIBERO执行核心退役（2026-11-09）

从4a9fb4d干净工作区继续，删除旧bindings准入/运行身份探测、逐案例worker、
任务worker及前缀/RNG重放编排、旧请求模型和专用验证脚本。历史服务仅保留摘要
核验、只读分页/结果、取消；历史controller账本及终态清理单列，不含启动或恢复。
旧protocol_cases排队记录明确拒绝执行并清理控制器子项，不会启动模型。冻结原文、
已完成结果、历史对比、删除保护保留，真实历史和旧数据库幂等键未删除。

生命周期拆出只读记录包装器；原生服务仍使用原有预检/派发包装器，去掉旧LIBERO
特殊写分支。慢预检不阻塞取消、迟到派发防护、并发删除等测试迁至新版LIBERO服务。
历史对比fixture显式构造合成证据，不再借用旧执行器造数据。新历史测试覆盖取消
控制器/子项、运行所有权删除屏障、删除后的完整/紧凑结果、重启不误报成功、遗留
队列拒绝与容量释放。RoboTwin身份测试fixture补齐其原生合同字段并指向当前v3。

`libero-history-retirement-tests.log`110通过、2失败；失败为历史对比测试仍patch已删除
的旧方法，修正后`libero-history-final-tests.log`中这两项通过。该后续批次15通过、
1失败来自RoboTwin旧fixture缺少execution_contract；补齐后
`libero-history-recheck-tests.log`26通过（含新版生命周期及历史队列测试）。
`libero-core-retirement-collection.log`8112项收集成功，只检查导入，不是全量回归。
未运行原生大预算或全量平台测试。本次无前端变更，不重复构建。

三处已结束临时fixture经递归lsof确认无引用后清理508文件51,755,377字节，逐文件
清单`libero-history-fixtures-{plan.json,cleanup.jsonl}`。模型、缓存和实际历史均保留。
旧策略通道中的benchmark-policy/RNG兼容支路仍需移除，共享128→256图像变换须
保留给新版原生metric；下一步继续该小单元后再统一安全重载服务。下载10持续运行，
没有因日志间隔重启。G1未完成、G2未开始，整条依赖链未满足main合入条件，未推送。

### 旧任务策略/RNG兼容通道移除（2026-11-09）

在a486d3d上继续删除已无执行方的benchmark-policy配置、RNG编码/存档/恢复及证据
模块，移除控制服务、模型配置和通用PolicyCore中的旧任务会话分支。旧配置标记
或local-vla-policy.v4明确拒绝，不能静默改成逐回合重播种。通用RPC既有逐回合行为
保留；128→256 PIL双线性变换移至当前libero_metric，三模型reset_episode、连续
随机流、逐lane动作chunk和原始动作数值保留，并迁移仍适用的模型reset测试。
运行身份文件清单同步移除死文件；未修改任何已有模型manifest或准入证据。

`libero-policy-retirement-tests.log`171通过、1跳过、3失败。平台环境未安装torch，
跳过的完整原始metric模块在独立LIBERO环境补测：
`libero-policy-native-module-tests.log`2通过，仅上游弃用警告。三个失败来自无protocol
的未支持模型fixture，应继续返回原有明确拒绝；调整退役检查后
`libero-policy-recheck-tests.log`36通过。覆盖通用RPC、物理IO、checkpoint转换、模型
控制、原生metric图像/动作、队列和历史保护。合成原始模块测试不构成物理闭环或
官方模型路径等价验证，未运行大预算/平台全量回归。

`libero-policy-retirement-oft-runtime.json`通过实际OFT独立解释器读取最终代码/包
身份，Python3.10.12，代码摘要aa9dbf856938c0fc21acbdb2e158ac9961757f83efcd3b617ac90e9f62005e40；
不是新模型资格。两批测试临时数据220文件5,710,679字节，原始模块fixture2文件
1,054字节，经lsof确认无引用后清理；逐文件清单分别为
`libero-policy-fixtures-*`、`libero-policy-native-fixtures-*`，实际历史和缓存保留。

确认50条运行全终态后停止server25并启动server26/PID743310。真实服务检查
`libero-core-retirement-http.json`：health正常，六个新版原生options全部200，四个
旧LIBERO写入口405，1条旧执行可读且retired/不可恢复，50条运行仍全终态。
本轮无前端代码变化，不重复浏览器/构建。下载10/PID711257保持运行；下一步接通
新版原生结果对比，再处理当前资格、原生完整验证等剩余G1范围。G2未开始，当前
分支仍依赖未验收工作，不合入main、不推送。

### RoboDojo共享服务签名补齐（2026-11-09）

结果对比接入前检查发现RoboDojo的identity/run_fields尚未接受共享服务新增的
preflight/execution参数，真实新建/入队将TypeError；options200无法覆盖此问题。
补齐两个签名，复用现有`test_robodojo_service.py`创建、队列、恢复、取消、媒体及
生命周期测试，`robodojo-shared-hooks-tests.log`12通过，不代表原生物理验证。
退出且lsof无引用后清理44个合成fixture文件1,833,891字节，符号链接另记
`robodojo-shared-hooks-fixture-links.json`并只删除链接本身；逐文件清单为
`robodojo-shared-hooks-fixtures-*`。server26尚未加载此两行修复，下一次服务重载
一并生效；当前无在途评测。G1继续结果对比，G2未开始，未合入main/推送。

### 六基准原生结果对比后端（2026-11-09）

接入六个当前原生来源，复用SQLite只读快照、删除边界、不可变报告和分页导出；
精确校验冻结合同、最新整段调用和案例结果，不拼接重试前缀。不启动环境或模型探测。
模型/checkpoint身份与物理条件分开；缺少初态或清理证据不提供分差。新增执行分别
保存方案名称与执行名称，逐例录像链接绑定调用/运行/案例/相机。ManiSkill明确
采用success_once；所有对比均不授予官方成绩资格。RoboCasa真实旧开发结果缺少
initial_state_sha256，已明确标为缺项，后续需要在原生观察边界补齐。

证据根目录下native-comparison-tests.log106通过，final-tests.log168通过；
补充checkpoint身份后models-tests.log42通过，最终方案名称与账本校验版本
names-tests.log92通过。均为隔离fixture接口测试，不是全量或物理验收。
两份historical-development-read/development-case-evidence JSON只读核对旧开发数据库，
不作为新版验收；Simpler同条件可显示内部差值，RoboCasa缺初态明确抑制差值。
退出且lsof无引用后清理四组fixture共1840文件131,898,208字节及182个符号链接本身，
逐文件清单与完成日志为native-comparison-fixtures-*及fixture-links.json。
前端尚待接线，server26尚未重载本改动；G1未完成、G2未开始，未合入main/推送。

### 原生结果对比前端接线与证据（2026-11-09）

来源选择切换为六个当前原生namespace；方案页和原生执行详情加入精确对比链接，
报告返回各自新版执行页面。保留旧快照读取但关闭旧来源的列表与新建比较入口。
内部同条件差值遵循后端证据完整性，不再误用官方等价资格隐藏内部差值；页面持续
标注非官方成绩。案例展示主成功指标、整段重试范围和相机录像链接/摘要/大小。
补充表格明确列宽、行距、边界和长文本换行，窄屏保留表格内部横向滚动。

构建native-comparison-web-final-build.log通过（既有chunk体积提示）。
相关四组交互测试初次84通过/1失败，为新增测试的跨VM数组原型问题；修正后
又发现测试请求匹配缺少查询串，最终native-comparison-web-recheck2-tests.log
对比20项全部通过；其他65项原生任务/方案/轮询用例此前已通过，无实现回归失败。

确认50条运行全终态后停止server26并启动server27/PID747430/session81377，
隔离开发数据库不变，资产下载10保持运行（已记录12000文件）。真实浏览器从
前端选择两份既有Simpler开发记录并生成pcr-522459f04d9f57ce7e9bf73b1312c38779ed0e30696e2473c661bb6a27890716，
1/4与2/4、内部差值-25百分点；四例录像索引均绑定原生调用。验证加载、完成、
空列表、缺失执行错误和刷新恢复同一快照；1265宽屏与760×900窄屏无文字重叠，
窄屏侧栏过渡结束后正常收起，证据表在自身容器横向滚动。实际浏览器缩放与运行中
状态仍待覆盖，不能以改变viewport替代缩放。native-comparison-web-browser.json及
wide/narrow/missing截图保存于证据根目录，快照保留供随后验收回看。
这些旧开发结果仅核对界面/关联，不作为新全量验收。下一步补齐RoboCasa逐例初态
和实际资产身份；G1未完成、G2未开始，整条依赖分支未合入main/推送。

### RoboCasa原生逐回合初态证据（2026-11-09）

在原始Gym对象的reset返回后只读记录模型XML、float64模拟状态、回合元数据、
NumPy/环境RNG及原生时间步摘要，原样返回reset结果；不增加reset、step、成功检查
或RNG调用。每任务保存有序初态sidecar，结果收集核对任务/划分/次数/顺序/摘要及
字段完整性，并将逐例initial_state_sha256和sidecar资产关联到正式结果。缺失或
被篡改的证据按执行异常处理；旧结果不回填。实际网格/纹理内容身份仍待下一单元补齐。

robocasa-initial-evidence-tests.log23通过；补充不完整但重新签名的文件拒绝后，
robocasa-initial-evidence-final-tests.log24通过（锁定原始evaluator配合合成边界）。
独立robocasa环境、GPU0的CloseBlenderLid/pretrain/seed7最小原生reset成功，
robocasa-initial-state-native-check.json/log记录176维状态，两次读取相同，NumPy
RNG及返回观测不变，环境正常close、进程退出0。上游Gym观测空间警告仍原样保留；
此次没有模型推理或完整rollout，不能称为原生评测验收。
退出且lsof无引用后清理两组测试fixture共145文件59,466字节及20个符号链接本身；
清单与完成日志robocasa-initial-fixtures-*，真实原生精简结果保留。server27尚未
重载本单元；后续资产身份改动稳定后一并重载/重验。G1未完成、G2未开始，不合入main。

### RoboCasa评测资产内容身份与公共校验（2026-11-09）

将既有完整资产校验迁至local_platform/robocasa_assets.py，评测和合成共享相同
字节/文件集合/链接稳定性检查，保留原清单schema和路径，不复制或修改运行资产。
五类合成运行模块、展示扫描、迁移工具及42个provider源码依赖声明随迁；这只是
G1所需的公共依赖整理，不是G2功能完成，也不恢复历史43项MimicGen通过状态。
新增config/runtime-specs/robocasa/assets.json固定当前清单摘要。评测sequence冻结
和worker启动分别做一次完整字节核验，多任务/seed共享当次身份，不按回合重复；
native comparison要求assets_verified及content_digest，旧清单不足以开放分差。

robocasa-shared-assets-tests.log878通过（既有参数化资产/迁移/本地化/合成边界与
新增原生绑定测试），service-tests.log7通过，comparison-tests.log8通过/35未选。
篡改同大小文件并恢复mtime仍被新鲜SHA检查拒绝，旧清单未被重写。
独立robocasa环境实际核验124,376文件、24,613,429,560字节，通过并保留
content_digest=d944ed5b99adb2af9b6a4d597aa755215a7318be6ba1f29bc730fd472365f0b1；
耗时108.26秒，robocasa-evaluation-assets-readback.json/log。原125秒元数据预算
改为300秒，允许有界I/O争用；慢预检仍在独立工作路径，不把资产清单读回当字节验证。
未重跑真实reset/模型/rollout，此单元是资产身份验证，原生完整验收仍待进行。

三组退出且lsof无引用的测试fixture清理7491文件28,646,611字节、100符号链接
及1个专门用于拒绝特殊文件测试的FIFO。普通文件完成日志、链接清单和额外FIFO
清单为robocasa-shared-assets-fixtures-* / fixture-links.json / fixture-special.json；
首次空目录rmdir发现FIFO后单独记录核对再清理，未涉及真实安装、缓存或历史数据。
server27尚未重载初态/资产单元；下载10保持运行。G1未完成、G2未开始，依赖链
未满足main合入条件；本地保存，不推送。

### 当前续跑检查点（2026-11-09，8dfaa8b之后）

确认50条运行全终态（44成功/4执行异常/2取消）后，停止server27并启动
server28/PID750627/session57073，数据仍为maintenance/native-modules-20261108/
robodojo-live。native-comparison-server28-http.json记录health及六个当前原生比较
来源全部200，数量分别LIBERO0、RoboDojo3、ManiSkill4、Simpler2、RoboTwin1、
RoboCasa1。这些是既有开发记录，未新增或重算评测成绩。新服务加载初态及资产单元。
下载10/PID711257仍活跃，约3小时15分，最近已记录12000文件/31,878,199,079字节；
4小时外层预算尚未到达，不因日志间隔重启。下一步继续当前资格/原生验证与RoboDojo
资产就绪后的最小新驱动验证，再完成G1剩余验收；G2按原顺序随后自动继续。

### RoboDojo同模型通信数值隔离（2026-11-09）

新增validate_robodojo_policy_transport.py的--paired诊断，在同一原始Model实例
中对照直接/原生WebSocket调用，仅在两诊断分支之间恢复JAX key，正式reset/RNG
不变。固定seed0当前18文件核验后GPU0六次真实CUDA推理，2,100动作逐值一致、
最终key相同，reset不回退RNG；py_compile和真实工具退出0。详见RoboDojo接入
文档及robodojo-policy-transport-paired-1/summary.json。跨进程与历史输出仍有
0.00375552–0.00532160差异，原因尚未确认，未授予原生闭环或官方成绩资格。
小型原始输出保留用于诊断，无新模拟器/全量评测产物。下一步核实并接入seed1/2
检查点，现有完整资产下载10仍在运行。G1继续，G2尚未开始。

### RoboDojo 三种训练 seed 的固定安装来源（2026-11-09）

在同一官方数据 revision 63fcc045 的 joint-1/59999、joint-2/59999 树中核实
推理文件清单，新增 seed1（18 文件、12,440,763,985 字节）、seed2（25 文件、
12,441,351,621 字节）的固定 inventory 摘要。安装器沿用断点续传、逐文件摘要
和互斥锁；不下载训练状态，不改动现有独立环境。先按内容摘要复用 seed0 的
8 个文件、108,428 字节，再为其余文件启动各 2 workers 的下载（PID752902、
752907，日志 robodojo-pi05-seed{1,2}-download-1.log）。下载尚未完成，未声明安装通过。

安装器/资产校验定向测试 20 passed（robodojo-seed-install-tests.log）。测试退出后
确认无占用并清理 38 个可再生文件、5,942 字节和 11 个测试链接，逐文件清单及
日志为 robodojo-seed-install-fixtures-*。真实权重、缓存、完整资产下载10均保留。
模型与计划的三 seed 绑定随后实现；此安装来源单元不授予新执行资格。

### RoboDojo 三 seed 执行绑定（2026-11-09）

执行合同和预检升级到 v2：按配置 × seed 拆分独立调用，完整范围为 162 次原生
调用、6,300 个案例；各调用绑定同 seed 的训练配置、检查点和布局。未调整原生
reset、warmup、动作、终止或统计。共享源码、运行环境和资产每次预检只核验一次，
每种权重各核验一次；最小资产组件仍严格限 stack_bowls / seed0。请求显式指定的
模型与计划 seed 不一致时在昂贵预检前拒绝，省略时由计划逐项确定。

预检记录逐 seed 权重摘要与训练配置，汇总摘要不再表示单一权重；比较页按种子
列出真实检查点。v1 旧输入仍可只读，但执行合同变化使旧执行不能继续入队；未改写
历史记录。三种候选模型均保持 NATIVE_VALIDATION_PENDING，安装完成不自动变为通过。
原生策略入口和通信诊断均增加 seed 选择，显式覆盖官方 deploy 的 seed0 训练配置。

定向后端 84 passed；前端两组 27 passed，build 通过（现有 chunk 大小提示）。
第一次测试 2 failed / 76 passed 为新夹具未创建输出目录和未同步检查点汇总摘要；
第二次 3 failed / 78 passed 为控制面未安装 YAML，改用夹具替身后最终通过。
独立策略环境实际 CPU 检查 seed0/1/2 全部退出0：各原生训练配置均完成三相机、
14维状态、50×14动作结构及 tokenizer 检查，未加载权重或模拟器。
证据 robodojo-three-seeds-*-tests.log、*-web-build.log、robodojo-policy-seed{0,1,2}-schema.log。

确认原50条运行全终态后重载为server29（session15204）。真实浏览器模型页显示
3个固定检查点及待验收状态；HTTP三个旧RoboDojo记录仍可读，截图与读回为
robodojo-three-seeds-web.png / -http.json。此处仅覆盖正常宽屏登记页面，未重复宣称
缩放、运行状态或完整原生评测已验证。三组测试退出且lsof无引用后，保存清单并
清理1,297文件、54,882,148字节、178测试链接；robodojo-three-seeds-fixtures-*。
实际资产/权重下载仍在进行，原生闭环、每种权重GPU推理和正式全量计划仍待完成。

### 当前 LIBERO 三模型前向、输入语义与前端闭环（2026-11-09）

在 ec796af 上从真实模型页重新验证当前安装，π0.5 / OFT / GR00T 新记录分别为
8cf882009a85405e / 9d207334f7294910 / f59d60ff95b54b7e，全部 READY；耗时
71.87 / 30.83 / 62.75 秒。旧记录不修改。模型选择框显示短 ID，避免同名新旧版本
无法区分；native-model-version-label-build.log 构建通过，浏览器已核对标签。

三模型均通过前端选择已有自定义方案 pp-e98ac682745b41079172d16af2826a9e，
预览、冻结并提交：LIBERO10 两任务、每任务2例、3评分步、seed10000、2并行环境。
新执行 OFT lbr-d466d53be39a4a0c97de92d64ac6f10f / run f64d2fc9549542aa，
π0.5 lbr-427ec063c80e4230bd1b1415c646a929 / run 968dfa345be148fe，
GR00T lbr-4b976e88c10c44ee806b38a10726d886 / run 436dfedb2d6743cf。
均完成4例、成功0、执行异常0，清理完成；每次6次动作批、4次模型前向、2次reset，
按原生向量环境索引调用、只在开始设策略seed。3步预算仅验证链路，不能作为成绩。
12段关联录像逐文件摘要及完整ffmpeg解码通过，每段4帧；冻结结果中的
video_decode_verified 仍为 false，外部读回没有回写旧结果。浏览器实际播放GR00T
首例到结束，128×128、0.2秒、readyState4、无媒体错误；截图
libero-groot-case-video-played.png。运行态截图 libero-oft-native-ui-running.png。

当前原生fixture的 CPU 输入映射也与固定官方函数对照：π0.5 两图像/状态、OFT
两图像/归一化状态、GR00T 两视频字段/七状态字段及语言均逐值一致。使用原始函数体，
未改写上游。OFT 首次诊断误从 config.json 读取统计而失败，修正为官方
 dataset_statistics.json 后通过；后续重复宿主检查不算独立验收。此项只证明输入
预处理映射，不证明模型输出、原生摄像机分辨率或完整评测协议等价。当前原生metric
128像素图像经明确的模型侧转换输入checkpoint，不冒充官方模型256像素评测配方。

精简证据位于 maintenance/native-modules-20261108：libero-current-forward-2-summary.json、
libero-native-{oft,pi05,groot}-ui-readback.json、{pi05,oft,groot}-current-native-preprocessing.json。
这些小型当前结果、录像和固定输入继续供后续对照；无临时pytest夹具。本轮未跑全量，
浏览器实际缩放矩阵仍未验证；G1继续，G2尚未开始，整个依赖链尚不能合入main。

### RoboDojo 下载续传状态（2026-11-09）

完整资产下载10达到4小时外层预算并退出143；确认PID711256/711257均退出、锁可取得后，
启动下载11（session77264，robodojo-full-assets-download-11.log），复用全部已下载内容。
下载10最后进度12,500文件、35,716,558,085字节，不能据此称完整安装成功。

seed1/2此前HTTPS低吞吐但有写入，停止所属进程后尝试既有aria2。4个HTTPS连续前缀
复制并SHA核对，共472,091,611字节，原件保留；清单 robodojo-seed-aria2-prefix-reuse.json。
aria2遇TLS连接提前终止，未关闭证书检查；确认其父子进程退出后恢复HTTPS断点续传。
现为seed1 PID762368 / session66967 / 8 workers，seed2 PID762381 / session38217 /
4 workers，日志 robodojo-pi05-seed{1,2}-download-3.log。失败aria2临时副本暂保留，
安装成功且验证保留副本后再清理；不把稀疏aria2文件大小当连续下载长度。资产和权重
仍未全部就绪，不使用下载中的资产启动原生评测，未修改驱动或任何环境依赖。

### LIBERO 三模型真实输出与原生调用对照（2026-11-09）

新增可重复工具 scripts/validation/validate_libero_policy_parity.py。用当前模型manifest
重新核验全部权重字节、固定源码和真实观测fixture，每个算法只加载一次模型，再分别
执行原始官方函数路径和平台adapter：连续两次推理、回合reset后第三次推理。各分支
只在开始设同一个seed42，分支内回合reset不额外回退RNG。共18次真实CUDA前向，
GPU0顺序执行，未启动模拟器、未改上游源码、模型、协议或准入身份。

| 模型 | 每分支形状 | 声明的float32有界输出对照 | 原始值差异 |
| --- | --- | --- | --- |
| OFT | 3×8×7 | 逐值一致，0裁剪 | 原生float64→float32；144值舍入，最大4.4614e-9 |
| GR00T | 3×16×7 | 逐值一致，0裁剪 | 原生float32亦逐值一致 |
| π0.5 | 3×10×7 | 逐值一致 | 24个夹爪值小于−1，最小−1.003699995；另有float32舍入 |

π0.5另外用当前LIBERO环境的原始PandaGripper.format_action处理两侧30个命令，
最终30×2夹爪命令逐值一致；其符号映射使本fixture的裁剪不改变夹爪控制。此CPU
边界检查未运行机械臂或证明整段状态轨迹等价；不能将有界输出相同说成原始输出
完全相同。三个模型均未因此获得官方评测或跨进程可复现资格，原生benchmark的
128→模型256图像转换仍保持明确披露。

证据目录 libero-oft-native-parity-2、libero-groot-native-parity-1、libero-pi05-native-parity-1
各含summary.json和actions.npz，汇总libero-three-model-policy-parity-summary.json。
π0.5夹爪证据gripper-boundary.json；OFT第一次启动路径误写为envs/oft，退出127且
未加载模型，随后改用登记的envs/policy-oft成功。三个实际模型工具均退出0，最终
py_compile通过。OFT工具运行时随后去掉一个未使用import，其执行版本已按报告SHA
保存在executed-script.py；语义未改，不重复跑GPU。原始小型输出继续用于原生差异
审计，无需清理的模拟器或pytest夹具，缓存全部保留。G1未完成，G2未开始。

### 资格状态可读性与 RoboCasa 当前资格（2026-11-09）

真实浏览器760×900显示长模型名会截断select末尾验证状态。新增独立可换行的模型名、
短ID与状态文本；验证中显示后端实际阶段（排队、安装身份、原生观测或模型前向），
不推断百分比。前端构建通过、既有工作台/模型绑定27项通过，日志
native-model-validation-stage-{build,tests}.log；截图robocasa-validation-stage-760.png
实际显示新模型READY，未声称截图覆盖加载阶段。已恢复默认视口；实际缩放仍待验证。

从前端发起RoboCasa新资格107d672678384617，当前真实原生观测与50×12前向通过；
robocasa-current-qualification-2.json记录资格文件摘要。旧595a212e因配置/环境身份
不同保持不可用，未复制旧通过状态。原方案pp-0ee2d18db4d749569ed10abd3168bee7也被
当前规划器身份检查正确拒绝。通过详情页“复制并调整”保存新方案
pp-abe90f0bc8cb4b48878254af0163bcd1：CloseBlenderLid、CloseToasterOvenDoor各1例，
保持原生900/450步与任务顺序，清楚标记2例自定义范围，原方案只读保留。
新方案前端资产预检通过，已提交冻结创建；尚未据此声明本次闭环或完整评测通过。

下载11因HTTPS TLS提前终止退出1，确认锁释放后启动下载12（session24054，
PID767028，4 workers）。元数据盘点剩2251文件3,169,801,502字节；清单
robodojo-assets-after-download-11.json不是完整字节验收。下载12已记录13000文件、
38,393,081,828字节。seed1/2下载3也已退出（143/1，均保留TLS错误日志）；确认
锁释放后启动download-4，各2 workers，session52230/84381，所有断点与缓存保留。
这些连接错误不归因于驱动或模型，不放松TLS验证。G1仍进行，G2尚未开始。

### 当前接续点（2026-11-09，1a38a60 后）

前端新冻结RoboCasa执行rcs-fe6ba3d194b34167bf1f7f438f822bdd已提交入队，
run 9f0fac45cd064138，整段两案例预算1800秒；最终观察为queued，尚无案例结果。
读回robocasa-current-initial-assets-execution.json，截图
robocasa-current-initial-assets-queued.png。下一步等待该次执行，检查当前初态/资产
证据、模型调用、录像与进程清理；不要把排队或前向通过当成闭环完成。

server29/PID755035/session15204继续使用既有隔离数据根。资产download12/PID767028/
session24054最近13500文件39,166,088,536字节；seed1 download4/PID769054/
session52230、seed2 download4/PID769079/session84381仍在续传。浏览器2/tab4已保留，
恢复默认窗口尺寸，当前在新RoboCasa执行详情。三个LIBERO模型输出诊断进程均退出0，
无GPU诊断进程需要继续等待。未删除历史数据、下载片段或可复用安装材料。
G1继续；统一全量回归、主线合入和G2仍未完成，下一轮直接接续，不等待用户指示。

### RoboCasa 当前两案例执行收尾（2026-11-09）

前述 run 9f0fac45cd064138 已完成：CloseBlenderLid / CloseToasterOvenDoor各1例，
原生900/450步，270次真实模型前向；完整回合2、任务成功0、执行异常0，进程清理
完成。未将执行成功标成任务成功；该2例自定义预算不代表2500例官方范围验收。
两例实际初态JSON、原生stats及录像均已重新核对摘要，读回清单
robocasa-current-initial-assets-readback.json。两段录像分别451/226帧，独立ffmpeg
全段解码退出0；原封存结果中的video_decode_verified=False未被改写。
真实浏览器第一段播放至8.0474秒，256×256、总长22.55秒、readyState=4、无媒体
错误，截图robocasa-current-case-video-played.png。页面明确显示两例任务失败与零
执行异常；该窗口约600像素宽，播放器和说明可正常阅读，不将此观察当成缩放验收。
新资格和实际执行依赖的初态、录像继续保留。启动下一项诊断前无模拟器或策略GPU负载；资产
download12最新14000文件39,528,863,760字节，seed1/2 download4继续续传。

### RoboCasa 原始策略构造与输出对照（2026-11-09）

新增 scripts/validation/validate_robocasa_policy_parity.py，并在独立policy环境/GPU0
实际运行退出0。工具先核对资格证据与全部模型/源码字节；从固定上游training/config.py
提取原始Pi0Config表达式、原始数据变换类，从policy_config.py提取未改写的最终策略
构造表达式，复用一次真实权重加载。预先提供检查点norm_stats，跳过无关训练数据
元数据加载；没有安装训练/仿真依赖、修改上游文件或重写原始函数体。

两个策略各执行3次真实前向（共6次），连续两次后平台episode reset再推理；原始
路径按官方evaluator不回退RNG。3×50×12输出在声明的float32接口逐值相同，9个
输入叶子、相机/状态无损传输及逐次RNG key相同。原始mean/std反归一化输出为
float64，平台float32，因此原始逐值不完全相同，最大舍入差5.93634e-8，无裁剪。
证据robocasa-policy-parity-1/{summary.json,actions.npz}、同名.log，脚本SHA在报告内。
py_compile和git diff --check通过。此检查只证明共用权重下的推理图/接口一致性，
不是独立原生权重加载、跨进程确定性、真实完整回合轨迹等价或官方完整评测；这些
标记均保持False。小型动作数组保留用于复核，未产生新的仿真或pytest大数据。

### 协议说明同步（2026-11-09）

修正evaluation-protocol-catalog.md的过时入口：当前8个可新建/6个退役档案，
LIBERO benchmark v2、RoboTwin serial v3、RoboCasa两个split v3；不再将退役的
6500例参考档案或旧平台适配入口描述为有效。说明OFT/GR00T当前检查点仅适配
LIBERO-10，以及原始metric的20并行/尾批计分。14份JSON逐字节核验索引摘要、
8/6计数、更新后的RoboTwin easy示例展开5000例并verify_plan通过，git diff
--check通过；仅文档变化，不重复运行GPU或全量测试。

当前仅有IAB和MCP Apps浏览器可用，没有可操作的Chrome；既有IAB缩放快捷键
未产生可确认的缩放变化，故实际浏览器缩放覆盖仍未完成，不以viewport冒充。
资产download12的工具session24054返回143，但宿主timeout/Python PID767027/767028
均仍存活且继续持锁；以实际进程为准，未重复启动或中断。seed1/2 PID769054/769079
也仍在续传，已发布文件元数据约4.40/1.79GB，另有在写的连续片段；这些数字不是
完整checkpoint校验结果。G1全量回归尚未启动，G2尚未开始。

### G1 统一验收候选与全量方案准备（2026-11-09）

在43ef563代码树、无其他pytest/GPU任务、53GiB可用内存和2.9TiB可用磁盘下启动
平台完整回归。首次8121通过、6失败、3跳过（447.50秒），日志
g1-candidate-platform-tests-1.log。4项由本次basetemp选在工程内且路径过长导致：
非Git目录fixture实际能向上发现工程.git；3项Unix socket路径超过系统限制，
未到ready回调。改到/tmp短路径后这4项通过，未修改生产Git或RPC逻辑。
另外2项为test_robotwin_api_integration仍断言退役v2的_probe/写接口。测试改为
当前serial v3元数据及非法输入检查，另明确旧preview/execute返回405；第一次
定向42通过/1失败（旧can_validate字段断言），按当前catalog的id/model_ready/status
修正后该文件7项全部通过。完整第二轮使用/tmp/sp-g1-full-2，session55629，
日志g1-candidate-platform-tests-2.log；最终8127通过、3跳过、3警告，427.48秒，退出0。
三项警告为TestClient httpx迁移、既有parametrize迭代器和上游源码转义提示；未改依赖。

前端完整测试首次290通过/2失败，是model-version-scope旧断言仍要求跨基准实验
适配及benchmark深链。改为LIBERO专属范围、固定版本、page=new及拒绝五个不兼容
benchmark，重跑292/292通过。g1-candidate-web-tests-{1,2}.log保留两次结果；
g1-candidate-web-build-1.log构建通过，仍有已有chunk体积提示。两处只更新测试，
未恢复旧生产入口或改模型/协议身份。

以下完整方案均由真实浏览器新建、预检、冻结；没有经API绕过前端创建，也没有
使用旧结果作为验收。当前均尚未提交执行，等待平台回归通过后继续：

| 基准 | 新方案 | 新执行 | 范围 |
| --- | --- | --- | --- |
| ManiSkill | pp-1a10e174f2574bcb841227b25d8840bc | msk-2769319175304e0ca0831a5bc22ae6e2 | 26组合×20回合=520；明确自定义预算 |
| Simpler | pp-c49760cb181748a7857fb3404a26d959 | spl-88ed5cc352fe4f87a4c7b319f598300e | 4任务×2权重×3策略RNG×24episode=576；沿用官方脚本 |

截图g1-{maniskill,simpler}-full-frozen.png；当前浏览器2/tab4停在Simpler新执行。
前端只读展示官方参考性质与执行资格的区别，未声称这些全量方案已运行或通过。
RoboDojo资产download12最新15000文件40,495,910,992字节，仍非完整安装；seed1/2
继续续传。server29无需为测试/文档修改重启。G1仍进行，未合入main或推送，G2未开始。

### 完整原生评测入队、资产就绪与测试清理（2026-11-09，33ebc10 后）

平台完整回归通过后，真实前端分别点击“执行全部未开始配置”：Simpler的24次原生
调用、ManiSkill的26次调用均已入队，每次墙钟预算3600秒。当前仍由平台统一队列
调度，未手工绕过计算资源锁。截图g1-simpler-full-running.png及
g1-maniskill-full-queued.png；g1-{simpler,maniskill}-full-start.json保存首次读回。
Simpler首个stack cube / Octo-small / RNG0调用15326af35ca4405f完成24例，成功1，
执行异常0、cleanup_complete=True；此时另一项运行、22项排队，ManiSkill26项排队。
不能将首项结果当成576例通过。浏览器2/tab4保留在ManiSkill完整执行详情。

RoboDojo资产download12最终输出15365文件41,269,513,111字节，以及
installation_verified摘要388bf098cb52e68989a6d285948562685f20b8c77d0bd5abcfb5abdf1eee5597；
同时完成官方Franka/X5 curobo配置核验。宿主PID767027/767028已退出，后续可对完整
assets组件做新预检与原生闭环，不再使用下载中目录。seed1/2 PID769054/769079仍在
续传，勿重启或清理片段。旧工具session24054的143不作为下载器最后结果。

四组已退出pytest夹具经lsof无引用检查后清理：共123154个普通文件，逻辑字节
1,696,808,950，另4844个测试符号链接/FIFO等节点，仅删除节点本身。四个根目录均
移除；g1-fixture-cleanup-{1,2,3,4}-result.json及逐文件计划/journal保留。首次清理
因硬链接兄弟ctime变化在2719文件后安全停止；保存原日志，将剩余同inode条目分到
不同批次，每批重新指纹核验后完成。没有放宽stale检查，也没有删除真实运行、资格、
模型、资产、安装包、历史数据或缓存。清理4的session3141最终退出0，无待清理的
本轮pytest目录。前端测试及GPU策略诊断的小型必要证据保留。

下一步：当前完整资产下的RoboDojo新原生验证；逐项跟踪Simpler/ManiSkill完整结果；
继续从前端准备其余完整方案。RoboCasa单split原生步数上界4,522,500，整段重跑
语义下应依据实测耗时选足够墙钟预算；现有接口已允许30天，不需放松终止/成功规则。
G1仍未完成，G2尚未开始，当前分支不合入main、不推送，保留所有依赖与恢复材料。

### RoboDojo 三检查点就绪与完整资产重验入队（2026-11-09）

seed1/2 download4均完成installation_verified并退出，宿主PID769054/769079已不存在。
seed1为18文件12,440,763,985字节，安装摘要
a290156f54883b3f5c5e2cd63cbe784062e75a1c1c173c5e9498c9a2099fa984；
seed2为25文件12,441,351,621字节，安装摘要
a7bb491312790d0cf68a7463a41b184b1df5e691b7cd90284be66e8af9b2d035。
复用既有断点，没有重装环境、降级驱动或删除下载材料。

复用validate_robodojo_policy_transport.py --paired --seed 1/2，在物理GPU1分别
执行独立诊断（通过CUDA_VISIBLE_DEVICES映射，报告逻辑设备cuda:0）。启动前检查
显存与进程；GPU0继续平台队列，GPU1保留桌面/原生框架的小型上下文占用。两个
诊断各6次真实前向，均退出0；各自3×50×14动作直接调用/WS调用逐值相同，末态
RNG一致，episode reset不回退RNG。证据robodojo-seed{1,2}-policy-transport-1及
robodojo-seed12-policy-transport-summary.json。三相机输入仍为合成fixture，不是
真实RoboDojo观测；独立进程逐位可复现、原生闭环、官方成绩标记均未授予。seed0
既有跨进程差异结论保留，不能用本次同实例比较掩盖。

前端新方案pp-e4e1e6bd59f94dc3bce474c61fdf5fa8，stack_bowls与stack_bowls_random
各1例、seed0、原生800步，完整官方资产组件；仅次数/seed子集为custom。当前输入
预检、冻结与入队均通过，执行rdj-3a6c4fd3f2984f3cb35bfd8978b3072c，两项各3600秒；
首项run b83dc02484414410，当前两项排队，不称原生执行已通过。截图
robodojo-full-assets-two-variants-queued.png。沿用当前580.178.04驱动及Isaac Sim5.1，
等待已有Simpler/ManiSkill完整评测队列，不绕过平台执行容量。

真实页面发现方案目录仍写“仅支持seed0”，已改为三seed按同seed检查点/布局绑定，
同时明确登记不代表安装或原生验收通过。protocol-plan-status既有7项通过、前端
构建通过，日志robodojo-three-seed-copy-{tests,build}.log；真实浏览器重新加载后
详情显示新文案，约600像素宽下换行正常，截图robodojo-three-seed-scope-browser.png。
仅文案修改，后端完整回归证据不受影响；未为纯文案重复全套GPU/平台测试。
本轮无pytest大夹具；诊断小型动作/报告保留用于复核。G1进行中，G2尚未开始。

### RoboTwin 与 LIBERO 完整范围入队（2026-11-09）

RoboTwin旧模型资格60f10a76因renderer环境身份不同被拒绝；差异仅
LD_LIBRARY_PATH从/usr/local/cuda-13.0/targets/x86_64-linux/lib变为
/usr/local/cuda-13.0/lib64:。保持运行服务及驱动不变，真实前端重新验证生成
7cec0cb4e0224db7；真实前向通过后重新预检、冻结、执行。没有修改旧资格记录。
方案pp-588847ba866949d1a3cf15ec7ffc11bd、执行rws-4d55b3d836974ab5a0a7cd88e4d41666，
50任务×100次×2条件=10000例，100次原生调用已入队，每配置14400秒。
证据robotwin-current-renderer-diff.json、g1-robotwin-full-start.json、
g1-robotwin-full-queued.png；首run a08c51a3a568426f。前向通过不替代完整原生验收。

LIBERO使用当前三个已验证模型，前端新建两份原生v2方案：

| 范围 | 方案 | 执行 | 原生run / 墙钟预算 |
| --- | --- | --- | --- |
| π0.5 五套件130任务×20=2600例 | pp-a7e51a2a112c48e0b65550d01b154797 | lbr-63d2b67549b64f5fb5a264486f162630 | 616f75beec3a4c24 / 604800秒 |
| OFT LIBERO-10 10任务×20=200例 | pp-53c2b513d0e541e485b5d3407c740940 | lbr-28105c2464464e4a897573570327d1f0 | 3664c07e3f854cc5 / 86400秒 |
| GR00T LIBERO-10 同方案200例 | 同上 | lbr-1d2a332b749645c0a9ac4b1ee07911c2 | d1827bbce83f4888 / 86400秒 |

均沿用初态0–19、seed10000、最多20并行、600评分步和原生5步零动作等待；
π0.5按套件分别统计，专用checkpoint不扩展到其他套件。不以此冒充OpenVLA模型
40×50配方或不同相机分辨率下的官方成绩。三次均实际点击前端执行并确认queued，
截图/读回摘要g1-libero-{pi05,oft,groot}-full-{queued.png,start.json}。
资源预检可用内存约48GiB、磁盘2.9TiB；遵守统一执行队列，未新增GPU并行调度。
当前均尚未完成，不发布成绩。Simpler推进到10次完成、1次运行、13次排队；
ManiSkill和RoboDojo仍等待前序任务。G1进行中，G2未开始，历史数据仍保留。

### 完整资产下的剩余全量方案冻结与媒体读回（2026-11-09）

以下方案均通过真实前端创建、当前输入预检及冻结，但尚未点击执行。等待前序
RoboDojo完整资产两变体小验证结束，先核对其真实闭环，再入队RoboDojo完整范围和
RoboCasa整段长序列，避免后者先占用原生调度器。不是等待用户授权或新增指示。

| 范围 | 方案 | 已冻结执行 | 原生调用/案例 |
| --- | --- | --- | --- |
| RoboCasa pretrain | pp-ac0a1490df614443b311286aaf0dfcd5 | rcs-525f425cbcb04e6d90e279410be1c259 | 1整段序列 / 2500 |
| RoboCasa target迁移 | pp-eccf9c9566c448919518a7cbd727a648 | rcs-fc11dcca2b284fc9ae3c946f93c75232 | 1整段序列 / 2500 |
| RoboDojo三seed完整范围 | pp-56031b06cc434d8886166043c3c20273 | rdj-f4aff6dd96994212aa33a4596a89529a | 162调用 / 6300 |

RoboCasa均绑定107d672678384617，seed7、50任务×50次、原生逐任务步数，target仍为
pretrain检查点迁移测试，不能冒充target微调成绩。正式入队时选604800秒整段预算。
共享资产在单次预检内只计算一次摘要，不随50任务重复；create与launch仍独立核验。
RoboDojo完整输入预检已覆盖54配置及seed0/1/2对应权重、布局和机器人配置，冻结后
162项均ready；输入完整性通过不等于原生评测通过。截图及读回摘要分别为
`g1-robocasa-{pretrain,target}-full-frozen.{png,json}`、
`g1-robodojo-full-frozen.{png,json}`；另有`g1-robodojo-full-plan.png`。

Simpler中期读回12个已完成调用，288案例、执行异常0、全部cleanup_complete=True，
288个案例均有录像；随后以已安装ffmpeg7.0.2、低优先级单线程完整解码这些录像。
288文件摘要/大小与封存结果一致，全部640×480，共17568帧，解码退出0；报告
`g1-simpler-partial-video-readback-1.json`及同名log、复现脚本
`g1-simpler-media-readback.py`保留。不更改平台原始video_decode_verified标记。
首次诊断因工程没有ffprobe返回127，尚未解码任何录像；保留
`g1-simpler-media-initial-tool-error.json`，改用已有ffmpeg，没有下载或安装工具。
这是已完成子集的媒体验证，仍不是576例全量验收；后续只需读回新增已完成调用，
不重复解码这些288段。诊断退出0，无生成媒体副本或需删除的测试大数组。

平台health=ok，调度器ready/accepting，当前owner PID755035及单一exclusive lease
正常；没有重启服务、改驱动或改执行环境。RoboDojo跨进程数值差异记录继续保留，
同实例三seed通信精确对照不被提升为跨进程逐位确定性结论。G1未完成，G2未开始。

### LIBERO 原始metric与证据采集的真实流程对照（2026-11-09）

新增独立诊断validate_libero_metric_parity.py，复用前端4例开发执行
436dfedb2d6743cf的native-config（2任务×2环境、seed10000、每任务3评分步）。
两分支均调用完整锁定metric模块：原始路径与生产VectorEvidence包装路径，
都用相同零动作诊断策略，不加载真实checkpoint。跟踪reset、set_init_state、
step、get_sim_state和close，比较策略接收的真实图像/状态、原生统计及向量调用。
只丢弃原生本就不使用的reset返回观测；无新增物理步或渲染查询。

启动前检查GPU0在运行Octo，GPU1约2349MiB占用、15%利用率、内存48GiB可用。
诊断明确使用GPU1 EGL、两个并行环境，单线程低优先级及600秒上限；没有加载模型、
抢占平台运行或更改GPU调度配置。并非声称GPU1完全空闲。生产实现未变化，当前
冻结执行身份不变，也没有为诊断工具重复运行平台8127项回归。

首次parity-1退出1：object数组直接tobytes错误地比较了Python对象指针；原始状态
float64亦有差异。保留失败脚本快照、摘要和日志，修正为递归比较object内容，新增
小型浮点数值便于诊断。parity-2仍按严格原始字节比较退出1，454项差异均为float64，
最大绝对差5.5995468735690516e-14。调用顺序、参数（含初态和动作）、策略全部输入
以及原生成功率逐值相同；没有放宽阈值或将raw_trace_exact改为true。

追加--native-only原始metric独立控制（control-1，退出0，仅表示采集结束）：
与parity-2原始分支相比也有452项float64差异，最大5.602637320922712e-14，其他
上述边界仍逐值一致。因此已证实该配置的原生重复运行也不满足状态逐位确定性，
但不将此推断为已证明所有任务/真实模型完整轨迹等价。保留
libero-native-metric-parity-control-summary.json中的full_protocol_equivalence_established=False，
所有官方成绩/模型前向资格标记仍为false。该结果只补充真实物理流程证据，不替代
已排队的三模型3000例完整评测，也不代表零动作策略完成了任务。

诊断专项pytest2项通过，覆盖object数组按内容比较以及TraceVector不增加调用或
替换原生参数/返回值，日志libero-metric-parity-diagnostic-tests.log。三个诊断进程及
所有LIBERO子进程已退出；保留必要报告、状态数值、脚本快照和4帧小录像用于差异
复核。33个临时Numba缓存、2,281,114字节经lsof确认无引用及逐文件摘要记录后清理，
清单libero-native-metric-cache-cleanup{,-result}.json；原始模型/安装缓存未触及。
末次状态Simpler19成功/1运行/4排队，ManiSkill26排队、RoboDojo两案例排队。
G1仍进行，G2未开始，主线合入条件仍未满足。

### 默认工作区历史数据只读清单（2026-11-09）

为后续具体范围确认准备historical-evaluation-review-1.json；只读查询默认
.local-data/platform.sqlite3及protocol-plans/plans.sqlite3，不打开写事务或删除文件。
发现39个带model_id的旧评测计划、37批次、10个固定方案记录、2个protocol execution；
当前runs表9条中6条有模型绑定、3条为random策略资源运行，后者暂保留为共享用途，
不能因为都在runs目录就一并删除。旧RoboTwin/RoboCasa流及执行目录标识也列入清单。
该清单不是可执行删除计划：引用关系和运行引用仍待最终核验，永久删除未获范围确认；
不包含模型资格、官方资产、安装缓存、数据集、资源定义和当前G1工作区。

当前验收服务的数据根是maintenance/native-modules-20261108/robodojo-live，默认
.local-data的历史数据库没有被清理或替换。最终工作区入口/数据根及历史生命周期
收尾仍需核对，不能把专用验收根的干净页面当成默认数据库已经完成清理。用户休息
期间不发起问题或新增授权请求，先保留历史数据，继续既有原生全量队列。

### Simpler 576例完整运行及证据读回（2026-11-09）

前端创建的spl-88ed5cc352fe4f87a4c7b319f598300e已完成24次原生调用，覆盖4任务、
small/base两检查点、策略RNG 0/2/4及每调用episode 0–23，共576例。原生返回126次成功，
执行异常0；24次策略/模拟器退出码均0、cleanup_complete均true。逐调用核对原生返回
布尔列表、均值、案例ID和episode ID与平台一致，576个案例均关联唯一录像及动作图，
结果与动作图摘要/大小一致。汇总g1-simpler-full-readback.json，复现脚本
 g1-simpler-final-readback.py（仅只读API和证据）。

| 任务 | Octo-small（成功/72） | Octo-base（成功/72） |
| --- | --- | --- |
| StackGreenCubeOnYellowCube | 2 | 0 |
| PutCarrotOnPlate | 7 | 7 |
| PutSpoonOnTableCloth | 33 | 6 |
| PutEggplantInBasket | 39 | 32 |

三个分批媒体报告合并覆盖恰好576个案例，无重复或缺失；最后192和96段也均完整解码退出0。
总计43776帧，全部640×480，录像摘要匹配封存结果。未重复解码已完成子集、未生成媒体副本，
原始video_decode_verified=False未改写。三份报告各自full_execution_validated=False只说明
其自身为子集；最终完整覆盖结论来自g1-simpler-full-readback.json的交叉核对。

真实浏览器完成页显示24个完成配置、对应成功率及案例证据，截图g1-simpler-full-completed.png。
页面仍保留“完整验收待完成”和录像解码未登记提示，与只读外部证据汇总尚未联动；最终资格
展示需要继续收尾，不能据此声称前端验收全通过。reference_pipeline_conformance仍NOT_VERIFIED，
official_score_available仍false；原生全部运行完成不自动授予官方成绩或完整流程等价资格。
Simpler真实模型direct/worker逐值对照已有seed0两检查点四任务证据，其他RNG及协议资格
汇总仍待完成。ManiSkill当前12成功/1运行/13排队，RoboDojo两变体仍排队；G1继续，G2未开始。

### ManiSkill 520回合完整运行及轨迹读回（2026-11-09）

前端自定义执行msk-2769319175304e0ca0831a5bc22ae6e2的26个checkpoint/机器人/控制模式
组合均完成20回合，共11个任务、520回合。不是26个不同任务，也不是官方520回合默认协议。
26次原生退出码0、cleanup_complete=true、执行异常0；success_once计404回合，
success_at_end计189回合，二者不得混用或作为跨任务官方汇总成绩。

低优先级CPU独立读回已完成：26份原生日志的统计逐值匹配平台，全部metadata/HDF5/日志
摘要及大小匹配封存结果；520组轨迹核对动作/奖励/成功T、观测T+1、有限值、原生episode seed、
终态成功、累计奖励及案例关联。520段唯一录像完整解码退出0，均512×512，总36320帧，
每段恰为对应步数+1。结果g1-maniskill-full-readback.json，脚本同名.py，日志同名.log，
诊断进程退出0。未生成媒体副本或改变封存video_decode_verified标记，正式证据保留。

真实前端截图g1-maniskill-full-completed.png显示自定义520例、26个完成配置，并分别呈现
曾成功/结束成功和案例证据。与Simpler相同，页面的旧验收待完成及未登记解码文案尚待最终
资格/证据展示收尾，不将只读诊断自动冒充平台正式资格通过。生产代码/执行身份未改动。

RoboDojo首个完整资产案例b83dc02484414410在08:37 UTC取得exclusive lease，随后核验输入，
08:40进入evaluating；期间状态短暂仍为queued，不能只凭列表状态认定调度器空转。已看到当前
580驱动/Isaac5.1真实循环推进，尚未完成该800步案例，继续等待两变体结果，不沿用595旧崩溃。

### RoboDojo当前环境闭环完成，剩余全量方案均已提交（2026-11-09）

完整资产两变体执行rdj-3a6c4fd3f2984f3cb35bfd8978b3072c已正常结束：
stack_bowls/b83dc02484414410原生成功、score1.0；
stack_bowls_random/4c01994efd0f449a原生任务失败、score0.15。两次执行异常0、
模拟器退出0、cleanup_complete=true；常驻策略服务在模拟器结束后由OwnedProcesses.close
发送TERM回收，记录policy_returncode=-15，不误写为策略正常自退0，也不是评测中策略崩溃。
两案例布局ID均0，各自布局摘要和结果关联保留。头部/左右腕三相机均齐全，六文件摘要匹配、
完整解码通过，均640×480；固定布局每相机276帧，随机布局每相机801帧。
当前580.178.04/Isaac5.1已实际执行；未更换驱动，未使用旧595崩溃记录判断当前结果。
证据robodojo-full-assets-two-variants-{completed,readback}.json及readback.py；不代表6300例验收。

确认两案例结果后，从真实前端实际点击执行已冻结的三个方案：

| 执行 | 范围 | 首个run | 墙钟预算 |
| --- | --- | --- | --- |
| rdj-f4aff6dd96994212aa33a4596a89529a | 54配置×3seed，162调用/6300例 | 782ed62495f049ba | 每调用86400秒 |
| rcs-525f425cbcb04e6d90e279410be1c259 | pretrain完整50任务/2500例 | 0d820417361f4960 | 整段604800秒 |
| rcs-fc11dcca2b284fc9ae3c946f93c75232 | target迁移完整50任务/2500例 | ffd0552e5e8f4590 | 整段604800秒 |

RoboDojo使用更充足的24小时/调用上限以容纳长horizon的25/50回合；不是改变原生步数或
预计每次耗时。RoboCasa保留整段任务顺序与连续RNG，不拆成独立重新播种的任务。只读DB
复核墙钟预算确实入库：RoboDojo日志上限128MiB，RoboCasa各8MiB。RoboCasa此前两案例
native.log仅2.9KiB、结果167KiB主要为固定runtime identities，不能简单按结果总大小乘1250
推断日志/结果必然溢出；原有运行预算监控保留。

前端均确认排队，截图g1-robodojo-full-queued.png及g1-robocasa-{pretrain,target}-full-queued.png，
对应g1-*-full-start.json保留实际执行读回。提交前磁盘2.9TiB、可用内存44GiB，平台单一独占
队列继续运行；当前RoboTwin首项a08c51a3a568426f占用，余99项排队，LIBERO三段仍排队，
新提交RoboDojo162项与RoboCasa两段等待前序。未重启服务或修改生产执行身份。

本轮只读验证脚本均已退出，ManiSkill/RoboDojo监控21329已终态退出；没有新增媒体副本需要
清理，正式案例轨迹/录像和必要对照证据仍被后续验收依赖，保留。G1尚缺其他完整运行、
原生协议资格汇总、前端外部读回证据登记与旧待验收文案收尾、真实缩放覆盖以及历史清理
边界。G2尚未开始；不以全量入队等同于阶段完成，不合入main。用户休息期间不发起询问。

### 前端协议说明与执行状态分离（2026-11-09）

Simpler/ManiSkill完整运行后，页面仍静态声称“闭环待完成”“仅单回合冒烟”，即使本次
执行已经结束也不会变化。移除这些历史开发进度，协议卡片仅说明官方参考/自定义范围，
实际执行与证据继续由当前任务返回值呈现；不改写官方可比性和流程资格标记。
统一把video_decode_verified=false的说明改为“此结果未登记完整解码验证”，避免把
缺少平台登记误称为实际解码失败；外部只读验证报告仍独立保存，没有伪造封存验收状态。

仅前端TSX、协议说明及对应原有标签断言变化；30项相关测试通过，生产构建通过，原有
大chunk提示保留。日志g1-status-copy-{tests,build}.log。真实浏览器重新加载生产构建后，
Simpler完成页已显示稳定的范围说明、完成结果及未登记解码状态，截图g1-status-copy-browser.png；
当前约600px视口说明换行无重叠，不将其说成浏览器缩放验收。未改后端或原生执行实现、
未重启服务，当前RoboTwin原生进程1044729及排队的其他完整方案继续运行。

### RoboTwin首个完整100回合配置（2026-11-09）

全量执行rws-4d55b3d836974ab5a0a7cd88e4d41666首项adjust_bottle:easy，
run a08c51a3a568426f正常完成100回合、原生成功99、执行异常0、excluded_rollouts=0。
原生退出0、回收完成，下一项adjust_bottle:hard/f5bcbc09f6f349e6已自动开始；
仍有98项排队，不能将首个配置称为50任务两条件完整验收。

独立读回g1-robotwin-readback-a08c51a3a568426f.json/.log：原生结果摘要/大小及
100个逐episode返回值与平台一致，含实际筛选后的seed、指令、动作计数和步数上限。
100段录像摘要匹配、ffmpeg完整解码退出0，总12428帧。复现脚本
 g1-robotwin-run-readback.py接受run_id，后续仅对新增完成调用执行；没有产生媒体副本。
仍保留官方可比性false，不拿单任务99%替代官方10000例成绩。

只读监控g1-robotwin-full-monitor-1.jsonl记录09:08–09:16 UTC实际子进程和状态。
监控脚本随后恰逢调用间隙，ps --ppid无子进程返回1，check_output导致脚本退出1；
这不是评测失败。重新查询API确认前项succeeded、后项running，没有重启任何评测。
该监控和本批解码均已退出；下次监控应将ps返回1与真实查询错误区分，并先记录API结果。

协议说明影响面补查发现方案编辑器测试仍期待旧静态“待原生验收”标签，已改为官方脚本
范围断言，仍保留固定机器人/控制/步数不可编辑的交互覆盖。前端完整292项通过，日志
 g1-status-copy-all-web-tests.log；没有因此重复GPU或后端完整回归。第二轮只读监控
 g1-robotwin-full-monitor-2.py已区分ps返回1的正常空子进程窗口，继续等待hard配置实际终态。

### RoboTwin随机化条件与增量证据核对（2026-11-09）

adjust_bottle:hard/f5bcbc09f6f349e6完整100回合正常结束，成功80、执行异常0、
原生排除0、回收完成。新增100段录像完整解码通过，共17707帧；原生逐episode返回及
封存摘要逐项一致，报告g1-robotwin-readback-f5bcbc09f6f349e6.json/.log。此前clean的
99/100与此randomized的80/100分别保留，不外推其他任务，也不发布官方全量成绩。
第二轮监控正常退出0，当前beat_block_hammer:easy/e2b2afb9e8a34c37运行，97项排队。

为减少长测期间重复查询/解码，启动只读g1-robotwin-watch-readback.py，exec session78327，
每60秒检查同一全量执行，仅对尚无已通过报告的完成run调用现有读回脚本；API与报告
native_result摘要交叉核对。已验证前两项直接复用，后续发生评测失败/取消或读回错误时停止，
保存错误，不修改任务或自动重跑。日志g1-robotwin-watch-readback.jsonl逐分钟记录实际
子进程；监控启动时succeeded2/running1/queued97。不要在该会话仍存活时重复启动监控。
本脚本不生成媒体副本，不删除历史数据，不占用新的GPU执行租约。

### Octo RNG 2跨进程差异与原生重复控制（2026-11-09）

长测期间核对RoboTwin blocks_ranking_rgb:easy仍有实际进展：约58分钟时已计67回合，
当前步773/1200，日志1,265,373字节，未达到4小时/8MiB预算。GPU0计算约73%，GPU1仅
约1.5GiB渲染占用/0%计算，系统可用内存约44GiB。在GPU1按既有工具启动独立Octo策略
对照，复用四个真实首帧、单线程/低优先级、无新增仿真，TF仍按生产入口限制3GiB，
没有修改原生代码、驱动、权重或平台队列。

原拟顺序补small/base各RNG2/4，首项octo-small-rng2-transport-1严格对照退出1后立即停止。
12次/路径中仅每任务第二次（索引1/4/7/10，双帧历史）不同，20项字段差异最大
0.0003153681755065918。差异包括原始位置/旋转/夹爪及处理后位置/轴角；处理后夹爪、
terminate_episode、reset后单帧输出一致。此失败保留summary.json/direct.json/worker.json
和日志，不能沿用seed0通过结论覆盖RNG2/4；base RNG2/4及small RNG4未执行。

随后同输入、同RNG、同GPU、同线程设置运行独立原生直接路径控制，
 octo-small-rng2-direct-control-1采集退出0。与首次direct相比也有同样4次调用/20字段差异，
最大0.00042259693145751953；与worker差异最大0.00010790862143039703。控制采集退出0
仅表示运行结束，并非原始逐位等价通过。已证实当前原生重复运行自身也存在该数值变化，
未断言具体CUDA/JAX算子原因，不擅加容差或改变生产确定性设置。所有官方/原生流程资格
仍保持未验证，576例完整运行与这项严格跨进程比较分别记录。

三个诊断进程组均已退出，octo-small-rng2-cleanup-check.json记录PID/start/boot身份和
空live_group；GPU1回落至1528MiB/0%。必要小型差异输出、首帧及日志保留用于后续定位，
没有产生媒体副本或清理原始缓存。诊断协调器session72740退出1、原生控制27053退出0；
RoboTwin增量监控78327仍在运行。下一步可隔离同实例通信语义与独立进程数值重复性，
但不得将其中一项通过替代另一项。G1继续，不因新差异回滚已封存运行或声称全量通过。

### Octo同实例RPC隔离对照（2026-11-09）

新增scripts/validation/validate_octo_paired_transport.py，只用于区分通信语义与原生
跨进程数值重复性：同一原始OctoInference先执行直接路径，再仅在诊断分支之间恢复初始RNG，
通过真实Unix socket的生产Client/NativePolicy/serve执行同一序列。记录每次reset/step参数
的原始数组摘要、顺序、原始及处理动作和最终RNG；不加warmup、重试、容差或生产状态恢复。
复用原有四任务真实480×640首帧，每任务两次连续推理及reset后一次，每路径12次前向/8次reset。

small/base × RNG2/4四项均退出0，四组参数/调用顺序、所有动作字段和最终RNG逐值一致，
总结simpler-native/octo-paired-rng-validation.json，各项输出与脚本/依赖身份分别保存。
每个模型仍独立进程加载，两个诊断分支共享该实例，RPC服务器使用线程以隔离序列化通道；
这不是生产worker独立进程重复性验证，更不是重新运行576例。cross_process_repeatability_validated、
native_execution_validated及official_score_comparable均false，前次跨进程失败记录保留。

真实socket小型策略单元测试1项通过，覆盖两分支输入/顺序、RNG恰好消费两次及无额外reset，
日志octo-paired-diagnostic-tests.log。运行前及每项之间核对GPU1约1528MiB占用、22520MiB
空闲；只在GPU1顺序运行策略诊断，没有额外仿真或改变GPU0在途任务。四个已登记进程组均
确认退出，octo-paired-rng-cleanup.json保留身份；临时socket自动清理，必要小输出保留。
后端生产实现/执行身份未变化，不重复平台全量回归或使排队计划失效。RoboTwin监控78327继续。

### RoboTwin前五配置增量验收（2026-11-09）

监控78327持续运行并逐项解码，累计5配置/500回合完成，执行异常及原生排除均0：

| 配置 | run | 原生成功/100 | 录像读回帧数 |
| --- | --- | --- | --- |
| adjust_bottle:easy | a08c51a3a568426f | 99 | 12428 |
| adjust_bottle:hard | f5bcbc09f6f349e6 | 80 | 17707 |
| beat_block_hammer:easy | e2b2afb9e8a34c37 | 86 | 16176 |
| beat_block_hammer:hard | e761324442474d21 | 33 | 31480 |
| blocks_ranking_rgb:easy | 9dbc9c77cdb64965 | 70 | 72849 |

每配置100段录像均完整读回、摘要和逐episode原生返回匹配，回收完成；对应
 g1-robotwin-readback-<run>.json/.log为增量证据，没有重复解码前项。原生失败继续按任务
失败记录，不因成功率低而调整条件、seed或步数。当前1运行/94排队，剩余95配置尚未完成，
不能将500例作为官方10000例成绩。其他基准长序列仍按既有队列等待，服务未重启。

### Simpler发布参考核对（2026-11-09）

固定原生源码eddb569的metrics.py确有SIMPLER_PERF仿真参考，区别于REAL_PERF真实机器人成绩。
原脚本仍明确四任务×small/base×策略RNG0/2/4×24例，本次576例覆盖其范围。
已通过AST静态提取八组发布值，与既有完整读回结果并列，未再次启动模型或解码录像。
详见simpler-native-evaluation.md；g1-simpler-published-reference-review.json保留四份输入
摘要、任务映射和比较缺口。原始策略加载器使用无revision的HF模型名，发布表未固定
checkpoint、资产及环境摘要，因此“存在发布参考”不等于“可比官方成绩已验证”。
保持official_score_comparable=false，跨进程差异未通过也继续如实保留；不改封存运行。
本项仅文档和小型审计记录，核对差异、链接及八组原始数据，无需重跑平台或GPU测试。

### RoboTwin第六配置完成（2026-11-09）

14:33 UTC增量监控确认blocks_ranking_rgb:hard（7251c3b0cb1a4471）完成100例，
46次原生成功、零执行异常/排除、回收完成；100段录像逐一摘要匹配并完整解码。
证据g1-robotwin-readback-7251c3b0cb1a4471.json。运行中曾核对68分钟时已有约55个
回合录像、日志1.34MB且动作步推进，未改变4小时/8MiB预算。当前累计600例读回通过，
不授予全10000例成绩；下一配置blocks_ranking_size:easy（951a6ee27dc24acc）已自动开始，
余93配置排队。监控session78327继续，服务755035未重启，其他基准保持既有排队顺序。

### RoboDojo逐调用读回工具与第七配置证据（2026-11-10）

新增scripts/validation/readback_robodojo_invocation.py，将此前固定两例的人工脚本整理成
接受预期执行ID/案例预算的离线审计工具，供排队的162次调用逐项使用。核对封存摘要、
原始_result.json、案例计数/身份/结果与聚合统计，完整解码全部三相机录像并核对同回合
帧数；不改原生执行、封存结果或资格，不额外启动GPU任务。单调用通过不代表完整计划通过。

定向测试7项通过：完整成功/失败案例及正常owner终止策略、部分完成、执行异常、重复案例、
原始结果不同、录像损坏和相机帧数不同。首轮4失败/3通过因Python3.10没有file_digest，
改为分块摘要后通过；两轮日志均保留。复用完整资产两例实际产物验证工具，6段录像
共3231帧完整读回，未重新执行任务；robodojo-general-readback-<run>.json保留两份报告。
已确认测试进程结束及fixture无打开引用，清理112个可重建测试文件/39588字节，
逐文件计划与账本robodojo-readback-tests-prune*保留；原生数据和缓存不清理。

同期RoboTwin blocks_ranking_size:easy（951a6ee27dc24acc）完成100例，38次原生成功，
零执行异常/排除，100段录像97082帧读回通过，累计700例；证据g1-robotwin-readback-同run.json。
下一配置blocks_ranking_size:hard（678fba6bc92443be）已运行，余92配置排队。

### LIBERO/RoboCasa长序列自动读回准备（2026-11-10）

新增scripts/validation/readback_native_sequence.py，复用现有两基准采集器，从原始请求、
原生结果与任务证据重新采集并逐字段对比封存结果，再复用RoboDojo工具的媒体解码函数。
核验预期执行/案例预算、完整回收、案例唯一性和全部录像；LIBERO核对媒体清单与
steps+1帧数，RoboCasa保留原生采样规则，不自行假设每控制步一帧。工具仅作外部审计，
不改变生产实现、运行身份或原生资格。

定向测试5项通过，覆盖完整读回、缺少预算、原生证据与封存结果不同、帧数不一致和
解码器失败传播。现有OFT四例f64d2fc9549542aa及RoboCasa两例9f0fac45cd064138重读成功，
6段录像分别16/677帧，未重新执行模型或任务；报告libero-general-readback-同run.json、
robocasa-general-readback-同run.json。测试10文件/4500字节已核验无引用后按清单清理，
日志与native-sequence-readback-tests-prune*保留。

三项只读监控现均存活：RoboTwin session78327；RoboDojo session91176，
g1-robodojo-watch-readback.py每5分钟检查162调用；LIBERO/RoboCasa session72662，
g1-native-sequences-watch-readback.py每5分钟检查五条共8000例序列。后两者已实际读取
API确认全部排队，未声称已读回全量。完成后校验冻结case_ids，再生成带工具摘要的报告；
既有报告匹配输入摘要时跳过，异常停止审计并保留traceback，不停止或重启原生任务。
这些监控不修改数据库或申请额外GPU执行租约，服务755035持续运行。

### RoboTwin前1000例增量验收（2026-11-10）

前10配置/1000例均已完成，零执行异常/排除，1000段录像完整读回、摘要与原生结果对应，
每项回收完成。最新三项如下，前七项见上述记录：

| 配置 | run | 原生成功/100 | 解码帧数 |
| --- | --- | --- | --- |
| blocks_ranking_size:hard | 678fba6bc92443be | 28 | 103943 |
| click_alarmclock:easy | 5e80e159bdfb4601 | 65 | 19190 |
| click_alarmclock:hard | 9b99709a50564e05 | 47 | 24042 |

汇总g1-robotwin-first-ten-summary.json直接引用10份增量报告，没有重复解码。
仍仅覆盖10000例计划的10%，不生成完整官方成绩或改变资格。下一配置click_bell:easy
（2fd96f289aec476d）正在运行，余89配置排队；三项监控均再次确认存活，后续五条
LIBERO/RoboCasa序列及162次RoboDojo调用仍排队。没有更改原生条件或执行预算。

### RoboTwin发布参考身份核对（2026-11-10）

已读取[官方榜单数据](https://robotwin-platform.github.io/data/robotwin_leaderboard.json)，
保存robotwin-leaderboard-reference.json及页面快照。数据文件board.updated=2026-10-30，
cotrain:Pi_05条目明确联合训练、Aloha-AgileX、50任务、每任务100次clean/randomized；
逐任务数组重算与字段一致：clean=70.66%、randomized=46.00%，按两条件均值计算58.33%。
这些是保存的原始数据数值，不沿用搜索摘要中舍入后的70.7%/58.35%，也不将本次部分
结果求均值后与全任务参考比较。

当前模型使用官方档案revision a967b852afa21a9cbf19a198f7e653109042e87c、step29999，
档案SHA957b07d4319746c70ed5173c2b0ae11b96872410d139931de603d9b4c974ee1c。
榜单条目没有绑定checkpoint摘要、执行源码revision、资产身份或评测seed，故仍不能
证明与本次完全同身份。g1-robotwin-published-reference-review.json保存快照摘要、
当前权重来源、已完成10配置的任务对应及比较缺口；official_score_comparable=false，
不授予完整计划成绩或原生等价资格。本轮仅公开元数据读取，没有下载权重或更改环境。

### ManiSkill当前验收说明同步（2026-11-10）

maniskill-native-evaluation.md现以既有520例完整读回为当前状态，将开发冒烟的待办
明确标为当时状态；保留人工state对照、两回合独立原生对照各自的证明范围。
复用g1-maniskill-full-readback.json核对26调用、520例、404次success_once、
189次success_at_end和36320解码帧，未重新执行模型、解码或修改资格。
本项仅文档更新，检查差异与证据文件存在性；原生队列继续运行。

### RoboTwin两条件click_bell完成（2026-11-10）

第11/12配置分别完成100例：click_bell:easy（2fd96f289aec476d）原生成功33次、
100段录像28886帧；click_bell:hard（90eec25fa67e4794）原生成功36次、100段录像
27864帧。两份g1-robotwin-readback-<run>.json均核验零执行异常/排除、完整回收及
原生结果/录像摘要和完整解码。累计1200例，仍不授予10000例完整成绩或官方可比资格。

20:50 UTC后第13配置dump_bin_bigbin:easy（dd04a3a4c2e54024）开始，余87项排队。
只读健康检查通过、唯一活动租约指向该运行，服务PID755035未变，磁盘剩余2894GiB；
三项增量监控持续存活。LIBERO三条、RoboCasa两条及RoboDojo162次调用仍排队，
不记为已执行。没有改动预算、队列顺序、模型或执行身份，也没有重复解码旧报告。

### RoboTwin两条件dump_bin_bigbin完成（2026-11-10）

第13/14配置分别完成100例：easy（dd04a3a4c2e54024）原生成功95次、100段录像
21642帧；hard（36e5f889012048e1）成功44次、100段录像41712帧。对应的
g1-robotwin-readback-<run>.json均核验零执行异常/排除、完整回收、原生结果及
全部录像摘要与完整解码。累计1400例，未生成完整官方成绩或变更资格。

hard运行约一小时后只读核验日志动作步仍推进、已有94回合录像、日志979220字节；
GPU0利用率78%，服务755035仍存活。22:33 UTC该配置完成并自动进入第15配置
grab_roller:easy（a73ccce14cba4364），余85项排队；没有因观察等待而重启或缩短预算。
RoboDojo及LIBERO/RoboCasa的两项读回监控再次确认存活，相应全量调用仍排队。

### RoboTwin第15至17配置完成（2026-11-10）

| 配置 | run | 原生成功/100 | 完整解码帧数 |
| --- | --- | --- | --- |
| grab_roller:easy | a73ccce14cba4364 | 99 | 9143 |
| grab_roller:hard | ec045b9c7bd9471d | 97 | 9795 |
| handover_block:easy | 2079cc59e9204c89 | 40 | 59281 |

三份g1-robotwin-readback-<run>.json均核验100例/100录像、零执行异常/排除、
完整回收、原生结果与录像摘要和完整解码。累计1700例，不生成全范围官方成绩。
handover_block:easy运行一小时后仍有动作步推进、83个回合录像，随后正常完成；
未因观察等待而重启任务。当前handover_block:hard（633e16c87e7a4c15）运行，
余82配置排队。三项监控继续存活；其他五条长序列和162次RoboDojo调用仍排队。

### RoboTwin前2000例增量汇总（2026-11-10）

| 配置 | run | 原生成功/100 | 完整解码帧数 |
| --- | --- | --- | --- |
| handover_block:hard | 633e16c87e7a4c15 | 9 | 75340 |
| handover_mic:easy | 76d57dd1355d480f | 99 | 21562 |
| handover_mic:hard | 66d1a97044544aa6 | 8 | 56885 |

以上三配置均完整完成，零执行异常/排除、回收完成，每项100段录像摘要及完整解码通过。
g1-robotwin-first-twenty-summary.json引用20份既有增量报告并保存其摘要，核对2000个
案例ID唯一、2000段录像及839207帧合计；不重复解码，也不生成部分任务的官方总成绩。
汇总首次把videos列表误当计数而断言失败，改为列表长度后通过；原始读回报告未改动。

04:27 UTC确认第21配置hanging_mug:easy（4ac63323830a42a0）正在运行，余79项排队，
活动租约唯一且属于该运行，服务755035持续存活，剩余磁盘2894GiB。三项监控均存活，
其他基准仍排队。完整10000例及第一阶段最终验收尚未完成，第二阶段尚未开始。

### RoboTwin第21至24配置完成（2026-11-10）

| 配置 | run | 原生成功/100 | 完整解码帧数 |
| --- | --- | --- | --- |
| hanging_mug:easy | 4ac63323830a42a0 | 22 | 77065 |
| hanging_mug:hard | 6d38b1fef2844cb2 | 15 | 81072 |
| lift_pot:easy | de31143164404767 | 100 | 10690 |
| lift_pot:hard | 99854f7ecd844011 | 36 | 29574 |

四份g1-robotwin-readback-<run>.json均核验100例/100录像、零执行异常/排除、完整回收、
原生结果与全部录像摘要和完整解码；累计2400例，不生成全范围官方成绩。
监控输出曾因积累而截断，已从持久jsonl及各结果报告补核，未据观察中断重启原生任务。
10:10 UTC确认move_can_pot:easy（7619629f5b074225）运行、余75配置排队，
三个监控仍存活。其他五条长序列及162次RoboDojo调用仍排队，第二阶段尚未开始。

### RoboTwin两条件move_can_pot完成（2026-11-10）

第25/26配置分别完成100例：easy（7619629f5b074225）原生成功57次、100段录像
25579帧；hard（8bdd2d288a644bca）成功10次、100段录像37626帧。两份
g1-robotwin-readback-<run>.json均核验零执行异常/排除、完整回收、原生结果及全部
录像摘要与完整解码；累计2600例，未授予完整成绩或官方可比资格。

hard运行一小时后已产生93个回合录像、动作步持续推进，日志878330字节，随后正常完成。
11:22 UTC第27配置move_pillbottle_pad:easy（f2bbe2f901644b7f）开始，余73配置排队。
没有修改预算或重启任务；三项监控存活，其他基准全量任务仍排队。

### RoboTwin两条件move_pillbottle_pad完成及并行归属（2026-11-10）

第27/28配置各完成100例：easy（f2bbe2f901644b7f）原生成功42次、100段录像
29497帧；hard（49c2baa3ad3e492f）成功28次、100段录像34564帧。两份
g1-robotwin-readback-<run>.json核验零执行异常/排除、完整回收、原生结果及全部
录像摘要与完整解码；累计2800例，不代表10000例完整验收或官方成绩可比。
13:13 UTC第29配置move_playingcard_away:easy（8e2588dd7d714d71）运行，
余71配置排队；三个监控句柄仍存活，LIBERO/RoboCasa五条长序列及RoboDojo
162次调用尚在排队。没有重启服务或修改在途执行身份。

合成窗口已在独立worktree推进至ea80c54，进度文档记录七个开发单元及其局部检查，
原生全量、LeRobot联合验收等仍未完成。本窗口仅只读核对其进度，不接管或重复开发。
合成涉及共享资源评测代码的拆分，最终集成须审查执行身份变化并按影响重新验证；
当前运行的评测源码和环境保持不变。整条依赖链尚未合入main，也未推送。

### RoboTwin三千案例读回（2026-11-10）

第29/30配置move_playingcard_away两条件均完成100例：easy
（8e2588dd7d714d71）原生成功79次、100段录像17386帧；hard
（e05f843f8f854bed）成功69次、100段录像22528帧。新增两份读回报告确认
零执行异常/排除、完整回收、原生结果及录像摘要和完整解码通过。

g1-robotwin-first-thirty-summary.json引用30份增量报告并记录其SHA256，核对
3000个案例ID及3000段录像路径唯一、合计1204788帧；复用已通过读回证据，
不重新解码，也不把部分范围汇总当成官方总成绩。完整10000例尚未结束。
14:10 UTC健康接口正常，服务755035持有唯一执行租约，属于第31配置
move_stapler_pad:easy（dab2e5bb1e8f441b）；磁盘剩余2890GiB。未改变队列、
执行身份、预算或服务配置。本次只增加验收汇总与文档，主线仍等待完整依赖验收。

### RoboTwin两条件move_stapler_pad完成（2026-11-10）

第31/32配置各完成100例：easy（dab2e5bb1e8f441b）原生成功28次、录像32834帧，
hard（f5f1534596f045cd）成功19次、录像36377帧；两份g1-robotwin-readback-<run>.json均确认
100段录像摘要及完整解码通过、零执行异常/排除和完整回收。累计3200例，
其余6800例未完成，不能称为全范围或官方可比成绩。

15:43 UTC第33配置open_laptop:easy（54cdd63665844243）已进入加载策略，
余67配置排队。第31项完成时短暂观察到无活动子运行，后续同一监控确认第32项
正常启动；没有因任务交接空隙重启服务或干预队列。其他基准全量监控仍在运行。

### RoboTwin两条件open_laptop完成（2026-11-11）

第33/34配置各完成100例：easy（54cdd63665844243）原生成功99次、录像13966帧；
hard（d0f1d14b1cc049d4）成功67次、录像32956帧。两份
g1-robotwin-readback-<run>.json均确认100段录像摘要及完整解码通过、零执行异常/
排除和完整回收；累计3400例，不代表完整10000例验收或官方成绩可比。

11月10日17:07 UTC（本地11月11日01:07）第35配置open_microwave:easy
（4470559b579b495e）进入评测，余65配置排队。RoboDojo 162次调用及LIBERO/
RoboCasa五条长序列仍排队，其监控句柄存活。当前执行身份、队列与预算均未修改。

### RoboTwin两条件open_microwave完成（2026-11-11）

第35/36配置各完成100例：easy（4470559b579b495e）原生成功88次、录像54964帧；
hard（5432dd27c6c14acd）成功49次、录像94053帧。两份增量读回报告均确认
100段录像摘要及完整解码通过、零执行异常/排除和完整回收；累计3600例。

hard运行期间，间隔一小时观察到录像文件从45增至95，日志由1194622增至2315983
字节、动作步持续更新，随后正常完成。没有因等待时间较长重启或缩减预算。
资源抽查为GPU 0使用14947MiB、GPU 1使用1863MiB，可用内存42786MiB，
磁盘剩余2830GiB（11月10日19:35 UTC附近快照，非后续实时保证）。

11月10日20:46 UTC第37配置pick_diverse_bottles:easy（068bb6a97ee542fc）
进入评测，余63配置排队。其他基准长测监控仍存活，完整10000例和整阶段验收未完成。

### 第37配置及合成浏览器协调（2026-11-11）

pick_diverse_bottles:easy（068bb6a97ee542fc）完成100例，原生成功57次，零执行
异常/排除、完整回收；100段录像23352帧摘要和完整解码通过。读回报告为
g1-robotwin-readback-068bb6a97ee542fc.json，累计3700例。11月10日21:28 UTC
对应hard（85daeb73b1f4481b）已进入评测，余62配置排队。

只读查看合成窗口进度，单元22明确其G2未完成、因该窗口没有浏览器连接而blocked；
346配方正式前端全量及全部当前身份验收仍未执行，不能沿用其有限开发探针。
本窗口随后实际检查得到可用IAB浏览器（id 2），因此浏览器并非所有窗口均不可用。
尝试打开独立合成服务http://127.0.0.1:8081返回ERR_CONNECTION_REFUSED；本机
GET /api/health交叉核对8081同样拒绝连接，而8080评测服务正常。这表明合成文档
中的旧服务PID不能代表当前存活状态，尚不能开始页面验收。

后续集成可复用本窗口浏览器，但须先在合成工作归属及资源隔离边界内恢复其独立服务，
重新核对输入准备、当前代码/数据根与GPU执行窗口，再通过前端正式提交。此次没有
修改合成worktree、重启其服务或创建合成作业；本窗口评测队列保持运行。浏览器可用
仅解除一种工具条件，不意味着合成前端或全量验收通过。

### RoboTwin第38配置完成（2026-11-11）

pick_diverse_bottles:hard（85daeb73b1f4481b）完成100例，原生成功38次；
g1-robotwin-readback-85daeb73b1f4481b.json确认零执行异常/排除、完整回收，
100段录像28850帧摘要和完整解码通过。两条件均完成，累计3800例；完整10000例
及官方可比资格仍未完成。11月10日22:21 UTC第39配置pick_dual_bottles:easy
（b537e058066d41ac）进入评测，余61配置排队。其他五条长序列和162次RoboDojo
调用仍排队，三个监控句柄存活；没有修改代码、环境或队列。

### RoboTwin四千案例读回（2026-11-11）

第39/40配置pick_dual_bottles各完成100例：easy（b537e058066d41ac）原生成功
76次、录像17819帧；hard（8fe32e20acff4eff）成功62次、录像21872帧。新增两份
读回报告均确认零执行异常/排除、完整回收和100段录像摘要/完整解码通过。

g1-robotwin-first-forty-summary.json保存40份增量报告摘要，核对4000个案例ID
和4000段录像路径唯一，合计1561831帧；复用已完成读回，不重复解码或产生部分范围
官方总成绩。完整10000例及官方比较资格仍未完成。
11月10日23:37 UTC第41配置place_a2b_left:easy（184e5e5711864bae）开始加载策略，
余59配置排队；其他基准的监控句柄存活、五条长序列和162次RoboDojo调用仍排队。
任务交接时短暂无活动子运行，后续同一监控确认正常接续，未据此重启服务。

### RoboTwin两条件place_a2b_left完成（2026-11-11）

第41/42配置各完成100例：easy（184e5e5711864bae）原生成功72次、录像22523帧；
hard（65ef4bd4d97b4027）成功49次、录像28394帧。两份增量读回报告确认零执行
异常/排除、完整回收和各100段录像摘要及完整解码通过；累计4200例，完整10000例
及官方比较资格仍未完成。

00:54 UTC第43配置place_a2b_right:easy（42be690c53fd4c9e）进入评测，余57配置
排队；第42项完成时的交接空隙已由下一次实时监控确认正常接续。其他基准长测监控
仍存活，未修改运行代码、执行身份、预算或队列。

### 两项只读监控退出后恢复（2026-11-11）

01:04 UTC附近，RoboTwin监控句柄78327以143退出；随后确认LIBERO/RoboCasa
监控72662也以143退出，RoboDojo监控91176仍存活。退出原因未确定，不能据此认定
原生任务失败。宿主进程及API交叉核对：服务755035健康，唯一执行租约仍属于
第43配置42be690c53fd4c9e，其原生worker 3073190仍运行；未发现上述两项监控的
存活副本。首次诊断输出遗漏排除streams而过大被截断，后续恢复使用监控自身的精简输出。

核对两份监控脚本可复用已有完成报告后，仅恢复这两个只读监控：新句柄42868
（RoboTwin）、1560（LIBERO/RoboCasa）。01:06 UTC均已实际返回正常状态：42项
完成、1项运行、57项排队；五条长序列仍排队。已有42份RoboTwin读回报告被复用，
没有重新解码、重启服务/原生任务、修改预算、执行身份或队列，也未删除任何报告。

### RoboTwin第43配置与并行归属复核（2026-11-11）

place_a2b_right:easy（42be690c53fd4c9e）完成100例，原生成功70次；增量报告
g1-robotwin-readback-42be690c53fd4c9e.json确认零执行异常/排除、完整回收、100段
录像摘要及22389帧完整解码通过。本轮只复核报告字段、录像数及逐视频帧数之和，
没有重复解码，未修改报告或原生数据。
累计4300例，完整10000例及官方可比资格仍未完成。01:47 UTC只读监控确认
第44配置place_a2b_right:hard（1d91c62f778f43b5）仍在运行，余56项排队；
01:46 UTC另外两项监控确认五条长序列及162次RoboDojo调用仍排队。

用户再次询问并行窗口启动方式时，实际核对已有合成worktree及分支，未另建重复分支。
合成工作区HEAD为237423a、无未提交修改，其unit26已记录服务恢复及第二批27项
前端官方格式读回登记，连同首批累计57项ManiSkill验收；此前unit22浏览器阻塞和
8081离线不能继续当作最新状态。上述合成数字来自该窗口的进度记录，本窗口尚未
独立审计全部证据；未操作其服务、数据库、代码或任务。剩余G2及最终集成继续保留。

### 长测案例前端及录像补验（2026-11-11）

在实际8080浏览器从模型评测进入RoboTwin任务列表，打开既有10000例执行，再查看
第43配置place_a2b_right:easy的尝试与案例证据。页面加载后正确显示100例、原生
成功率70%、执行异常0；100个案例含原生seed、动作计数、指令和头部相机录像。
第44配置同时显示执行中/原生评测，没有因查看旧配置而取消或重建任务。

1280×720和768×900窗口下检查证据区与英文长指令换行，文档宽度分别1265、753，
无横向溢出，所查看区域未见文字重叠。首例录像通过真实播放控件播放到14.4秒末尾，
实际尺寸320×240、readyState=4、无播放器错误；对应读回报告首例144帧/10fps。
证据保存在维护目录g1-robotwin-4300-browser-review.json，以及同前缀的
browser-desktop.jpg、browser-narrow.jpg、browser-video.jpg。恢复窗口尺寸并关闭
临时标签页，没有修改服务、冻结身份、预算或队列。

页面仍明确提示“案例录像已登记；此结果未登记完整解码验证”，与外部读回报告的
证据层次相符。当前浏览器能力仅有visibility和viewport，无实际浏览器缩放控制；
本轮没有重复无效快捷键，也未把窗口尺寸或设备像素比变化当作缩放通过。
本次是现有长测的前端补验，未改变产品代码，不重复CPU回归、构建或录像离线解码。

### 全量任务顶部进度汇总（2026-11-11）

实际长测页面有100张配置卡，但顶部缺少完成/运行/排队汇总。共享原生评测页现在
展示完成配置进度条、各状态数量、当前配置及其seed或策略RNG、已记录案例数。
仅使用现有详情轮询的数据，不新增API、轮询或派发动作；清理中的配置不提前算完成，
并明确配置完成不等于任务成功，案例数来自当前尝试已经发布的结果。

新增用例覆盖任务成功为零时的配置完成、完成状态但尚在清理、失败、排队和未开始
的分别展示。沙箱测试仅返回20个文件级结果，没有当成逐项回归证据；宿主执行
node --test apps/web/tests/*.test.cjs确认293项全部通过。npm --prefix apps/web run build
通过，保留既有大于500 kB的分块提示。日志为g1-progress-summary-all-web-tests-host.log
和g1-progress-summary-build.log。改动仅为前端展示，没有重跑已完成原生回归或后端测试。

浏览器首次打开使用旧缓存构建；显式reload后确认载入index-uvWOSh8O.js。实际运行数据
显示43/100配置、4300/10000案例及1运行/56排队；检查过程中自动更新为44/100、4400例，
处于下一配置接续前的56项排队状态，无需手动刷新。1280×720及768×900窗口下汇总与
长配置名可读，窄窗口文档宽753小于视口768，无横向溢出。截图为维护目录中的
g1-progress-summary-desktop.jpg及g1-progress-summary-narrow.jpg；窗口覆盖已恢复，
临时标签页已关闭。此处页面更新证据不替代第44配置尚待发布的外部录像读回报告。

本轮修改前核对交接后分支差异无交叉；新增共享评测页三个文件也未被合成分支修改。
评测与合成仍各自推进，不合并或改写在途历史；整条分支完整原生验收未完成，暂不合入main。

### RoboTwin第44配置完成与监控接续（2026-11-11）

place_a2b_right:hard（1d91c62f778f43b5）完成100例、原生成功42次。02:15 UTC
读回报告确认100段录像、31425帧、零执行异常/排除及完整回收；本轮核对逐视频帧数
之和与总帧数一致。easy/hard均完成，累计4400例，完整10000例及官方可比资格未完成。

随后监控句柄42868返回143，原因未确定；宿主API与进程核对确认服务755035仍健康，
第45配置place_bread_basket:easy（cc605fe67beb46ae，worker 3173131）已进入原生评测，
55项排队。无RoboTwin监控存活副本；RoboDojo 91176及LIBERO/RoboCasa 1560仍存活。
仅恢复同一只读监控，新句柄21172于02:19 UTC返回44完成/1运行/55排队，复用已有
44份读回报告，未重复解码。没有重启服务/原生任务、调整队列或修改冻结身份。

### 长序列只读监控改由独立用户服务持有（2026-11-11）

02:47 UTC确认RoboTwin 21172和RoboDojo 91176监控仍存活；LIBERO/RoboCasa
监控1560已退出143，原因未确定。宿主进程核对没有同脚本存活副本，API确认三条
LIBERO和两条RoboCasa序列均仍排队。RoboTwin第45配置的有界日志检查显示已完成
57回合、产生58段录像，未将部分输出作为正式完成结果。

为减少长期监控对交互会话存续的依赖，复用同一脚本启动独立瞬态用户服务
`sim-platform-g1-native-sequences-readback.service`，工作目录为本评测worktree。
02:49 UTC实际核对active/running、MainPID=3214684，并收到五条序列的正常排队输出。
原脚本每300秒查询，复用已读回报告，全部完成或发生失败即退出；启动使用--collect，
服务退出后自动释放单元。不设置自动重启，不修改服务755035、原生任务或数据身份。

后续用systemctl --user show查询该精确服务，而非再轮询已失效句柄1560。
若需要结束观察，仅停止此精确单元；不得停止评测服务或其他工作区服务。
监控输出仍写g1-native-sequences-watch-readback.jsonl，完成证据沿用原位置。

### RoboTwin第45配置验收及监控持有方式切换（2026-11-11）

place_bread_basket:easy（cc605fe67beb46ae）完成100例，原生成功65次；03:11 UTC
读回报告确认零执行异常/排除、完整回收、100段录像37532帧。复核run/execution身份、
逐视频帧数之和以及100个案例ID和视频路径各自唯一，未重复解码。累计4500例，
完整10000例及官方可比资格仍未完成。第46配置place_bread_basket:hard
（41f4b130eef4410f）随后进入原生评测，余54项排队。

鉴于此前两次RoboTwin交互监控退出，确认旧监控3181181的精确命令及无读回子进程后，
仅向该监控发送SIGTERM；句柄21172明确返回143，本次退出为主动切换，并非未知故障。
随后以同一脚本、工作目录和证据目录启动瞬态用户服务
`sim-platform-g1-robotwin-readback.service`（--collect，无自动重启）。03:16 UTC核对
active/running、MainPID=3246929及45完成/1运行/54排队的实际输出，已有45份报告复用。
原评测服务755035持续运行，未重启原生任务或修改队列、预算、冻结身份。

后续按精确单元名查询该监控，不再轮询已退出句柄21172。原脚本全部完成或出现失败/
取消后退出，单元随即释放；输出仍为g1-robotwin-watch-readback.jsonl，读回报告路径不变。
LIBERO/RoboCasa独立监控服务已确认持续active/running；RoboDojo仍沿用原监控91176。

### RoboTwin第46配置完成及并行进度复核（2026-11-11）

place_bread_basket:hard（41f4b130eef4410f）完成100例，原生成功55次。04:26 UTC
读回报告确认100段录像44745帧、零执行异常/排除、完整回收；核对run/execution身份、
逐视频帧数之和、案例ID及录像路径唯一性通过，没有重复解码。两条件均完成，累计
4600例，完整10000例及官方可比资格仍未完成。04:27 UTC独立监控确认第47配置
place_bread_skillet:easy（6156db34c27944e1）开始加载策略，余53项排队。

只读查看合成worktree：HEAD为9d7edbf、工作区干净。其进度记录当前346项中135项
正式验收通过；新冻结的43项MimicGen和两项RoboTwin补验计划尚不算通过，第四批
继续执行，LIBERO输入仍在准备。该窗口还保留其他READY批次、登记/补验和实际缩放
待办。本窗口未审计全部G2证据或操作其服务、作业及文件，最终集成仍待两侧完整验收。

### RoboTwin第47、48配置完成及并行交接复核（2026-11-11）

place_bread_skillet两条件完成：easy（6156db34c27944e1）原生成功79/100，
100段录像21972帧；hard（84a3329dccf148c5）成功52/100，100段录像31947帧。
本轮核对两份读回报告的run/execution身份、100个唯一案例及录像路径、逐段帧数之和、
零执行异常/排除与完整回收，未重复解码。hard报告于06:10 UTC发布，原生结果摘要为
5aeed443793db42e3353f6e0436b098ca862802ff52c8880636938733adff146。
报告仍在维护目录的g1-robotwin-readback-<run_id>.json，累计4800例完成并读回；
完整10000例及官方可比资格仍未完成。

06:10 UTC独立监控确认48完成/1运行/51排队，第49配置place_burger_fries:easy
（a9ff54d7506e45ff）开始加载策略。RoboTwin与LIBERO/RoboCasa监控用户服务均实际
active，RoboDojo监控91176也返回存活且162调用排队；未重启任何原生任务或修改冻结身份。
宿主检查主存可用约44GB、磁盘约2802GiB可用；该快照不代替后续启动测试前的资源检查。

用户再次询问独立合成窗口的接续方式，本轮确认既有worktree及交接文件后说明直接续接，
没有新建重复分支。只读核对合成HEAD d50b028、工作区干净，其进度记录164/346项正式
通过（ManiSkill57、RoboTwin100、MimicGen6、RoboCasa回放1）；本窗口未独立审计全部
合成证据，不操作其文件、服务或作业。原窗口继续G0/G1，最终集成仍待完整依赖链验收。

### RoboTwin第49配置完成（2026-11-11）

place_burger_fries:easy（a9ff54d7506e45ff）完成100例，原生成功81次。
06:58 UTC读回报告确认100段录像27748帧、零执行异常/排除和完整回收；
本轮核对run/execution身份、逐视频帧数之和、100个案例及录像路径各自唯一，
未重复解码。原生结果摘要ba49ec2089450c7d3a3bc099f067ff43323aaccc239529fe54387608ab2f4afe。
累计4900例完成并读回；完整10000例及官方可比资格仍未完成。

监控用户服务3246929在整个观察窗口保持active，最后返回49完成、51排队。
只读观察进程因检测到新完成项正常退出，不代表评测或监控停止。没有重启任务、
修改预算或冻结身份；没有代码改动，因此复用既有相关测试，不重复完整回归。

### RoboTwin第50配置及半程读回汇总（2026-11-11）

place_burger_fries:hard（632b493ac5434cd9）完成100例，原生成功87次。
07:48 UTC读回报告确认100段录像25868帧，零执行异常/排除、完整回收。
原生结果摘要f6e28e3331720d2b668065ba5fed38a564b31ac887dc141f8ad7b438a23158df。
随后第51配置place_can_basket:easy（cc4049994e7040c6）开始加载策略，49项排队。

复用50份通过的增量读回报告，逐份核对执行身份、100案例/录像、帧数之和、回收与
零执行异常/排除；前40份报告摘要与既有40配置汇总完全一致。跨报告核对5000个案例ID
和5000条录像路径各自唯一，累计1856374帧，没有重复完整解码。每份报告SHA256及
原始路径登记在维护目录`g1-robotwin-first-fifty-summary.json`。
这只是100配置中的前50项，并非官方完整10000例，也不把部分成功率与全榜成绩比较；
汇总明确保留full_execution_completed=false、official_score_comparable=false。

只读监控服务在观察期间保持active，RoboDojo监控91176仍存活且162调用排队，
LIBERO/RoboCasa监控服务3214684也为active。磁盘可用约2796GiB。
未重启任务、调整队列或改变冻结身份。本轮仅记录新增证据，无代码修改；完整依赖链
仍待后续验收，未合入main、未推送或清理在用分支。

### RoboTwin第51配置完成及合成只读接续（2026-11-11）

place_can_basket:easy（cc4049994e7040c6）完成100例，原生成功66次。
09:11 UTC读回报告确认100段录像40683帧、零执行异常/排除和完整回收。
核对run/execution身份、逐视频帧数之和、100个案例及录像路径各自唯一，未重复解码。
原生结果摘要496085484ac4f4fe247bb2a5bf4e756768701e6bb73fe76afb23344219727f05。
累计5100例完成并读回；完整10000例及官方可比资格仍未完成。
监控确认第52配置place_can_basket:hard（555c39246e724e08）开始加载策略，余48项排队。

此前07:52 UTC只读查看合成worktree，HEAD为285d810、工作区干净，其记录196/346项
正式通过：ManiSkill58/61、RoboTwin100/100、MimicGen26/43、RoboCasa回放12/12、
LIBERO0/130。后续仍由该窗口推进；本窗口没有独立审计全部G2证据或操作其文件和作业。
本轮仅更新进度，无代码或冻结身份变动；未合入main、未推送，保留在用分支。

### RoboTwin第52配置完成及并行约束接续（2026-11-11）

place_can_basket:hard（555c39246e724e08）完成100例，原生成功10次。
11:28 UTC读回报告确认100段录像66904帧、零执行异常/排除和完整回收；核对执行身份、
逐段帧数之和、案例及录像路径唯一性通过，未重复解码。任务自身失败不计为执行异常，
也不引入额外成功率门槛。原生结果摘要
c40a4959845213640441ee87da861b0f1412d81b3278e80e87110f57d35f9a97。
累计5200例完成并读回；第53配置place_cans_plasticbox:easy（c9cced82cc59480b）
开始加载策略，余47项排队。完整10000例及官方可比资格仍未完成。

只读查看合成worktree：HEAD d0860cf、工作区干净，其记录220/346项正式通过，
分别为ManiSkill60/61、RoboTwin100/100、MimicGen35/43、RoboCasa回放12/12、
LIBERO13/130。PushT诊断仍未成功，未改生产输入或增加通过计数；其他在途及未登记
结果仍由合成窗口处理，本窗口未独立审计全部证据。

该窗口另记录用户新增下载额度与时间限制：最多再下载8,000,000,000 bytes，其余资源
在2026-11-12 00:00 Asia/Shanghai之后继续。受限下载器及账本由合成窗口管理，
当前已保留断点等待，不重置额度、不另开下载器绕过限制。本评测窗口没有新增下载，
继续现有资产长测，不操作合成文件、服务或任务。完整依赖链仍待验收，未合入main或推送。

### RoboTwin第53配置完成（2026-11-11）

place_cans_plasticbox:easy（c9cced82cc59480b）完成100例，原生成功31次。
13:19 UTC读回报告确认100段录像68067帧、零执行异常/排除及完整回收；核对执行身份、
逐视频帧数之和、100个案例及录像路径各自唯一，未重复解码。原生结果摘要
5a4a4fdac5a4005ca0023d2f36962721fd505611c24a665bcb589a3b0b0ea468。
累计5300例完成并读回；完整10000例及官方可比资格仍未完成。

13:20 UTC监控确认第54配置place_cans_plasticbox:hard（06ceaedcb3da429a）加载策略，
余46项排队。独立监控在整个观察窗口保持active；没有重启任务、修改预算、冻结身份或
排队顺序。本轮仅记录新增证据，无代码变化，不重复已有测试；未合入main、未推送。

### RoboTwin第54配置完成及合成范围更新（2026-11-11）

place_cans_plasticbox:hard（06ceaedcb3da429a）完成100例，原生成功76次。
14:38 UTC读回报告确认100段录像37759帧、零执行异常/排除及完整回收；核对执行身份、
逐视频帧数之和、案例及录像路径唯一性通过，未重复解码。原生结果摘要
5b656abf633b8cb52d4390f27849414636840d7a288aa0b147eb8ff8368029e9。
累计5400例完成并读回；第55配置place_container_plate:easy（ef33f484175f45b9）
已开始加载策略，余45项排队。完整10000例及官方可比资格仍未完成。

14:39 UTC只读查看合成worktree：HEAD cb73e12，记录296/346项正式通过，分别为
ManiSkill60/61、RoboTwin100/100、MimicGen43/43、RoboCasa回放12/12、LIBERO81/130。
其完整CPU回归记录7917通过/43跳过，属于合成窗口证据，不能代替本窗口最终集成验证。
仍有11个未提交或未跟踪文件，归属该窗口的PushT历史位置IK版本化接入，尚不算通过；
本窗口没有修改、暂存或提交这些文件。其余49项LIBERO资源仍受下载时间额度约束，
真实浏览器缩放与最终集成仍待完成。本窗口仅接续进度，未独立审计全部G2证据。

本轮评测侧只有验收记录更新，无代码、任务、预算或冻结身份变化；未合入main、未推送。

### RoboTwin第55配置完成（2026-11-11）

place_container_plate:easy（ef33f484175f45b9）完成100例，原生成功94次。
15:02 UTC读回报告确认100段录像15561帧、零执行异常/排除及完整回收；核对执行身份、
逐视频帧数之和、案例与录像路径唯一性通过，未重复解码。原生结果摘要
6832c76d416c419993da70704f42e900fa7ada9ffe163e0876efae3867bf41f5。
累计5500例完成并读回；完整10000例及官方可比资格仍未完成。

15:03 UTC监控确认第56配置place_container_plate:hard（c2b4cede8d384a93）加载策略，
余44项排队。独立监控在观察窗口保持active；没有重启任务、修改预算、冻结身份或队列。
本轮仅记录新增证据，无代码变化，不重复已有测试；未合入main、未推送。

### RoboTwin第56配置完成（2026-11-11）

place_container_plate:hard（c2b4cede8d384a93）完成100例，原生成功75次。
15:44 UTC读回报告确认100段录像22808帧、零执行异常/排除及完整回收；核对执行身份、
逐视频帧数之和、案例与录像路径唯一性通过，未重复解码。原生结果摘要
af3fc8cfb71e0a55ea4d470d048ce3497be019ea4c0cbc53266576dc77872f68。
累计5600例完成并读回；完整10000例及官方可比资格仍未完成。

监控确认第57配置place_dual_shoes:easy（e8d0da857a1f4f94）加载策略，余43项排队。
独立监控在观察窗口保持active；没有重启任务、修改预算、冻结身份或队列。
本轮仅记录新增证据，无代码变化，不重复已有测试；未合入main、未推送。

### RoboTwin第57配置完成及合成最终阶段接续（2026-11-12）

place_dual_shoes:easy（e8d0da857a1f4f94）完成100例，原生成功62次。
11月11日16:52 UTC读回报告确认100段录像38350帧、零执行异常/排除及完整回收；
核对执行身份、逐视频帧数之和、案例与录像路径唯一性通过，未重复解码。原生结果摘要
da551ca3dd198e9460da81d0e4f7ee525ec7c56ee6a89d3409357d0919ae1acc。
累计5700例完成并读回；第58配置place_dual_shoes:hard（2903a88cc9804df0）加载策略，
余42项排队。完整10000例及官方可比资格仍未完成。

只读查看合成worktree：HEAD 4176dda、工作区干净。PushT位置IK v2显式接入后，该窗口
重新通过前端执行新代码全量验收，当前阶段81/346（ManiSkill61/61、RoboTwin20/100）。
之前296/346为历史阶段数量，不能混入最终阶段计数；已同步修正本页摘要。当前树CPU
回归记录7942通过/43跳过、前端build通过，仍属于合成窗口证据，不能代替最终集成验证。
下载器已在获准的零点后继续断点，安装源仍须另做原生验收；未从本窗口另开下载器。
其余原生验收、真实浏览器缩放及G0/G1依赖仍未完成，本窗口未独立审计全部合成证据。

评测侧本轮仅更新证据记录，没有代码、预算、冻结身份或队列变化；未合入main、未推送。

### RoboTwin第58配置完成（2026-11-12）

place_dual_shoes:hard（2903a88cc9804df0）完成100例，原生成功38次。
11月11日18:16 UTC读回报告确认100段录像46043帧、零执行异常/排除及完整回收；
核对执行身份、逐视频帧数之和、案例与录像路径唯一性通过，未重复解码。原生结果摘要
6d98f2e5a4eebb312c41ca517fd023b75b9f48975cb24380d16a1f1c7f7ac293。
累计5800例完成并读回；完整10000例及官方可比资格仍未完成。

监控确认第59配置place_empty_cup:easy（e714427054574e4f）加载策略，余41项排队。
独立监控在观察窗口保持active；没有重启任务、修改预算、冻结身份或队列。
本轮仅记录新增证据，无代码变化，不重复已有测试；未合入main、未推送。

### RoboTwin第59配置完成及合成进度接续（2026-11-12）

place_empty_cup:easy（e714427054574e4f）完成100例，原生成功94次。
11月11日18:45 UTC读回报告确认100段录像17915帧、零执行异常/排除及完整回收；
核对执行身份、逐视频帧数之和、案例与录像路径唯一性通过，未重复解码。原生结果摘要
3ca9daa1b0b4ee57cb24124e7dc037c877034edfcf631c6c9d7e54dc80571871。
累计5900例完成并读回；完整10000例及官方可比资格仍未完成。18:46 UTC监控确认
第60配置place_empty_cup:hard（83ae28c13b51482d）正在评测，余40项排队。

本轮只读核对合成工作区：HEAD a37e2ea，只有其进度文档处于未提交状态，归属合成
窗口。本窗口没有接管或修改该文件。其最终代码阶段已记录161/346：ManiSkill61/61、
RoboTwin100/100；100项RoboTwin成功轨迹共20689帧均已完成官方LeRobot0.4.4读回。
181个候选中的100成功、51任务失败、8执行异常、22未评估分别保留，不混合统计。
这些是合成窗口的证据，尚未由本窗口完成最终集成审计；RoboCasa55项正在重新预检，
LIBERO130项、真实浏览器缩放及完整依赖链验收仍待完成，不能称G2全部通过。

宿主确认评测服务755035及两项systemd读回监控存活；原生任务、预算、冻结身份和
队列顺序未变。本轮仅更新记录，无产品代码变化，不重复已有测试；未合入main、未推送。

### RoboTwin第60配置及前6000例汇总核对（2026-11-12）

place_empty_cup:hard（83ae28c13b51482d）完成100例，原生成功72次。
11月11日19:31 UTC读回报告确认100段录像27614帧、零执行异常/排除及完整回收；
原生结果摘要2c1d4e956da8e3f6cf763e21695d779e188ee68839d03d0f77d53f995e6b1f3a。

19:33 UTC复用60份已通过原生结果及媒体读回报告进行汇总核对：前50份报告SHA与
既有5000例汇总完全一致；全部报告执行身份一致、每项100例/100录像、完整回收、
零执行异常/排除。6000个案例ID及6000个录像路径全局唯一，逐视频帧数与报告累计
一致，共2238078帧。没有重复解码，也未重新执行原生案例。汇总包含每份报告SHA，
保存于`.local-data/maintenance/native-modules-20261108/g1-robotwin-first-sixty-summary.json`。
此为已完成部分的证据完整性汇总；完整10000例未结束，官方成绩可比资格仍未证明。

监控确认第61配置place_fan:easy（320fcad654f3484f）加载策略，余39项排队。
本轮宿主核对评测服务及两项systemd监控存活，Dojo观察会话91176亦存活；其他基准
仍沿用原队列。资源抽查可用内存40691MiB、磁盘2764GiB，驱动580.178.04未变。
没有改变生产代码、原生任务、预算、冻结身份或队列；仅更新验收记录，不重复已有
CPU回归和前端build。完整依赖链仍待验收，未合入main、未推送。

### RoboTwin第61配置完成（2026-11-12）

place_fan:easy（320fcad654f3484f）完成100例，原生成功66次。
11月11日20:08 UTC读回报告确认100段录像23305帧、零执行异常/排除及完整回收；
核对执行身份、逐视频帧数之和、案例与录像路径唯一性通过，未重复解码。原生结果摘要
82fe85ba6efa9508a6388df71233f8dac16e5aa4ea01af03e045c5edd77d889d。
累计6100例完成并读回；完整10000例及官方可比资格仍未完成。

监控确认第62配置place_fan:hard（c5982001f146413b）加载策略，余38项排队。
独立监控在观察窗口保持active；没有重启任务、修改预算、冻结身份或队列。
本轮仅记录新增证据，无代码变化，不重复已有测试；未合入main、未推送。

### RoboTwin第62配置完成及合成RoboCasa进度接续（2026-11-12）

place_fan:hard（c5982001f146413b）完成100例，原生成功24次。
11月11日21:07 UTC读回报告确认100段录像34537帧、零执行异常/排除及完整回收；
核对执行身份、逐视频帧数之和、案例与录像路径唯一性通过，未重复解码。原生结果摘要
721d97fde324d7b88093987dd08953b65324cd073ab6e47f67b63aa53564a50d。
累计6200例完成并读回；完整10000例及官方可比资格仍未完成。21:08 UTC监控确认
第63配置place_mouse_pad:easy（ba5882f36cec4a66）正在评测，余37项排队。

本轮20:12 UTC只读核对合成worktree：HEAD 9065bd7，未提交进度文档归属合成窗口。
其新代码阶段已提交正式覆盖183/346，新增RoboCasa22项包含全部12项回放及前10项
MimicGen，4498帧完成官方LeRobot0.4.4写入读回。MimicGen沿用锁定原生执行中成功
谓词，不额外要求末态成功；回放仍要求完整源命令及末态成功，两类口径分别保留。
这些是合成窗口的证据，本窗口尚未独立完成最终集成审计；余33项MimicGen及130项
LIBERO、真实浏览器缩放、完整依赖链验收仍待完成。本窗口没有修改合成文件或任务。

独立评测监控在两段观察窗口保持active；短期观察窗口到期后继续观察同一活跃任务，
没有重启任务、修改预算、冻结身份或队列。本轮仅更新记录，无代码变化，不重复已有
测试；未合入main、未推送。

### RoboTwin第63配置完成（2026-11-12）

place_mouse_pad:easy（ba5882f36cec4a66）完成100例，原生成功31次。
11月11日21:47 UTC读回报告确认100段录像32225帧、零执行异常/排除及完整回收；
核对执行身份、逐视频帧数之和、案例与录像路径唯一性通过，未重复解码。原生结果摘要
c0bb24d774f079908919ceb93c60cc50cde91ae6ad1db494a9c7a86ee4d16e91。
累计6300例完成并读回；完整10000例及官方可比资格仍未完成。

监控确认第64配置place_mouse_pad:hard（3671883d09f34ea4）加载策略，余36项排队。
宿主评测服务及两项systemd监控存活，观察窗口内RoboTwin监控保持active；资源抽查
可用内存41386MiB、磁盘2753GiB，驱动580.178.04未变。没有重启任务、修改预算、
冻结身份或队列。本轮仅记录新增证据，无代码变化，不重复已有测试；未合入main、未推送。

### RoboTwin第64配置完成及合成LIBERO批次接续（2026-11-12）

place_mouse_pad:hard（3671883d09f34ea4）完成100例，原生成功33次。
11月11日22:42 UTC读回报告确认100段录像33524帧、零执行异常/排除及完整回收；
核对执行身份、逐视频帧数之和、案例与录像路径唯一性通过，未重复解码。原生结果摘要
3f5194794fea9b1a7835e6f9842d48d23873907f1cf1905b0f2ce5fc3b24fb44。
累计6400例完成并读回；完整10000例及官方可比资格仍未完成。
监控确认第65配置place_object_basket:easy（b19202ab1d1541c6）加载策略，余35项排队。

22:37 UTC只读核对合成worktree：HEAD e2bad30，工作区干净；其新代码正式覆盖
207/346（ManiSkill61、RoboTwin100、RoboCasa46）。RoboCasa已准入46条轨迹共9182帧；
失败父作业与显式重试分别保留，重试只处理原剩余候选，不混入通过数量。LIBERO首32项
已由真实前端预检、冻结和入队，尚无正式通过；其余98项仍在全量范围，不能以首批替代。
这些是合成窗口的证据，本窗口尚未独立完成最终集成审计；RoboCasa余9项、LIBERO130项、
真实浏览器缩放及完整依赖链仍待验收。本窗口没有修改合成工作区、服务或任务。

评测服务、Dojo观察会话及两项systemd监控已确认存活，短期观察窗口结束后继续观察
同一原生任务；没有重启、修改预算、冻结身份或队列。本轮仅记录新增证据，无代码变化，
不重复已有测试；未合入main、未推送。

### RoboTwin第65配置完成（2026-11-12）

place_object_basket:easy（b19202ab1d1541c6）完成100例，原生成功78次。
11月11日23:43 UTC读回报告确认100段录像34281帧、零执行异常/排除及完整回收；
核对执行身份、逐视频帧数之和、案例与录像路径唯一性通过，未重复解码。原生结果摘要
f79f3f991644f1af93f7852db90442d9c2621778d613d328b7ea795004e983ac。
累计6500例完成并读回；完整10000例及官方可比资格仍未完成。

23:44 UTC监控确认第66配置place_object_basket:hard（d87537dce1924809）加载策略，
余34项排队。独立监控在两段观察窗口保持active，继续观察同一原生任务；没有重启、
修改预算、冻结身份或队列。本轮仅记录新增证据，无代码变化，不重复已有测试；
未合入main、未推送。

### 合成RoboCasa全范围及LIBERO正式读回接续（2026-11-12）

00:18 UTC只读查看合成worktree：HEAD 7258e1d，工作区干净。该窗口记录新代码阶段
246/346项正式覆盖：ManiSkill61、RoboTwin100、RoboCasa55、LIBERO30。RoboCasa全部
12项回放与43项MimicGen共10701帧已登记并读回，LIBERO30项共4468帧；历史失败、
新种子方案及重试分别保留，未混入已准入作业的失败统计。本窗口没有独立完成全部
合成证据审计，此处记录其已提交阶段成果，不能替代最终集成验收。

LIBERO首批另有一次资源观察超时导致的worker_error：0候选、0成功，不算任务失败
或通过；合成窗口计划批次收尾后显式恢复剩余预算。其额外55项RoboCasa当前资产身份
刷新扫描尚无结果、仍不计通过。合成窗口已对该扫描实施nice19、ionice idle及I/O门禁，
本窗口没有操作扫描、合成服务或资源配置。LIBERO剩余100项（含34项未规划）、异常
恢复、额外身份扫描、真实浏览器缩放及全分支集成仍未完成。

评测侧继续第66配置place_object_basket:hard（d87537dce1924809）。00:18 UTC有界日志
读取得到第29案例记录，独立监控保持运行；没有新增完成项，因此仍为6500/10000例
已读回，不提前增加计数。同期资源抽查可用内存39681MiB、磁盘2743GiB，GPU0有计算
活动，驱动580.178.04未变。本轮不改变代码、冻结身份、预算和原生队列，不重复测试。
完整依赖链仍待验收，未合入main、未推送。

### 第66配置读回及宿主重启恢复（2026-11-12）

RoboTwin第66配置place_object_basket:hard（d87537dce1924809）在宿主重启前完成：
100例、29次原生成功、100段录像59234帧，零执行异常/排除且回收完成。读回报告
g1-robotwin-readback-d87537dce1924809.json生成于01:39:43 UTC；本轮核对冻结执行、
案例/录像唯一性、帧数之和及完成状态，未重复解码。原生结果SHA256为
b9de3310b1f7ddd989e14ea08eb5f4b6f4b62d6a770dd4cd7dd650ff760c23f0。
累计6600/10000例已完成并读回，仍不代表完整评测或官方成绩可比。

宿主09:44 CST重启，旧服务29及三个读回监控退出。新boot ID为
3c53b3eaefbb4042bf0282803f7c197c；驱动仍为580.178.04。启动恢复服务前通过SQLite
backup保存五个数据库及201项未完成运行清单到维护目录reboot-20261112T0157：
RoboTwin1运行/33排队、LIBERO3排队、RoboDojo162排队、RoboCasa2排队。
服务恢复机制将这些旧尝试标为控制服务中断，不能作为任务自身失败或通过证据。
保留旧尝试和已完成结果，后续从前端逐配置显式重试，维持冻结范围和原墙钟预算。

恢复启动发现systemd环境未继承原LD_LIBRARY_PATH，首次重试在创建运行前被409拒绝；
仅补LD_LIBRARY_PATH仍被启动脚本规范化，因此第二次也被原身份校验拒绝。
确认active_runs=0、无子进程、总运行373条未增加后，使用现有
SIM_PLATFORM_LD_LIBRARY_PATH显式恢复原值/usr/local/cuda-13.0/lib64:。
服务32（sim-platform-g1-server.service，PID24981）六项renderer环境与原冻结记录
逐项相同；没有改资格记录、校验代码、驱动、模型或资产。第67配置的前端重试已提交，
后续以实际入队/原生结果确认恢复，不将请求提交视为恢复完成。合成服务由独立窗口负责。

02:20 UTC恢复审计确认RoboTwin全部34项已通过前端重试：1运行、33排队，已完成66项
保持原运行编号。第67项新run为d72f83b38ae14fc3，已进入evaluating；旧run
1fdeb639f3894666保留中断原因。审计逐项核对新旧execution_binding、任务、模型、seed、
次数、步数、录像模式、执行/stream ID和14400秒预算一致；记录为
reboot-20261112T0157/recovery-audit-20261112T022018.json，前端截图robotwin-restored.png。
只读RoboTwin监控已重新启动（PID40157）；其忽略目录内脚本改为读取当前服务PID，
原脚本另存恢复目录，继续复用已有有效读回报告，不重复解码。LIBERO/RoboDojo/
RoboCasa其余167项仍待恢复，不能将本次34项恢复描述为所有队列已恢复。

02:24 UTC三个LIBERO冻结序列均通过前端恢复排队，原任务范围/初态/次数不变：
π0.5旧616f75beec3a4c24→新32340d9ae6ad4822（604800秒），
OFT旧3664c07e3f854cc5→新7654113b52f74bc2（86400秒），
GR00T旧d1827bbce83f4888→新a88a363235ac4692（86400秒）。分别保存
libero-{pi05,oft,groot}-restored.png。预算输入会跨同一基准详情保留，恢复时逐项显式
核对原值；未把π0.5预算误用到OFT/GR00T。

recovery-audit-20261112T022428.json确认37/201项已恢复（1运行、36排队），并通过
只读数据库查询核对全部恢复项的私有日志/启动/墙钟预算与备份相同；RoboTwin全部100项
冻结case IDs不变，66个已完成run保持原编号和成功结束状态。余RoboDojo162项及
RoboCasa2项仍待显式恢复，其读回监控尚未重启，避免因尚未恢复的旧失败状态立即退出。
当前服务及RoboTwin监控均active；未修改G2工作区/服务，也未删除历史数据。
本单元仅恢复运行和补充证据，无产品代码改动，不重复已有CPU回归/构建；整体目标及
全量原生验收仍进行中，依赖未完成，保留功能分支，未合入main、未推送。

### 恢复后第67配置读回与RoboDojo接续（2026-11-12）

02:43 UTC，RoboTwin第67配置place_object_scale:easy的新尝试d72f83b38ae14fc3
完成100例，74次原生成功、100段录像21466帧、零执行异常/排除且回收完成。
读回报告g1-robotwin-readback-d72f83b38ae14fc3.json通过；本轮核对案例和录像唯一性、
帧数之和及执行身份，未重复解码。原生结果SHA256为
c3d0ff3840842e6dc75f162bf71a59bd8ced807556e730a78736a064e8f7581f。
累计6700/10000例完成并读回；原中断尝试未计入新结果。第68配置place_object_scale:hard
（787ea4e244644b71）已自动进入加载策略，32项仍排队。

同轮从真实前端恢复RoboDojo的align_blocks seed0/1，分别为a2a571dadbd84da6、
3b6da92c9d5842b0；seed2恢复请求在预检中。每项保持86400秒、128MiB日志预算及
原冻结案例，旧中断记录保留。reboot-20261112T0157/recovery-audit-20261112T024345.json
确认39/201项已恢复，全部新旧执行身份和私有预算一致，原66个已完成run仍保持不变。

恢复成本检查发现单项RoboDojo重试会复核整个冻结执行的15365个资产文件和三套检查点，
合计78,592,621,119 bytes；现有批量入口只接受无尝试配置，不能用于重试失败记录。
当前沿用完整校验逐项恢复，不修改冻结身份或将旧安装报告代替当前字节验证。
已观察控制服务打开对应检查点文件；慢预检期间RoboTwin正常完成、自动接续，读回监控
也持续active。完整RoboDojo/RoboCasa队列恢复及原生验收仍待完成，无新增产品代码。

02:49 UTC，align_blocks seed2恢复为646f56fbda8c4046，三seed共150例均排队。
recovery-audit-20261112T024945.json确认40/201项恢复（1已完成、1运行、38排队），
预算/身份及旧66项保护检查通过。真实浏览器记录robodojo-first-three-restored.png和
robotwin-6700-recovered.png；下一项从arrange_largest_number seed0开始，RoboDojo
尚余159项、RoboCasa尚余2项待恢复。本轮有界观察已结束，无遗留观察进程或待完成
前端请求；服务与RoboTwin监控仍active。证据保留用于后续完整验收，未进行数据清理。


### 批量恢复预检与第68配置读回（2026-11-12）

新增显式“重试失败或取消配置”：快照选中的旧尝试，一次全量新预检后再次核对身份、
最新尝试、取消/归档及清理状态，再以单个数据库事务入队。完成、运行、从未开始的配置
均不受影响；旧尝试保留，每项仍从首例重跑并保留执行时完整校验。不改原生流程或冻结
身份文件，不用旧报告跳过资产/检查点校验。RoboDojo单项恢复原需复核约79GB；批量
操作避免对同一冻结执行逐行重复控制面预检。此记录时仅代码就绪，未切换当前服务。

定向后端29项、定向前端25项、前端全套294项通过；构建通过，产物暂存维护目录，
现网dist未覆盖。后端全量8146通过/4失败/3跳过：仓库内basetemp导致not_git用例
向上发现仓库，以及Unix socket路径过长；改为仓库外短路径后，两组36项全部通过。
未把原始全量结果改写为零失败。完整日志、摘要、两档真实浏览器布局截图和清理清单见
[专项验证](validation/validation-native-batch-retry-20261112.json)。浏览器仅验证暂存
前端1280×720/768×900，无水平溢出；真实缩放及新API线上操作尚未验证。可重建测试
fixture已清理，未删除用户数据、权重、缓存或当前正式评测证据。

03:39 UTC第68配置place_object_scale:hard（787ea4e244644b71）完成100例，37成功、
100段录像31239帧、零执行异常/排除且回收完成；读回报告通过，原生结果SHA256
为a182dc7110b69deed6414c974a09f821d038f9e649998fc7b412fb631965d6ee。
累计6800/10000例完成读回，第69配置已运行。03:44恢复审计为43/201项已恢复，
2完成/1运行/40排队/158旧失败；身份、预算、原66已完成运行保护检查通过。
服务32和只读监控仍active；部署须先保留恢复材料，仅暂停本窗口未启动队列，等待
当前原生任务自然结束，再切换服务并通过前端恢复原冻结范围/预算。G2独立工作区
不受此操作影响。完整原生验收和跨分支依赖未完成，暂不合入main，不推送。


批量重试实现已保存为63067ab。03:48–03:50 UTC通过真实前端仅取消40项尚未启动
尝试（RoboTwin31、LIBERO3、RoboDojo6），为服务安全更新留出空闲窗口；当前
第69配置place_object_stand:easy、run29f8b669ba0b4733继续evaluating，未终止。
维护前五个SQLite backup、逐项原预算、取消前后审计和截图位于维护目录
batch-retry-deploy-20261112；逐项确认40项queued→cancelled、唯一running编号不变。
取消是维护操作，不算原生任务失败；没有修改旧结果或删除记录。

原RoboTwin全队列只读监控按其退出条件因取消项结束，新的
sim-platform-g1-maintenance-readback.service（启动PID141336）只监控上述当前运行，
完成后复用既有原生结果/录像完整读回工具；不自动重启服务。服务32、原生子进程仍在。
后续先确认该run完成及服务active_runs=0、无子进程，再保留旧dist并安装暂存新前端，
以原SIM_PLATFORM_LD_LIBRARY_PATH和数据根启动服务33，通过前端批量恢复31项RT、
三个LIBERO序列、162项Dojo和两个RoboCasa序列。实际切换前重新读取状态；若当前任务
异常，先诊断，不能把“等待结束”当作通过。保持原墙钟/启动/日志预算与冻结case IDs；
完成后重启相应只读监控并重新审计所有恢复尝试。此处均为待办，不代表部署已完成。

只读合成窗口进度现为最终LIBERO身份23/130配方、3215帧正式读回，107项尚未计通过；
其8081、GPU1、在途批次和数据均由合成窗口继续负责，本窗口未修改。完整原生验收、
真实浏览器缩放、历史不可恢复删除范围确认及最终主线集成仍未完成，目标保持进行中。


### 服务33批量恢复与RoboCasa路径资格重建（2026-11-12）

第69配置place_object_stand:easy（29f8b669ba0b4733）自然完成100例，85原生成功，
100段录像17394帧完整读回，零执行异常/排除且回收完成。原生结果SHA256
为ef3bab5438a3dd77f916f64005cd88fce2a27c8d273372490dd8df9a85479547。
04:08确认运行/排队均0、服务cgroup仅主进程、当前读回完成，并备份最新platform数据库，
随后停止服务32、部署已验证的新前端、以同数据根及显式LD_LIBRARY_PATH启动服务33。
PID164009、日志robodojo-live-server-33.log；健康、新六个API、实际构建和冻结定义均核对。

通过真实前端显式批量重试：RoboTwin31项（14400秒）；LIBERO π0.5 2600例
新a003d22afe0c4063（604800秒）、OFT200例新c0d8f0b7538a4ca0与GR00T200例
新f3f4ab7095a24ec8（各86400秒）；RoboDojo全部162项（86400秒/128MiB）。
RoboDojo在一次完整资产/三seed检查点核验后原子入队，未逐项复核同一79GB输入。
04:24维护审计确认196个新尝试的身份及私有预算与维护前一致，26份冻结定义和78个
已完成/原在运行尝试保持不变。RoboTwin第70项1f7680ec21a04d0e正常evaluating，
RT与Dojo原有只读结果/录像监控已重新启用；没有重复解码已有有效结果。

RoboCasa pretrain恢复被预检拒绝，未新增运行。定向诊断确认配置、请求摘要及其余
环境字段未变，唯一差异是PATH：旧资格含home下Conda/Node/Codex临时工具路径，
规范启动后只含工程tools与系统路径。保持当前隔离布局和校验，不回写旧资格，也不
恢复外部PATH依赖。04:28通过前端提交新资格e6f7eb48d4e744fd，冻结当前规范PATH、
验证预算3600秒；04:29资源表证明它是唯一等待者，当前RT运行独占计算租约。
这是新的原生观测/模型前向验证排队，不是资格通过；旧两份2500例执行保留失败历史。
资格通过后须从前端用原完整协议范围创建绑定新模型身份的两份执行，不能改旧执行。

04:29重启恢复总审计确认199/201项已有新尝试（3完成、1运行、195排队），原66项
已完成运行不变；余2项RoboCasa按上述新资格流程处理，不报告全部队列恢复完成。
部署/真实前端证据已补入批量重试专项验证。自63067ab后无产品代码变化，不重复CPU
全量测试。仅清理9个重复构建文件1731799字节，保留已校验回退副本、逐文件清单；
未清理在途任务/模型/资产/缓存/旧评测。完整原生验收、G2依赖和最终集成仍未完成，
保留分支，未合入main、未推送。此轮有界等待最终完成了安全部署，不留下自动重启操作。


### 规范PATH资格通过、两份RoboCasa新执行与7000例读回（2026-11-12）

RoboTwin第70配置place_object_stand:hard（1f7680ec21a04d0e）完成100例，52成功、
100段录像29087帧，零执行异常/排除且清理完成；04:58完整读回通过。原生结果SHA256
为1d71216f762830766f03b8a63e85fa4a40ee952d761b09f1386cc6b1c41f8d79。
基于当前执行逐项复核前70项run/case ID、报告SHA和录像路径，复用已完成解码报告，
确认7000例/7000段、2554370帧且全局唯一；未重复解码。汇总为
`g1-robotwin-first-seventy-summary.json`，非完整10000例，也不授予官方成绩可比资格。
第71配置place_phone_stand:easy、65a6388b845948ed已进入原生评测。

RoboCasa新资格e6f7eb48d4e744fd于04:59完成，当前规范工程PATH下真实三相机/16维
状态采集及有限50×12动作前向通过；证据文件摘要与注册READY独立核对。
原始forward报告按设计仍为model_ready=false，只有完整registry资格授予READY；首轮
独立审计误以为原始报告应为true，查源码后修正审计断言，未改报告或产品判定。
该资格仍为native_control_verified=false，不等于原生完整闭环或官方成绩通过。

通过真实前端分别选择原完整协议、预检、冻结并提交新执行：

- pretrain：原方案pp-ac0a1490df614443b311286aaf0dfcd5，
  新执行rcs-83bacca9f9c64f4fbfc40f4fa85a53b3，run97bf48f468034fd8。
- target迁移：原方案pp-eccf9c9566c448919518a7cbd727a648，
  新执行rcs-a89826bc97564fd4ad3ca72f736d82a9，run64929989d0f049f7。

每项均50任务×50次、2500例、seed7、604800秒/8MiB日志。逐字段对照旧冻结定义仅有
执行ID/时间/名称、stream ID、模型资格ID/绑定路径/资格摘要和派生preflight摘要变化；
任务顺序、case IDs、原生身份、代码/资产身份、步数和完整私有预算全部保持不变。
两份旧执行及中断记录保留。target仍是预训练checkpoint迁移，不能作为目标域微调成绩。

05:27完整恢复审计通过：原201项中199项沿用原执行重试、2项由新资格执行覆盖，
当前4完成/1运行/196排队；70项完成RT的原编号/读回摘要不变。新脚本首轮误从公开API
读取已省略的preflight字段，随后改为只读冻结数据库核验绑定，比较条件未放宽。
五序列只读监控已用新RC执行ID启动（unit sim-platform-g1-sequences-readback，
PID256218），首轮确认五序列均queued；RT/Dojo监控仍active。其原脚本和替换摘要保留。

本单元无产品代码变化，未重复CPU全量回归。仅清理已部署且与现网逐字节相同的9个
暂存构建文件1732257字节，保留现网、旧构建回退、截图及清单；资格输入、在途正式
评测数据/环境/资产/缓存不清理。详见
[规范环境资格与恢复验收](validation/validation-robocasa-normalized-requalification-20261112.json)。
全部原生完整结果、真实缩放、G2验收及最终主线集成仍未完成，保持goal进行中。

## 2026-11-12：独立Chrome原生缩放补验

宿主已有Chrome 157.0.8103.78；使用本轮独立临时profile、headless浏览器引擎和软件
渲染，访问当前8080真实构建。首个标量偏好试验未生效，未计通过；对照Chromium
ZoomLevelPrefs实现改为partition字典后，1280窗口在150%下为853 CSS像素、DPR=1.5，
在200%下为640 CSS像素、DPR=2。没有CSS缩放、设备模拟或pinch缩放。

六个基准各覆盖1280×900的100%/150%/200%与768×900的125%，共24组；各组页面无
横向溢出、可见操作按钮无几何重叠。另保存12张详情截图，以及150%下暂停只读GET
的加载提示和不存在执行的实际404提示；释放拦截后关闭测试浏览器，没有提交任务。
抽查10张截图，覆盖六基准详情、运行/排队/完成、官方/自定义标记与长文本，未见重叠。
这不等同所有状态/缩放组合穷举，也不代替原生执行失败验收或G2页面验证。

截图、脚本、结果和逐文件清单位于`browser-zoom-20261112/`维护目录；确认全部测试
Chrome退出及lsof无引用后清理11个专属profile、64,120,671字节。未触及用户profile、
正式数据和任何GPU任务。服务33与三个只读监控保持active。RoboTwin第71项
place_phone_stand:easy为57/100成功、零执行异常，100录像23,988帧完整读回；报告
SHA256为af56a61e5f1af45d23dea8f41826f4099a0fb573198b12f1f1fb06f3795bba2d。
第72项仍在评测。本轮未改产品代码，不重复CPU回归或build；原生完整验收、G2依赖、
历史永久删除范围确认和最终主线集成仍待完成。

## 2026-11-12：隔离的G1/G2集成候选检查

共同基点bd3fa41；G1 e46c346与G2 32cc429合并树无冲突，建立独立临时worktree
`/tmp/sp-native-integration-20261112`、detached候选32e0128。该提交只用于验证，不是
正式合入，也不改写两个开发分支。夹具修正后候选为ef57c89，保留干净源码供比对。
两个正式服务和原生队列保持运行。

初次使用G1控制环境收集测试缺PyYAML而失败；合成分支已在local.in/lock声明PyYAML
和PyArrow，改用既有G2控制环境且确认实际导入来自候选目录。前端离线npm缓存缺
yallist 3.1.1，保留失败日志，改为锁文件一致的独立已安装依赖副本，未联网下载。

后端全量7995通过、2失败、51跳过、2警告，453.42秒。两处失败为测试夹具假设：
工作区固定`.venv`路径不存在，以及systemd父进程FD不可读。测试改用sys.executable
和不持有端口的本任务子进程；保留所有产品权限检查。相关两模块19通过，原G1环境
额外两项通过。显式指定既有独立LeRobot环境后，相关两模块27通过，补齐6项先前
跳过。按同一测试ID取最新结果为8003通过/45跳过；不得称原全量零失败或将跳过记通过。
前端323项通过，production build通过，仅既有chunk大小提示。

测试均独立数据根、CUDA不可见、CPU限额及低优先级。全部退出后保存逐文件清单，
核对依赖保留副本摘要并清理测试数据、依赖副本与构建输出；日志、JUnit、补丁及
候选源码保留供最终集成比较。测试修正不改变原生执行身份，不重新启动正式任务。
主线仍须等待完整原生验收和G2依赖；最终部署前需按合并锁文件同步控制环境，
不能热改当前冻结运行的环境。具体范围、缺失夹具和证据摘要见本轮集成候选记录。

## 2026-11-12：RoboTwin评测物体与背景内容身份缺口

交叉审查G2资产修复时确认，G1的`robotwin_execution/native.py:_asset_evidence`
重新读取aloha机器人字节，但objects/background_texture仅绑定归档完成凭据和revision。
独立临时夹具分别修改物体和背景文件，保持大小与mtime不变，资产身份均未变化。
这是当前内容失效规则的缺口；没有证据表明共享实际资产已经改变，也不把已有录像
读回作废或删除，但当前长测不能证明该校验完整，不能据此直接完成最终验收。

复现未启动模拟器、未修改共享资产；逐文件清单保存在
`.local-data/maintenance/native-modules-20261108/g1-robotwin-object-asset-gap-20261112.json`，
临时夹具已删除。修复须在隔离候选实现，覆盖物体、背景及可选纹理的实际字节和
运行期间变化；优先复用G2已验证的资产解析与库存逻辑，避免每配置重复全量读取。
同时检查新增模块的执行身份覆盖、批次预检预算和原生回调异常传播。

正式工作区当前有冻结长测，暂不修改其native/probe/reference及其他身份依赖文件。
隔离修复通过后再安排安全部署、新资格、新冻结计划和受影响组合重新验证；不就地
改写旧冻结身份或将旧计划改标为新校验通过。其他基准队列继续保留，最终集成仍未完成。

## 2026-11-12：RoboTwin资产修复独立实现与验证

修复提交`2ded292cf4463619856aa7b0f4fe9c36b3164e35`，分支
`codex/robotwin-asset-identity`，工作区`/tmp/sp-native-integration-20261112`。
它从临时集成候选ef57c89派生，依赖G2 32cc429中的已验证资产解析模块；正式集成时
只能在规范依赖链上移植本修复提交，不能把包含临时组合树的整条分支快进main。
本窗口正式源码和服务未切换，不改变在途冻结身份。

完整字节身份覆盖机器人、物体、对应条件背景及可选纹理；直接复用现有解析器，
未修改其源码或生成逻辑。新增评测wrapper和两个解析模块均进入执行身份。
同批次每条件读取一次，批次结束检查完整快照；每次新请求重新读取字节。
资格采集、原生prepare_case/trial_end及评测返回均检查快照，包含ctime，防止
修改后还原。即使上游忽略回调异常也不能发布为通过；原生任务/种子/动作/统计规则不变。

首次命令误写一个测试文件名，零测试执行，保留日志。随后134通过/1旧资格夹具缺资产
失败；补真实小型资产夹具后，RoboTwin相关445通过/5可选原生夹具跳过（24.63秒）。
再调整资产快照捕获顺序并添加读中修改后还原测试，相关73通过（0.97秒）；按相同
测试ID取最新结果为446通过/5跳过，不把fixture或跳过计为真实闭环。

使用既有RoboTwin独立环境只读预检100配置：clean 9,451文件/5,415,988,004字节，
randomized 20,451文件/16,441,445,084字节，身份及新增源码摘要覆盖核验通过。
CPUQuota100%、Nice19、idle IO下约25秒（CPU24.334秒），满足现有120秒预算；
这只说明本次缓存/存储状态下的耗时，不保证冷盘速度。没有启动GPU仿真、改变驱动、
修改正式计划或共享资产。官方包两条既有缺失引用仍按缺失身份记录，未修补。

各测试/预检退出且lsof无引用后，保存清单并清理10,626条测试目录项、70,269,490
普通文件字节；证据与源码保留，未删除正式数据/资产。详细验收记录随修复提交保存：
`docs/validation/validation-robotwin-evaluation-assets-20261112.json`；本机证据在
`.local-data/maintenance/native-modules-20261108/robotwin-asset-fix-20261112/`。
尚需安全部署、新资格、前端新冻结计划、真实冒烟及受影响完整回归；不得称本修复
已部署或用旧长测冒充新资产身份验收。全目标及最终主线集成继续进行。

## 2026-11-12：结束RoboTwin旧身份排队，保留在途与证据

新资产校验需要新冻结身份，旧队列继续运行不能满足该项最终验收。通过既有单配置
取消接口，从队尾向前撤销旧身份尚未开始的配置；不删除记录、计划、结果或录像。
原计划取消26项，实际完成25项：第74项自然结束后，调度器启动了press_stapler:easy
（bcaf69302e9a4e6d）。脚本发现最后一项已从queued转为running便退出，没有取消它。
当前旧执行74成功、1运行、25取消、0排队；不把这些操作性取消计为任务失败。

第74项place_shoe:hard（3c1210ba0c954ded）49/100成功、零执行异常/排除，完整读回
100录像34,380帧；当前API案例ID、结果摘要及清理状态均与读回报告一致。
其他六份执行只读核对仍是原预算排队：LIBERO共3000、RoboCasa共5000、RoboDojo
162项/6300例。正式服务未重启，未向这些执行发送取消、重试或修改请求。

旧读回监视器遇取消记录后按原逻辑退出并被systemd回收。保存旧脚本，调整仅维护
监视器的终止条件为无queued/running，重新创建同名只读单元，继续核验最后在途配置；
最初尝试restart遇unit已回收，未影响正式服务。后续使用新身份从前端创建完整方案，
不原地改写旧计划。范围及逐配置清单见[身份切换记录](validation/validation-robotwin-identity-transition-20261112.json)。

## 2026-11-12：锁定RoboTwin原生脚本控制流补验

隔离修复分支新增测试提交599acf2，产品代码仍为2ded292。可通过明确的只读
`SIM_PLATFORM_ROBOTWIN_SOURCE`指定本机锁定源码，继续校验脚本SHA；明确指定却
缺失的路径报失败，不跳过。17项补验通过（0.19秒），包含之前缺源码而跳过的5项。
新增用未改写的上游eval_remote_policy验证：上游忽略trial_end异常后仍返回成功，
平台最后的资产检查必须在环境清理后拒绝发布结果。模拟器/策略是明确的CPU替身，
不作为真实环境或checkpoint通过。按同测试ID汇总此前相关测试为452通过、零跳过，
不声称重新运行了整个平台全量回归。

退出且无引用后清理306个测试目录项、13,658普通文件字节，保留证据和原生源码。
详细记录在599acf2中的`docs/validation/validation-robotwin-assets-locked-replay-20261112.json`。
正式服务、原生任务及环境未变；安全部署、新身份资格/前端全量原生回归仍待完成。

## 2026-11-12：旧RoboTwin最后配置完成，LIBERO正常接续

press_stapler:easy（bcaf69302e9a4e6d）自然完成100例，76成功，零执行异常/排除，
100录像16,399帧完整读回。进程448961已退出，旧读回监视器在全部流terminal后正常
退出。当前旧执行75成功、25取消、无活动或排队；没有删除记录，也没有补记未执行案例。

复用既有完整解码，重新核对当前API案例/原生结果摘要及读回报告SHA，确认7,500个
唯一案例与7,500录像文件仍存在；75配置累计2,680,273帧、零执行异常/排除。
汇总明确full_execution_completed=false、new_asset_guard_acceptance=false；不能
把这批旧身份结果充作资产修复后的完整验收。

正式服务PID164009未变，调度器自动启动LIBERO π0.5执行lbr-63d2b67549b64f5fb5a264486f162630
（a003d22afe0c4063，原2600例预算）；策略482219、原生环境485204实际存活，阶段evaluating。
现有接口仅支持容量1/2配置，没有无损暂停派发入口；继续现有队列，不抢占控制面锁或
直接重启承载任务的服务。安全部署资产修复及新前端完整方案仍待安排。
详见[旧队列收尾记录](validation/validation-robotwin-original-queue-drained-20261112.json)。

## 2026-11-12：后续控制环境离线安装材料准备

在不改动当前`.venv`或正式任务的前提下，对组合候选local.lock执行uv离线dry-run。
初次因主工程缓存缺少Python3.10的PyArrow24.0.0失败；只读复用合成工作区已下载的
官方PyPI缓存，在本工程保存独立文件副本，不创建跨环境链接、不联网。
原有PyYAML缓存HTTP元数据和wheel链接与来源不同，首次/第二次复制按冲突停止；
保留失败说明，最终复用并逐文件核对原有归档，未覆盖其链接或三份既有元数据。

最终离线解析49包通过，仅计划补装PyArrow24.0.0和PyYAML6.0.2；781个文件与来源
摘要相同，另3份既有缓存元数据保持原样。当前环境前后均47包，pyvenv.cfg及锁摘要
一致，**没有实际安装或部署**。真实安装、导入及身份重验仍须在安全维护窗口完成。
复制中产生的24文件/2,607,710字节PyYAML重复归档，经保留副本SHA一致且宿主无
打开引用后清理；安装材料保留。当前LIBERO继续执行，观察已进入第11个任务目录，
尚无完整结果。详见[离线预检记录](validation/validation-control-offline-preflight-20261112.json)。

## 2026-11-12：LIBERO 长测 GPU 可见性审计

长测持续推进期间，宿主进程查询确认 π0.5 策略 PID482219 在 GPU0/GPU1 分别占用
8640/8632MiB 显存。服务与策略启动环境均未设置 CUDA_VISIBLE_DEVICES。锁定的
OpenPI `restore_params` 默认以全部 `jax.devices()` 构造复制式参数分片；平台的
`jax.default_device` 选择首个推理设备，并不限制上游显式创建的设备网格。
已核对源码 revision 及文件 SHA 与安装规格一致，没有修改官方加载器。

因此“评测 GPU0、合成 GPU1”是分工意图，不能作为本次实际 GPU 隔离已通过的证据。
双卡分配本身不证明动作错误、评测失败或合成失败。当前任务继续运行，不取消或
重启，也不改写旧身份；下一安全维护窗口须为 G1 服务显式限制分配的物理 GPU/UUID，
并在重新资格验证及新执行中检查实际进程设备占用，按正常流程重验受影响身份。
设备限制尚未部署或验证。详见[GPU 可见性记录](validation/validation-libero-gpu-visibility-20261112.json)。

## 2026-11-12：LIBERO 在途数值警告保留

15:20 UTC 后抽查运行 a003d22afe0c4063 的原生日志，发现两条 MuJoCo QACC 数值
不稳定警告（DOF9，仿真时间0.5480/0.5260）；当前日志快照没有 Python traceback
标题，任务仍在运行。共享日志未标记对应环境 lane/case，不能凭目录计数猜测归属。
这些警告不能直接等同于 Python 执行异常，也不能忽略后声称本次运行没有仿真警告。

完整结果发布后须重新检查最终日志，分别报告原生案例统计、执行异常和数值警告；
不自行改写原生成功/失败计数。当前没有中断任务或修改代码，尚未完成验收。
日志行号、文本及读取快照摘要见[数值警告记录](validation/validation-libero-numerical-warnings-20261112.json)。

## 2026-11-13：π0.5 LIBERO 2600 例执行与完整读回

11月12日16:22 UTC，前端创建的执行 lbr-63d2b67549b64f5fb5a264486f162630 / 尝试
a003d22afe0c4063 完成，原生与策略返回码均0，两个进程退出且清理完成。预算130任务
×20次全部发布，原生成功1345例、任务失败1255例、执行异常0次。按套件保留统计：

| 套件 | 成功 / 案例 | 原生成功率 |
| --- | --- | --- |
| LIBERO-10 | 182 / 200 | 91.0% |
| Spatial | 198 / 200 | 99.0% |
| Object | 200 / 200 | 100.0% |
| Goal | 195 / 200 | 97.5% |
| LIBERO-90 | 570 / 1800 | 31.7% |

既有只读监视器完成2600段录像的完整解码，共1,280,780帧，均128×128；原生结果
重新收集、案例ID、录像唯一关联、步数加首帧及媒体清单一致。最终审计复用该解码，
另核对当前API、结果/报告摘要与审计源码身份，没有重复运行模型或评测。

最终日志有25条MuJoCo数值不稳定警告、无Python traceback标题；保留全部警告行号
与文本，不能把执行异常计数0描述成无仿真警告，也不能猜测共享日志未标明的案例归属。
这是锁定基准130×20协议，不是OpenVLA四套件40×50方案；未建立同配置官方成绩可比性。
策略双GPU占用仍按上一节记录待安全维护与新验证，当前结果不作为单GPU隔离验收。

真实浏览器已显示配置完成1/1、案例2600/2600、各套件统计和案例录像控件；外部解码
审计没有回写不可变平台结果，因此页面仍如实提示该结果未登记完整解码验证。
完整记录见[本次读回验收](validation/validation-libero-pi05-full-readback-20261113.json)。
当前有效结果、录像、日志与读回报告继续保留，本轮没有可淘汰的大型临时副本。

调度器自动接续OFT的200例执行 lbr-28105c2464464e4a897573570327d1f0 / c0d8f0b7538a4ca0，
已观察到策略984719及原生985263存活。GR00T、RoboCasa、RoboDojo和新资产身份的
RoboTwin完整验收仍待完成，整个模块尚未验收，暂不合入main或清理在用分支。

## 2026-11-13：OFT / GR00T 完整执行失败与监测恢复

后续API与日志确认，两项200例LIBERO执行都在发布案例前失败，各记1次执行异常、
0个已完成案例，原生进程经监督器清理。OFT的策略进程在等待下一条RPC时超时；
当时GPU0占用24081/24564MiB是资源压力线索，尚不能证明初始化停滞由OOM引起。
GR00T则在首次动作请求中明确报CUDA out of memory；CUDA异步报错不能精确定位
分配失败指令。两项均未验收通过，失败尝试、配置、日志和结果继续保留。

只读检查本地safetensors头部：保存张量按BF16估算，OFT约14.36GiB、GR00T约6.44GiB。
这不是实测峰值，也不含激活、渲染上下文及分配器保留内存。下一次安全空闲窗口需
测量模型与原生20环境的实际占用，并在OFT再次停滞时获取子进程栈；不直接缩小并行
数、降低精度、改相机或放宽超时以换取通过。当前RoboDojo已进入align_blocks/seed0，
策略992241与原生992906存活，未重启平台或追加竞争GPU的诊断任务。

原只读序列监测器遇任一失败即退出，导致两个仍排队的RoboCasa执行失去后续读回。
已保存原脚本并仅修正维护脚本：全部受监测流终态后才退出；失败状态继续记录。
低优先级监测服务恢复，首轮真实API检查通过，复用既有π0.5解码报告，未重跑视频
解码或修改任何评测记录。工程产品源码与在途执行身份保持不变。

详见[失败证据与后续诊断范围](validation/validation-libero-initialization-failures-20261113.json)。
分支仍依赖尚未完成的完整验收，暂不合入main；本轮没有永久删除任何运行产物。

同一缺陷也存在于RoboDojo只读监测器：任一流失败会让其余流失去自动读回。
确认旧监测器无解码子进程后，保存原脚本并修正终态判断，仅重启该监测服务。
新进程1000956首轮API检查显示1项运行、161项排队；原生与策略进程未重启。
align_blocks/seed0的日志随后记录前20例共0成功、20任务失败、0不稳定案例及三路
录像，仍属50例配置的中间状态，不能据此宣称完整结果已发布或读回已通过。
维护脚本摘要和验证范围见[监测接续记录](validation/validation-robodojo-monitor-continuation-20261113.json)。

## 2026-11-13：RoboDojo 首项完整配置结果与三相机读回

align_blocks/seed0 的尝试 df6033fcf2a4418f 完成原生50例：成功0、任务失败50、
执行异常0，原生返回码0。常驻策略服务随后由监督器清理，记录返回码-15；不将其
描述为策略自行返回0。只读监测器完整解码150段三相机录像，共19,611帧，均640×480，
逐案例布局、结果、三路帧数和媒体摘要一致。该结论仅覆盖1/162配置、50/6300例。

真实浏览器显示上述进度和失败统计，案例1的头部、左腕、右腕视频都实际播放至
1.64秒终点，无媒体错误。页面仍正确提示尚未登记完整解码，外部读回不会改写封存
结果。抽查首帧与末帧有真实场景和机械臂运动；紫红方块与官方资产caption一致，
不能据此改材质或相机。0/50策略效果如实保留，未建立官方发布成绩可比性。

后续seed1尝试78dd78ef3aa949e9已取得独占租约，仍显示排队；只读检查确认服务正在
读取固定checkpoint进行预检，并非据排队状态推断停滞。每项复查整个冻结计划的资产
与三个checkpoint存在交接开销，后续须继续评估复用摘要的安全边界；当前未热改在途
代码或跳过完整性检查。结果与图像抽查范围见[首项完整配置记录](validation/validation-robodojo-first-full-configuration-20261113.json)。

### RoboDojo 摘要复用候选（尚未部署）

为减少上述重复读盘，在独立工作区 `/tmp/sp-robodojo-artifact-verification-20261113`
从09dd1f0派生 `codex/robodojo-artifact-verification`，提交0e7adc0。仅缓存当前进程已
读取的文件摘要，键包含路径、设备、inode、mode、大小、mtime、ctime及Git/LFS模式；
每次仍检查路径、setup锁、官方清单、安装报告及期望摘要，命中后再核对文件身份。
25项定向测试通过，覆盖同大小修改并恢复mtime、缓存读取期间变更、软链接替换、
清单/报告篡改及Git blob模式。两轮临时fixture共165文件、27027字节，在无运行引用
且保存清单后清理。证据位于维护目录 `robodojo-artifact-cache-20261113/`。

候选未合入当前运行分支或main；实现身份变化后须新预检、新计划与原生验收，真实
完整资产时序及集成回归仍待验证。seed1已按原代码进入原生评测，没有热换输入身份。

## 2026-11-13：空闲维护窗口与资产修复集成

RoboDojo align_blocks 的 seed1 也已自然完成50例：0成功、50任务失败、0执行异常；
150段三相机视频共19,605帧完成读回。合计仅2/162配置、100/6300例，不能宣称全量通过。
为修复显存与资产身份问题，已通过现有取消接口撤回162个尚未执行的G1尝试：
RoboDojo160项、RoboCasa两项。原计划、wall/log预算、结果与录像全部保留，没有删除。
最后一个预检退出后，确认active=0、waiting=0且服务无子进程，保存配置并停止G1服务。

独立候选的122项定向测试通过，RoboDojo缓存提交58af5a2与RoboTwin资产绑定提交
58a717f已进入当前评测分支。共享资产解析器复用G2的固定提交字节；没有合入临时
混合分支历史。控制环境仅从本地缓存安装PyYAML6.0.2，47个既有包版本不变，无环境
间软/硬链接。真实RoboDojo清单15,426文件、78,592,621,119字节冷/热校验摘要一致，
实测443.62秒与16.79秒；这是当时低优先级I/O观测，不是固定性能保证或原生验收。

当前继续诊断GPU0上的模型/渲染峰值，随后完成代码检查与统一回归，再通过前端
创建新身份的正式计划。旧取消计划不能直接视为已完成预算。完整G1仍未验收，
不合入main、不推送、不删除在用分支。详见[维护与恢复范围](validation/validation-evaluation-maintenance-window-20261113.json)。

### LIBERO 单GPU资源诊断

GPU0空闲时分别加载真实权重并执行两次同seed前向，两模型均完成且输出逐元素相同。
GR00T首次前向后nvidia-smi为6650MiB，OFT为16124MiB；这只证明模型单独运行。
随后用未修改的锁定metric.py执行任务0、20个环境、原生reset/初态/warmup和一个
零动作计分步，GPU0观测18797MiB，退出后回到19MiB。模型与环境占用之和超过
单张24GiB显卡容量；清空Torch缓存释放量不足，下一次前向又重新占用。

原GR00T失败确有OOM；OFT仍只能将资源不足列为有力线索，没有补报不存在的进程栈。
诊断没有改权重精度、并行数、相机或原生评测规则，也不是正式模型评测成绩。
默认20环境的OFT/GR00T完整验收仍待独立的策略/渲染GPU容量；先继续其他可执行组合。
两个模型诊断进程及20环境服务全部退出，GPU0已释放。
详见[实测记录与限制](validation/validation-libero-memory-diagnosis-20261113.json)。

离线依赖安装后的根工作区再执行相同122项资产/协议定向测试：全部通过，2.07秒。
候选测试的638个临时文件与73个链接已按清单清理，回收876789字节；来源、JUnit、
日志、清理账本保留。当前启动资产修复后的统一平台回归，结果尚待完成。

### 维护后平台回归

宿主完整回归为8167通过、1失败、3跳过、3依赖弃用警告（404.74秒）。唯一失败是
路径身份测试的旧资产替身未接受新增asset_snapshot关键字；修正测试签名后，相关
3项全通过，生产代码没有再次改变。两项ManiSkill源码测试受既有全套测试环境变量
泄漏而跳过，单独运行均通过；控制环境无Torch导致的LIBERO模块跳过，在独立LIBERO
环境补测两项全通过。按测试ID取最新结果为8172项通过，原始失败/跳过记录保留。
首轮受限沙箱线程等待已中断，不计通过。详见[回归与补验范围](validation/validation-evaluation-maintenance-regression-20261113.json)。

服务尚待以GPU0可见性恢复；正式计划、原生闭环和全量评测没有被这些测试代替。

### GPU0服务恢复与前端重新提交

G1服务以CUDA_VISIBLE_DEVICES=0、MUJOCO_EGL_DEVICE_ID=0恢复，PID1059556；
原数据库保持不变。通过真实浏览器重新验证RoboCasa f3fc4d7ad3734750与RoboTwin
6411836ad19b492a，均READY，仅表示真实观测与前向通过。前端创建了新RoboCasa
pretrain/target各2500例、RoboTwin10000例和RoboDojo6300例四份完整方案。

其中RoboCasa pretrain已冻结并按原604800秒/8MiB预算从前端提交：执行
rcs-58db02fbe4754c6b87e10e66b03ccd86，尝试515a3878ed5c48ee，目前原生评测中。
实际嵌套策略进程1066835只在GPU0分配8600MiB；该采样不是整段峰值，也不是全量
完成证据。外层1066762是原生worker，不能将它误作策略PID采样。复用既有读回器，
独立只读监测服务每300秒检查此执行，终态后审计结果、案例与录像。其他三份新方案
尚未创建/提交执行，不能把已保存计划算成已运行。详见[前端接续记录](validation/validation-evaluation-maintenance-frontend-20261113.json)。

本轮完整回归的61742个临时文件已保存逐文件清单，低优先级清理仍在进行；未宣称
已经全部回收。正式结果、权重、资产、安装缓存及失败复现记录均保留。

后续轮询确认上述清理已因fixture硬链接ctime联动安全退出，原会话85396返回1。
已保存原清单/账本及停止位置；独立低优先级服务sim-platform-g1-fixture-cleanup-resume
按每轮每inode仅一条路径的新清单继续。剩余字节/设备/inode/mtime均与原记录复核，
未放宽生产清理工具，未宣称恢复清理已结束。实际清理状态以后续服务与完成报告为准。

### 维护回归临时产物清理完成

复核发现恢复清理已删除全部普通文件，但在测试专门创建的FIFO处停止；没有删除
正式运行数据。核对8个FIFO对应的测试源码、lstat及无打开引用后，另存逐项清单与
意图/完成日志并移除，随后删除空目录。三个补验临时目录也已按清单处理。
最终4个目录均不存在，共删除61771条普通文件路径，路径大小合计843159010字节；
硬链接分别计数，不将此数冒称物理磁盘回收量。原始两次中断日志、JUnit、源码、
删除清单及故障诊断保留。最终清理服务inactive/Result=success。
详见[最终清理审计](validation/validation-evaluation-fixture-cleanup-20261113.json)。

本次没有改生产代码或执行身份，不重复运行完整回归；原生完整验收仍在进行，
不能将清理收尾视为G1验收通过或据此合入main。

### 新身份完整执行继续入队

通过前端冻结并提交RoboTwin新执行rws-1e7929a553e3463894c0e930808c9041：
100配置×100例，共10000例；逐条核对数据库预算均为14400秒/8MiB，全部排队。
RoboCasa target新执行rcs-1168de20e528449bb8da7ead7fe8e05f也已从前端提交，
尝试7ad2602a997449a2，2500例、604800秒/8MiB，排队等待当前pretrain执行。
两项分别启动独立只读读回监测，复用已验结果/录像审计器；队列不表示原生验收通过。

RoboTwin首次完整预检与RoboCasa资产读取并行时，在哈希阶段触发120秒上限；
失败截图与日志保留。等待其他预检完成后，使用相同代码/资产/配置/120秒上限独立
重试通过，随后冻结与入队也通过。这与I/O竞争或缓存影响一致，不能证明唯一原因。
未跳过校验或修改超时规则。RoboCasa慢预检期间健康/运行状态查询分别约12/28毫秒，
仅为读取响应观测，没有把未执行的停止操作计为通过。

RoboDojo完整6300例方案已打开并开始安装核验，尚未创建新执行；浏览器待续页面保留。
生产代码和冻结身份未变，完整评测仍未完成；保持当前功能分支，不合入main或推送。
详见[新完整执行与预算证据](validation/validation-evaluation-full-queue-followup-20261113.json)。

### RoboDojo维护后完整任务入队

RoboDojo完整安装预检通过后，经真实前端冻结新执行
rdj-eccba66f3d8c4099aff7773cbabc30a8，并提交54配置×3seed，共162项/6300例。
逐条核对全部新尝试的预算为86400秒/128MiB、seed与检查点一一对应；当前全部排队，
未把安装核验或入队视为原生通过。独立只读监测服务已运行，沿用逐配置结果、案例ID
与三相机录像读回器；旧执行和证据保留。

真实浏览器检查确认800×900的RoboDojo排队页可读，document client/scroll width
均785，没有横向溢出；该截图不覆盖其他缩放/状态。最初读取了另一标签页尺寸，
随后按实际DOM与截图纠正。恢复默认设置后关闭临时尺寸页面，重开同一已保存执行，
实际1280×720、client/scroll width均1265；没有再次提交任务。
详见[完整队列与绑定核验](validation/validation-robodojo-maintenance-queue-20261113.json)。

当前四份维护后完整方案均已提交：RoboCasa pretrain2500在运行，RoboTwin10000、
RoboCasa target2500和RoboDojo6300排队；均保留正式结果读回监测。后续仍需等待
真实结果并解决剩余原生等价/资源验收缺口，不能合入main或宣称阶段完成。

### RoboCasa首个完整任务的提前读回

维护后pretrain执行515a3878ed5c48ee已完成首个任务CloseBlenderLid的50例并进入
CloseFridge。仅对已关闭的首任务文件作低优先级只读审计：50份初态摘要匹配，
原生stats为3成功/47任务失败（0.06），50段256×256录像完整解码，共22160帧。
精确52文件lsof查无打开引用，审计前后指纹与SHA一致；没有修改原生结果或删除数据。
这不是整段2500例完成、进程清理或官方等价证明，最终封存结果仍须完整读回。
详见[首任务抽段证据](validation/validation-robocasa-first-full-task-20261113.json)。

同时禁用GPU检查独立官方策略工厂模块导入，退出1：training侧经groot_openpi_dataset
依赖robocasa包，而隔离policy环境没有该包。未安装新依赖或改动运行环境；既有6次
同实例推理图对照仍只按原范围使用，不提升为独立工厂加载通过。此次没有生产代码
变更或重复全量平台回归，当前完整原生队列与只读监测继续。

### 修复整套回归中的runtime root测试泄漏

用“matrix暂停恢复测试→ManiSkill原始flatten映射测试”两项顺序复现为1通过/1跳过。
原因是验证CLI在pytest进程内修改SIM_PLATFORM_RUNTIME_ROOT，测试结束后临时目录
仍留在环境中，后续源码检查误判未安装。仅在调用这些CLI的测试/fixture中让
monkeypatch追踪并恢复该变量；没有修改生成/评测生产代码，也没有改变已有冻结身份。

按LIBERO验证→matrix→单项验证→双臂源码测试顺序运行4个模块，93通过、0失败、
0跳过；pytest.main前后变量均为未设置。此前完整回归记录保留，未伪称重跑整套。
三个临时目录已确认无打开引用后按清单移除，共166普通文件、82链接、147586路径
字节，JUnit及清理账本保留。详见[复现、修复与隔离证据](validation/validation-test-runtime-root-isolation-20261113.json)。
完整原生队列继续运行，main合入仍等待全阶段验收；本次不触碰其他工作区。

### 当前代码完整平台回归与临时数据收尾

在3093cbc上重新执行完整平台回归，实际8170通过、0失败、1模块收集跳过、3项
依赖弃用警告，661.24秒。此前由runtime root泄漏跳过的两项ManiSkill源码测试，
这次在完整运行中实际通过。唯一剩余跳过为控制环境没有Torch的LIBERO原始metric
模块；已核对448494d以来该测试、local_platform和scripts无变化，复用独立LIBERO
环境两项补验，不重新执行。该补验使用合成vector环境/策略，不是原生物理或官方成绩。

完整运行过程出现较长磁盘等待，已核对进程仍活动且正在读取本机LIBERO示范文件；
没有因暂时无输出而重启、缩减测试或热改运行环境。正式RoboCasa评测与四组只读
监测保持运行；整套平台回归不能代替原生完整队列及剩余等价/资源验收。

测试退出后检查无打开引用，沿用逐文件SHA/stat保护清理临时根
`/tmp/g1-final-platform-20261113`：61742条普通文件路径、2424个链接、8个测试FIFO，
目录已移除。普通路径大小合计842432615字节，硬链接按路径计数，不冒充物理回收量。
分两轮每inode仅删除一条路径，避免硬链接ctime联动；JUnit、日志、清单、账本和
链接目标保留。正式运行数据、安装缓存、权重和资产未删除。
详见[当前完整平台回归及清理](validation/validation-evaluation-final-platform-regression-20261113.json)。

接续摘要已更新到当前四份新队列、GPU0服务、295项前端检查及真实失败页修复。
main仍未合入：全分支的原生完整验收尚未完成；没有推送或清理在用分支。

### RoboCasa官方工厂导入的锁版本冲突

为继续缩小独立策略加载的缺口，在独立诊断目录安装12个导入依赖：8个复用缓存，
4个经实际离线缺包检查后下载，均采用copy模式；现有虚拟环境和官方源码未修改。
显式禁用GPU、使用CPU JAX和离线模型资源后，直接导入原版policy_config模块，
已越过此前缺robocasa包的位置，但在RoboCasa原版__init__.py的版本断言退出1。

冲突为OpenPI锁定uv.lock的NumPy1.26.4与RoboCasa导入强制NumPy2.2.5。
OpenPI锁文件和工厂源码SHA与固定清单一致；RoboCasa HEAD为锁定2ce1aec，
对应__init__.py无Git差异。这说明当前锁版本组合不能直接完成该官方模块导入，
不代表所有另行配置的上游环境都不可能运行。未跳过断言、注入假模块、加载权重
或执行前向；既有同实例图对照保持原范围，未升级为独立官方加载通过。

诊断退出后，GPU仍仅有原正式RoboCasa策略进程。检查无打开引用并保存逐文件
SHA/stat后，清理诊断target的2849文件/150582747字节，目录已移除；有效下载缓存、
日志、诊断脚本、安装版本、清单和清理账本保留。没有重跑已完成的平台全量回归。
详见[官方工厂导入冲突记录](validation/validation-robocasa-factory-import-conflict-20261113.json)。


## RoboCasa原始工厂函数体独立加载（2026-11-13）

- 新增 `scripts/validation/validate_robocasa_native_loader.py`，从既有图对照工具抽出
  原始配置构造。先完整验证绑定的源码、权重、归一化、分词器及运行环境，再执行
  锁定上游未经改写的完整 `create_trained_policy` 函数体；真实依赖、CPU加载，
  使用原生下载器的本地缓存分支。没有修改原生源码、生产环境或正式评测身份。
- 实际服务退出0；工厂加载87.95秒，51个bfloat16参数叶子、3,353,433,872个参数，
  仅保存形状/类型/逐叶SHA，不复制权重。初始RNG仍为[0,0]，前向次数0。
  服务内存峰值7.8G、swap峰值0B；正式评测worker1066762和策略1066835继续存活。
- 这补齐独立权重构造的有限证据；**不是完整上游模块导入、平台参数逐项相等、
  GPU输出对照或官方全流程通过**。训练数据元信息获取由检查点统计替代，
  完整模块仍存在已记录的NumPy版本冲突。共享配置提取实际执行成功；旧图对照函数
  本轮仅编译及差异复核，未重复GPU前向，历史6次对照保留原范围。
- 两个验证脚本语法编译、报告/脚本SHA、51叶参数统计核对通过。此次只改验证工具，
  不重复平台全量回归。结束后核对保留分词器SHA、确认进程退出及无文件引用，
  按清单清理唯一4,264,023字节临时副本；参数清单、报告和日志保留。
- 精简证据：[原生工厂函数体加载](validation/validation-robocasa-native-factory-load-20261113.json)。
  整个评测阶段仍待正式完整队列及原生等价验收，未合入main。


## RoboCasa完整模块NumPy2诊断（2026-11-13）

- 复查锁定源码发现README使用pip可编辑安装，pyproject不锁NumPy；uv.lock冲突
  不等于所有原生安装都无法导入。先离线安装确认缺少NumPy2.2.5 wheel，才下载
  此一包（15.7MiB）；其余12包复用缓存，全部只装入临时诊断目录。
- 完整上游policy_config/config正常导入。原始data.create确实因训练集统计缺失
  报FileNotFoundError；没有补造统计。使用原生base_config.norm_stats字段提供
  检查点统计，保留全部300个原始训练数据配置，再调用完整原生工厂函数。
- 独立CPU加载45.30秒，51叶/3,353,433,872个参数的形状、类型及逐叶字节SHA
  与先前NumPy1.26.4函数体加载全部一致。RNG未消费，前向0次，无其他虚拟环境导入。
  生产环境仍为NumPy1.26.4，正式评测进程继续存活；没有更改源码、驱动或运行身份。
- 这是替代依赖组合及显式统计配置的CPU验证，**不是原始默认配置无改动跑通、
  生产GPU参数/输出比较、完整原生等价或官方成绩通过**；历史失败记录原样保留。
- 退出后确认无打开引用，按清单清理3851个临时安装/分词器文件，路径字节
  211,094,605；缓存、原分词器、诊断脚本、日志与参数指纹保留。没有代码变更，
  不重复已通过的平台回归。新证据见[NumPy2原生加载](validation/validation-robocasa-native-numpy2-loader-20261113.json)。


## RoboCasa独立GPU对照与动作精度缺陷（2026-11-13）

- 检查GPU0空闲14.2GB后，按40% JAX分配预算串行运行native-a/platform/native-b，
  无额外模拟器、不使用GPU1；正式运行继续推进。三个独立加载、九次真实前向完成。
  原生NumPy2.2.5和平台1.26.4的变换输入指纹/RNG一致，但三对动作比较均失败，
  最大float32差异分别0.00347129/0.00234646/0.00385058。原生重复本身也不同，
  不能将全部差异归因于平台或擅自放宽阈值；诊断退出1，未称通过。
- 另发现确定的适配缺陷：原生输出float64，平台io.action_chunk、借用的RoboTwin
  编码/解码及摘要均按float32处理。原生Gym最终动作仍为float64。用完整原生
  convert_action/PandaOmronKeyConverter函数体证明：0.49999999999999994降为
  float32的0.5，使夹爪和底盘模式从-1变为+1；这与独立推理噪声无关。
- 通过正常生命周期API先取消target，再取消pretrain；确认两组均cancelled、
  结果未齐、旧worker均退出。RoboTwin100配置和RoboDojo162配置当时仍在排队，
  未取消其他评测。所有旧正式产物保留，前述局部读回不作为修复后的验收。
- 下一步在隔离worktree修复RoboCasa动作/传输/摘要，不改仍被其他基准使用的
  RoboTwin通用工具；验证精度和阈值负例，再协调部署及资格重验、新前端全量计划。
  当前主工作区仅提交证据/接续文档，未改生产代码、环境或冻结身份。
- 临时13包目标robocasa-parity-numpy2-deps全部离线复用缓存，因紧接着的精度修复
  对照仍需要它而暂留；该验证结束后清理。保留三份小型动作数组及必要故障复现。
  证据：[独立GPU与精度缺陷](validation/validation-robocasa-independent-gpu-20261113.json)。
