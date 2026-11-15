# native-synthesis-progress · 阶段记录 3

[返回章节索引](../native-synthesis-progress.md)

## 单元 29：RoboTwin 首批全验收与第二批串行启动（2026-11-11）

从 `9e29045`、干净的 `codex/native-synthesis` 继续。上一轮核对 8081 的实际
监听、HTTP 200 及真实浏览器重新加载，确认当前本机可访问；只监听 127.0.0.1，
不能据此声称另一台电脑可直接访问。保留工作台标签页和截图，没有更改监听范围。

本轮通过真实前端为首批成员 22–32 完成官方 LeRobot 0.4.4／v3.0 导出、读回和
登记，新增 11 episodes、1498 frames；生产读取器核对质量、原生成功、数组和
官方帧数一致。首批最终 COMPLETE，32/32 成员 succeeded，全部正式登记，合计
5781 frames。与 ManiSkill 57 项合计，当前正式登记通过 89 项。

首批共尝试 56 个候选：成功 32、正常任务失败 10、执行异常 1、未判定 13。
clean lift pot 第二个候选原生抛出 `AssertionError: target_pose cannot be None
for move action.`，按执行异常保留；后续候选成功。没有把异常改算任务失败或
抹去未接纳候选，首批成功不表示候选全部成功。

确认首批终态、活动槽位为 0 后，从真实前端启动第二批
`gbatch-cdf70947da824b64b3c69b9ede327202`，冻结摘要
`dcf197700b0b43b380edbefdde990eb6bd4a91c3cc22efd05a32e4cbb29af5b2`，
在途上限仍为 1。首个作业 `gen-03cf639d649847de93e4` 已实际派发；新的只读
观察器 PID 3187943（工具会话 88958，最长一小时）最后观察到 2 succeeded、
1 running、29 PENDING。原观察器确认首批 COMPLETE 后正常退出，没有重启作业。
第三、四批仍未启动，后续继续串行安排。

证据见[首批完整验收及第二批启动记录](../../validation/validation-native-synthesis-robotwin-first-complete-20261111.json)。
本轮只清理 11 份已结束成员的 publication 重复 NPZ，核对保留副本摘要及运行
引用后回收 120,007,905 逻辑字节，保存逐文件计划和账本；清理后 11 份证据重新
读回全部 passed。正式数据、官方导出、worker 原始数组、失败复现及在途输出保留。

服务 PID 3108535、下载 PID 3058984 均核实存活。第二批 worker 3185759 在
GPU 1，评测 PID 3173169／3173131 在 GPU 0；这些是本轮快照，不作后续存活依据。
LIBERO 下载第二阶段快照已接收 7,767,352,802 字节、10 个来源 installed；整个
队列和原生回放验收仍未完成。评测 worktree HEAD 已推进至 `6f9cde0`，仅只读观察。

本轮无产品源码变更，不重复 CPU 全回归或前端 build。剩余完整范围仍包括
RoboTwin 68 项、RoboCasa 55 项（含 43 项 MimicGen）、LIBERO 130 项、ManiSkill
4 项补验及实际浏览器缩放。目标 active；G0／G1 依赖和完整验收未齐备，未合入
main、未推送或删除在用分支。评测目录、环境、数据库、任务和进度文件均未修改。

## 单元 30：第二批前三项读回与补验预算核对（2026-11-11）

从 `f5fa1f4`、干净的合成分支继续。上一轮首批完整验收及第二批启动属于实质进展。
核实服务、下载、只读观察器与 GPU 1 worker 均存活；GPU 0 继续由评测使用。

第二批 open laptop clean／randomized、open microwave clean 三项通过真实前端
完成官方 LeRobot 导出、读回并登记，新增 3 episodes、768 frames。生产读取器
核对成功轨迹和官方帧数一致，当前正式登记合计 92 项（ManiSkill 57、RoboTwin 35）。
open microwave clean 前两个候选为原生 `target_pose cannot be None` 执行异常，
第三个候选成功；没有把异常算作正常任务失败。第二批快照为 7 succeeded、1 running、
24 PENDING，后续原生成功尚未计入正式通过数。

为 ManiSkill 三个预算耗尽项核对冻结请求、候选记录及锁定官方元数据：PokeCube
PPO 的原生 horizon 为 50、PushT 为 100，表单 max_steps=2000 不会延长它们。
准备目标仍为 1、候选上限 100、时间上限 3600 秒、seed=100 的新前端补验草稿。
中断的 PushCube 回放拟单独使用原有 10 候选、1800 秒预算，避免超过来源范围。
xArm6 PlugCharger 官方求解器存在但任务支持机器人列表的警告仍保留，不能据此
宣称通过，也没有删掉配方缩小范围。未修改原生成功条件、官方代码或活动冻结身份。

补验页面当前正在刷新目录，尚未选择、冻结或启动新计划。目录 worker PID 3192650
核实存活，累计读取从 81.7 GB 增至 118.5 GB；不因页面等待而重启。暂缓后续官方
登记，避免证据变更使这轮目录刷新作废；已启动的第二批继续执行。新 tab 7 保留
补验草稿，原 RoboCasa 草稿保留在 tab 6，两者均不等于已保存的批次。

证据见[第二批阶段验收与补验诊断](../../validation/validation-native-synthesis-robotwin-second-partial-20261111.json)。
清理 3 份已结束 publication 重复数组，逐文件摘要和运行引用核对通过，回收
46,602,776 逻辑字节；清理后 3 份正式证据重新读取 passed。正式数据、官方导出、
worker 原始数据、失败复现、输入及缓存均保留。LIBERO 输入准备第 1、2 阶段已
完成共 20 个来源，实际存活下载进程继续第 3 阶段；未将安装完成计为原生验收。

同步更新本文首页当前状态，移除已不符合现状的“正式验收尚未启动”；历史单元的
原始记录不改写。本轮没有产品源码修改，不重复 CPU 全回归或前端构建。目标保持
active，剩余 RoboTwin 65 项正式登记、RoboCasa 55、LIBERO 130、ManiSkill 4 项
补验、实际浏览器缩放及 G0／G1 依赖集成；未合入 main、未推送、未删除在用分支。

## 单元 31：补验、RoboCasa 回放与已就绪 LIBERO 前端冻结（2026-11-11）

从 `042faf1`、干净的合成分支继续。上一轮新增正式证据与补验诊断属于实质进展。
核实既有目录刷新 PID 3192650 存活、读取持续增长，等待其正常结束；真实前端随后
显示 346 项配方，没有重启目录进程或伪用旧快照替代本次预检。

通过真实前端完成 67 个当前身份计划的预检、批次核对和保存，共五个批次，全部
为 READY，**尚未启动，也不计为原生或官方格式验收通过**：

| 待启动批次 | 范围 |
| --- | --- |
| `gbatch-c2b2844ec0e6453799685a2a3a13aa14` | ManiSkill 三个失败项补验，seed=100、最多 100 候选、3600 秒，成功目标仍为 1 |
| `gbatch-a425bcca339548ce8f6e1bd83403a2ee` | 中断的 PushCube pose 回放，seed=42、10 候选、1800 秒 |
| `gbatch-7809691fde0445198642fa392d4ea90b` | RoboCasa 全部 12 项原生回放 |
| `gbatch-831abb60429c450a89c3784c3e8e4762` | LIBERO 已就绪配方前 32 项 |
| `gbatch-b523ac18cff54034a8c36ac4a7a6f02b` | LIBERO 已就绪配方其余 19 项 |

LIBERO 逐页核对完整 130 项，目录快照中 51 项依赖就绪、79 项缺少输入；只先冻结
可运行的 51 项，79 项逐项清单保留待输入完成后继续，完整范围没有缩减。RoboCasa
另 43 项 MimicGen 仍待当前身份正式重验；此次仅重做并保存 12 项回放计划，未把
先前停止后续请求时的 13 个旧计划当成完整 RoboCasa 提交。

五个批次共 67 个唯一配方及计划摘要已与前端链接、持久化 READY 状态和原始请求
交叉核对，目的均为 NATIVE_VALIDATION，目标均为 1。统一 worker 摘要仍为
`e5cc8a78de006abceadf8c33235bd0f038364a8b3ea92dea35ddffe19e6cec0b`，没有修改活动
作业的执行代码或降低原生成功条件。默认回放预算为 10 候选、1800 秒、2000 步和
1 GiB 输出上限，仍由原生时限和真实源轨迹数约束；不同批次继续串行启动。

RoboCasa 回放 preview/create 和 LIBERO 预检期间，目录身份读取也会占用服务锁，
只读观察器出现短暂查询超时后恢复。服务存活且冻结计划持续新增，没有因此重启
原生作业或重复创建。保存中的“提交结果待核对”提示不单独视作失败；最终通过
同一页面的实际批次链接确认五个结果，未发送额外重试请求。

证据见[新增五批前端冻结记录](../../validation/validation-native-synthesis-additional-batches-20261111.json)。
最后快照中 RoboTwin 第二批仍 RUNNING，20 succeeded、1 running、11 PENDING，
仅先前前三项完成官方登记。本轮新增正式通过数为 0，累计仍为 92；原生成功成员
待继续逐项官方导出读回。服务、下载与观察器均确认存活。LIBERO 下载第 3 阶段
已接收 1,124,073,472 字节，该阶段尚无安装完成项；前两阶段 20 个来源保持完成。

本轮没有新可清理轨迹 fixture；新冻结计划和批次是后续执行必需输入，保留。
官方输入、模型、缓存及在途输出不清理。没有产品源码变化，不重复 CPU 全回归
或前端 build。目标 active，仍需完成 RoboTwin 65 项官方登记、五个新批次执行、
MimicGen 43 项、LIBERO 其余 79 项、实际浏览器缩放及依赖集成。评测资源未修改，
未合入 main、未推送、未删除在用分支。

## 单元 32：RoboTwin 第二批完整验收与第三批启动（2026-11-11）

从 `09d905e`、干净的合成分支继续。上一轮保存 67 项待执行计划属于实质进展。
只读核对第二批、服务、下载和观察器均在推进；没有重启已有进程。

通过真实前端为第二批成员 4–32 完成官方导出、读回与登记，新增 29 episodes、
5760 frames。随机化开微波炉轨迹含 954 个动作窗口，原登记请求超过观察循环的
等待长度；继续检查同一页面后明确显示通过，只补记一次台账，没有重复提交。
第二批最终 COMPLETE，32/32 原生成员 succeeded，全部官方登记，合计 6528 frames。
共 43 个候选：成功 32、正常任务失败 7、执行异常 2、未判定 2。两次执行异常均为
此前 clean open microwave 的原生 target_pose AssertionError，分类真实保留。

确认第二批 COMPLETE 和活动槽位 0 后，通过前端启动第三批
`gbatch-b53166605c0343e590fe95dcd04b7fe2`，冻结摘要
`6520ddd728a3d6f5912f4d44eed36788a5fe88c43c290d2c4b564adb19694239`，在途上限 1。
第二批剩余官方导出继续在独立 CPU 环境执行，GPU 原生作业仍串行。第三批实际
worker 已确认在 GPU 1，评测进程继续在 GPU 0。新的只读观察器 PID 3228762、
工具会话 31337、最长一小时；旧第二批观察器正常报告 COMPLETE 后退出。
最后快照第三批 2 succeeded、1 running、29 PENDING，尚未计入官方通过数。

证据见[第二批完整验收与第三批启动记录](../../validation/validation-native-synthesis-robotwin-second-complete-20261111.json)。
生产读取器核对本轮全部成功轨迹、质量和官方帧数；核对运行引用及保留副本摘要后，
清理 29 份 publication 重复 NPZ，回收 477,925,328 逻辑字节，逐文件清单和账本保留。
清理后本轮 29 份及第二批全部 32 份正式证据读取 passed，正式数据、官方导出、
worker 原始数组、失败复现、输入和缓存均保留。

累计正式通过 121 项（ManiSkill 57、RoboTwin 64）。上一轮五个新批次及 RoboTwin
第四批均复核仍为 READY，未额外启动。LIBERO 下载第 3 阶段接收 2,057,884,582
字节、2 个来源 installed；下载 PID 3058984 和服务 PID 3108535 均核实存活。

本轮只有验收文档变化，不重复 CPU 全回归或前端 build。完整剩余范围仍为
RoboTwin 36 项、五个已保存批次的实际执行与官方读回、MimicGen 43 项、LIBERO
其余 79 项、实际浏览器缩放及 G0／G1 依赖集成。目标 active，评测资源未修改；
未合入 main、未推送或删除在用分支。

## 单元 33：第三批前十二项验收与服务恢复（2026-11-11）

从 `08e8915`、干净的合成分支继续。通过真实前端完成 RoboTwin 第三批成员
1–12 的官方 LeRobot 导出、读回与登记，新增 12 episodes、1772 frames，累计
正式通过 133 项（ManiSkill 57、RoboTwin 76）。第 8 项登记后浏览器调用超时，
核对持久证据确认第 8 项成功、第 9 项未提交，恢复后从第 9 项继续，没有重复登记。

期间确认本窗口 8081 服务实际停止，HTTP connection refused；先前 HTTP 200
不能代表当前可访问。旧 supervisor/service PID 3108525/3108535 已不存在，旧
PID namespace 已无成员，GPU 1 无计算进程；恢复前可用 RAM 41.99 GiB、磁盘
2813.79 GiB。评测 GPU 0 的 PID 3241156/3241121 持续存在，未停止或修改。

旧启动日志显示 supervisor 进入停止流程后，两次等待 bwrap 退出各超时 10 秒，
最后异常覆盖最初停止原因，因而没有 terminal JSON。最后 heartbeat 尚为 running，
可读内核日志未提供相关条目；**不能据此断言 OOM、GPU 争用或具体观察异常**。
保留日志与最后心跳，给本窗口忽略目录下的 supervisor 补充“退出前持久化原因”
及停止异常记录；只增加诊断日志，没有改变保护阈值、设备边界或产品 worker 身份。
新脚本语法检查通过，实际隔离启动与 HTTP、浏览器重载验证通过；未故意制造停机
来演练异常日志路径。

使用新 scope `sim-platform-synthesis-8081-unit33.scope` 恢复同一独立服务，
supervisor PID 3247775、service PID 3247789；仍只暴露 GPU 1，评测目录只读，
仍保留 12 GiB RAM／100 GiB 磁盘保护。调度器恢复先前已启动的 RUNNING 批次，
将成员 13 `gen-cb49034e0fa64889b211` 保留为 interrupted，并继续派发成员 14；
没有通过脚本新增批次或绕过前端提交。中断项仍需后续通过前端补验，不能计入通过。
恢复后首页与批次接口 HTTP 200，真实浏览器 reload 正常显示工作台。用户入口仍是
`http://127.0.0.1:8081/`，仅供运行工程的本机访问。

证据见[第三批部分验收与服务恢复记录](../../validation/validation-native-synthesis-robotwin-third-partial-20261111.json)。
生产读取器验证 12 项 accepted/native_success 和官方帧数；宿主运行引用检查为空，
确认最终数据逐字节相同后清理 12 份 publication 重复数组，回收 133,710,416
逻辑字节，逐文件计划和账本保留。清理后 12 份正式证据仍 passed。最终数据、
官方导出、worker 原始数组、故障复现、在途数据、输入、模型和缓存均保留。

最后批次快照 RUNNING：13 succeeded、1 interrupted、1 running、17 PENDING；
其中仅本轮前 12 项计入正式登记。新服务 heartbeat 正常，合成 worker PID 3252050
在 GPU 1，评测仍在 GPU 0。下载 PID 3058984、只读观察器 PID 3228762 均存活；
LIBERO 第 3 阶段已接收 2,820,079,624 字节、3 个来源 installed，前两阶段完成。

本轮没有产品源码变化，不重复 CPU 全回归或前端 build。完整剩余范围仍包含
RoboTwin 24 项（含本次中断补验）、单元 31 五个 READY 批次、MimicGen 43 项、
LIBERO 尚未冻结的 79 项、实际浏览器缩放及 G0/G1 依赖集成。目标 active；
评测资源未修改，未合入 main、未推送或删除在用分支。

## 单元 34：继续官方读回并发起完整 MimicGen 预检（2026-11-11）

从 `2d01370`、干净的合成分支继续；上一轮正式验收和服务恢复属于实质进展。
重新核实服务 PID 3247789、下载 PID 3058984 和只读观察器 PID 3228762 存活，
GPU 1 只运行合成原生作业，GPU 0 保持评测。没有修改评测目录或重启其任务。

通过真实前端完成第三批成员 14、15 官方 LeRobot 写入、读回和登记：新增
2 episodes、829 frames，累计正式通过 135 项（ManiSkill 57、RoboTwin 78）。
生产读取器核验成功质量与帧数、运行引用检查为空、保留副本摘要一致后，清理
2 份 publication 重复数组，回收 77,287,956 逻辑字节；清理后两份正式证据仍
passed，最终数据、官方导出、worker 原始数组、失败复现、在途数据与缓存保留。

第三批成员 16 `gen-a7e2822a058244b9b688` 已实际结束：10 个候选全部
`motion_plan_failed`，TASK_FAILURE=10、EXECUTION_ERROR=0，停止原因为
candidate_budget；不能计作成功。成员 13 的 interrupted／native_execution_error
仍保留。两项须后续通过前端补验，不改原生成功判定或掩盖原失败账本。

打开独立前端标签页 10 准备全部 43 项 MimicGen。目录进程 PID 3257750 经
多次宿主 PID／IO 增长检查确认持续运行，累计读取从约 58 GB 增至 180 GB 后
正常退出，03:36:56 UTC 产生新完整快照。等待期间暂停新增官方登记以避免索引
变化触发重扫；未因查询等待重启进程。真实页面随后显示目录 346、筛选 43。

选择全部 43 项，名称 `G2-20261111-RoboCasa-MimicGen`，通过前端点击一次
“预检并冻结所选计划”。每项 target=1、max_candidates=10、max_wall_seconds=1800、
max_steps=2000、max_bytes=1 GiB、seed=42、TRAIN。前端已明确返回 2/43 READY：
`gplan-f9bfe82d2be64bc1aec1`（PickPlaceCounterToSink）和
`gplan-6981cc53a97c4513b21c`（OpenDrawer），持久计划及 worker 身份已交叉核对。
其余仍在同一次页面请求中逐项核验，**尚未保存 MimicGen 批次、未启动原生任务、
不计为原生验收通过**。保留该标签页继续等待；不要 reload、停止后续请求或重复
预检。全部返回后从同一页面保存批次，再安排执行。重型预检可能占用服务锁，
只读查询超时不表示服务或原生任务已停止。

证据见[完整 MimicGen 预检启动及新增读回记录](../../validation/validation-native-synthesis-mimicgen-preflight-20261111.json)。
最后取得的第三批快照为 RUNNING：23 succeeded、1 interrupted、1 failed、
1 running、6 PENDING；报告生成时快照约 150 秒，明确不是同时刻新响应。
LIBERO 第 3 阶段接收 3,676,704,034 字节、4 个来源 installed，仍运行；输入完成
不等于原生资格。只读查看评测进度确认 G0/G1 长测和主线集成仍未完成。

本轮没有产品源码变化，不重复 CPU 全回归或前端 build。目标 active：继续当前
43 项预检、保存和实际验收，RoboTwin 22 项官方登记／补验、此前五个 READY 批次、
LIBERO 其余 79 项、实际浏览器缩放及依赖集成均保留。未合入 main、未推送，
保留在用合成分支。

## 单元 35：完整 MimicGen 批次保存与 RoboTwin 补验安排（2026-11-11）

从 `6c378ed`、干净的合成分支继续。上一轮新增正式读回和发起完整预检属于实质
进展。确认服务 PID 3247789 与原前端请求仍活跃后，沿用标签页 10 的同一次
MimicGen 预检，没有 reload、取消或重新提交。只读观察器 PID 3275102（会话
65867）持续确认计划新增与服务存活，实际页面从 5/43 推进到 **43/43 READY**；
观察器在全部完成后退出 0。全部 43 个唯一配方、请求预算和 worker 身份已核对。

通过同一前端保存两个 MimicGen 批次，均为 READY、全部成员 PENDING，尚未启动：

| 批次 | 范围 | 冻结摘要 |
| --- | --- | --- |
| `gbatch-f71ae942421b4273b9ed0961533e15b3` | 32 项 MimicGen | `bd1caf38ac5aed95c2ea463cd2ba5e00c561a67ff950787b724988e78c093196` |
| `gbatch-9ff0911a915245e2ac1a322349200b3b` | 11 项 MimicGen | `385f1c4abfe31576ea132c7d70a2250f825391a462217ff88e3220894f4d8a61` |
| `gbatch-a3b285b9d78f49899a07de5b454e503b` | 2 项 RoboTwin 补验 | `2429118c8e547390ba5e89125f94dfb10c43aaa1a98cda065b8429dd3dfdd1d1` |

前两批每项仍为目标 1、候选 10、1800 秒、2000 步、1 GiB、seed=42、TRAIN。
保存后在前端结束该轮并清空选择，再单独选择中断的
`robotwin.put_bottles_dustbin.clean.script.v1` 和失败的
`robotwin.put_object_cabinet.randomized.script.v1`，预检并保存第三行补验批次。
补验采用新种子 100、候选上限 100、3600 秒，其余预算不变、成功目标仍为 1；
原失败和中断记录保留。三批合计 45 个计划及前端返回链接与持久成员绑定一致，
统一 worker 摘要仍为 `e5cc8a78de006abceadf8c33235bd0f038364a8b3ea92dea35ddffe19e6cec0b`。
**计划与批次保存均不计作原生通过**，本轮正式新增 0，累计仍为 135 项。

原第三批观察器 PID 3228762 在原一小时期限结束后退出 0，确认 PID 不存在；
预检占锁期间的查询超时未被视作作业停止。仅新建只读观察器 PID 3301206、
会话 52018，未重启服务或原生作业。第三批最终 PARTIAL：30 succeeded、
1 interrupted、1 failed，观察器随后退出 0。原批次派发额度为 32，不能靠恢复
按钮绕过额度；两项新计划用于后续补验，原批次及候选账本保留。

确认第三批终态且真实前端活动槽位 0 后，通过前端启动原第四批
`gbatch-d6e7715f80cf4af2b45b597f20e69817`，摘要
`47f365bd6f0447e5e5909087095570cc70f6c17de95e0fa2cd50c74df380f3f8`，在途上限 1。
新只读观察器 PID 3303267、会话 60157、最长一小时，首项 stamp seal clean
`gen-2fbfbdd05b414392b888` 正在执行，另 3 项 PENDING。三个新批次保持待启动，
没有与第四批并发启动。评测继续使用 GPU 0，合成只暴露 GPU 1。

证据见[完整 MimicGen 冻结、补验与第四批启动记录](../../validation/validation-native-synthesis-mimicgen-batches-20261111.json)。
LIBERO 下载 PID 3058984 仍运行，第 3 阶段接收 5,677,634,121 字节、8 个来源
installed；下载结果仍不代替原生准入。本轮无新增轨迹夹具可清理：冻结计划和
READY 批次均为后续必需输入，正式数据、失败复现、下载、资产、模型和缓存保留。

没有产品源码变化，不重复 CPU 全回归或前端 build。目标 active，继续第四批与
RoboTwin 共 22 项官方登记／补验、MimicGen 43 项实际执行、此前五个 READY 批次、
LIBERO 其余 79 项、实际浏览器缩放及 G0/G1 依赖集成。未修改评测资源，未合入
main、未推送或删除在用分支。


## 单元 36：RoboTwin 全量正式通过并启动 MimicGen（2026-11-11）

从 `9d7edbf`、干净的合成分支继续。实际前端确认第四批 COMPLETE、4/4 成功且
活动槽位为 0 后，启动此前冻结的两项补验批次
`gbatch-a3b285b9d78f49899a07de5b454e503b`。该批次随后 COMPLETE、2/2 成功：
垃圾桶 clean 使用 1 个候选，柜子 randomized 使用 5 个候选（保留 4 次正常任务
失败）。原第三批成员 13 interrupted、成员 16 failed／10 次 motion_plan_failed
记录未修改，补验使用上轮冻结的新种子 100 和候选上限 100，不修改原生成功判定。

通过真实前端逐项完成第三批成员 17–32、第四批 1–4、补验 1–2 的官方 LeRobot
写入、读回及登记。本轮新增 **22 配方、22 episodes、5,482 frames**。生产读取器
逐项核验数据质量、原生成功、帧数、保留导出摘要及冻结计划身份通过。RoboTwin
四批原始范围的 100 个唯一配方与当前正式索引逐项对应，均 passed，共 100 条轨迹、
20,392 帧；累计正式通过 **157/346（ManiSkill 57、RoboTwin 100）**。MimicGen
当前的原生成功尚未完成官方登记，不计入该数字。

登记第三批成员 19 时，辅助脚本在页面切换期间读到了前一成员的链接文字，实际
点击打开并验收的是成员 19。保留错误台账副本，按详情页实际 URL 和“已登记”状态
校正其 job_id，没有重复提交官方登记或修改正式记录。随后增加成员标题、链接、
详情页身份核对。本轮 22 条与冻结批次绑定全部一致；此前 135 条辅助登记记录也
重新核对了成员、作业和计划绑定，135 个唯一作业、零不匹配。最后一次观察调用
超时导致浏览器脚本上下文重置；重新绑定既有标签页确认最后两项均已登记，仅补齐
辅助台账，没有重新执行导出请求。浏览器连接恢复不涉及服务或任务重启。

证据见 [RoboTwin 全量正式验收记录](../../validation/validation-native-synthesis-robotwin-complete-20261111.json)。
按逐文件清单、摘要一致性及宿主运行引用检查，清理 22 份已结束 publication 重复
数组，回收 407,045,358 逻辑字节；清理后 22 份正式记录全部读回通过。最终数据、
官方导出、worker 原始数组、失败复现、原始来源、在途输出、模型及缓存保留。

确认补验批次结束后，通过前端启动 MimicGen 首批
`gbatch-f71ae942421b4273b9ed0961533e15b3`，冻结摘要
`bd1caf38ac5aed95c2ea463cd2ba5e00c561a67ff950787b724988e78c093196`，在途上限 1。
只读观察器 PID 3320437、会话 58682、最长两小时；最新报告快照已有 4 项原生成功、
1 running、27 PENDING。第二批 11 项仍 READY；本轮未登记 MimicGen 官方证据。
计划执行前的内容身份重查可能占用服务锁并使查询等待，已通过心跳、进程和原生
输出确认持续推进，未将查询超时当作执行失败或据此重启服务。

服务继续使用 PID 3247789、独立 8081 端口和当前数据根，收尾实际 HTTP 返回 200。
隔离守护未触发停止；GPU 0 评测进程 3312490／3312458 正常运行，合成仅暴露 GPU 1。
只读查看评测进度，其第 46 配置已完成、第 47 配置在途，G0/G1 尚未完整验收。
没有修改评测工作区、环境、数据库、任务或进度。LIBERO 下载 PID 3058984 继续
运行，前两阶段完成，第 3 阶段 9 个来源 installed、已接收约 7.01 GB；下载和
输入准备不代替原生验收。

本轮仅更新验收文档，无产品源码变化；不重复已有 7,902 passed／43 skipped CPU
回归和前端 build。目标保持 active：继续全部 MimicGen、ManiSkill 4 项补验、
RoboCasa 12 回放、LIBERO 130 项（51 READY、79 待输入／冻结）、实际浏览器缩放
及完整依赖集成。未合入 main、未推送，保留在用分支；不能把 RoboTwin 完成当作
完整 G2 完成。


## 单元 37：MimicGen 首组六项官方验收（2026-11-11）

从 `f77d41e`、干净的合成分支继续。上一轮 RoboTwin 100 项正式通过属于实质进展。
本轮实际核实服务 PID 3247789、原观察器 PID 3320437／会话 58682、下载 PID
3058984 均存活，沿用原任务，不因服务输入身份重查期间的查询超时重复启动。

通过真实前端完成 MimicGen 首批成员 1、2、3、4、6、7 的官方 LeRobot v3 写入、
逐帧读回与登记：PickPlaceCounterToSink、OpenDrawer、CloseDrawer、CloseFridgeDrawer、
SlideDishwasherRack、SlideOvenRack，共 **6 配方、6 episodes、1,062 frames**。
成员、作业、冻结计划、当前 worker 摘要、配方执行身份、原生成功质量和官方导出
帧数均已核对。累计正式通过 **163/346**：ManiSkill 57、RoboTwin 100、MimicGen 6。
本轮最后快照中的其他原生成功尚未官方登记，不混入正式总数。

首批成员 5 OpenFridgeDrawer（`gen-f80b6549dfcb4e44b1ac`）与成员 8
SlideToasterOvenRack（`gen-c2240fbaa1044516a23d`）均以 candidate_budget 结束，
各 10 个完整候选全部 native_task_failure。逐候选原生任一步成功与最终成功均为
false，执行器 returncode=0、interrupted=false、EXECUTION_ERROR=0；轨迹长度分别
110–197 步、97–131 步。原失败账本、来源家族与复现输入保留，后续创建新的种子／
预算补验计划，不修改原生谓词，不将完整任务失败包装成执行异常或通过。

证据见 [MimicGen 六项正式验收及失败分类](../../validation/validation-native-synthesis-mimicgen-partial-20261111.json)。
生产读取器确认六条数据均 accepted/native_success，且 T 与官方帧数一致。
按逐文件清单、保留副本摘要和宿主无引用检查，清理 6 份已结束 publication 重复
数组，回收 39,782,124 逻辑字节；清理后六份正式记录均通过读回。最终数据、官方
导出、worker 原始数组、两项失败证据、在途数据、来源、模型及安装缓存保留。

首批仍 RUNNING，最新报告快照为 7 succeeded、2 failed、1 running、22 PENDING；
第二批 11 项仍 READY。观察器继续使用原两小时期限，不重新计时或启动副本。
隔离守护仍正常，收尾 HTTP 8081 返回 200；评测 GPU 0 与合成 GPU 1 边界不变，
未修改评测目录、环境、数据库、任务、队列或进度。浏览器验收时最多同时保留两项
CPU 官方导出请求，原生批次在途上限仍为 1。

只读复核评测侧已有来源清单及此前三个缓存／准备目录，对原先缺失的全部 100 个
LIBERO 来源检查了 93 个文件，没有新增可复用的匹配副本；没有改动这些目录。
现有下载队列继续复用已完成来源与部分下载，第 3 阶段随后完成：12/12 来源
installed，共接收 8,222,655,852 字节，队列自动进入第 4 阶段。核对来源集合与冻结
下载计划一致，通过前端新标签页 14 打开验收工作台，实际显示“正在检查原生目录”。
后台目录进程 PID 3365892 已确认存活并保存 IO 起点；尚未为这 12 项冻结计划或
保存批次，安装完成不计作原生验收。为避免验收索引变化触发目录重扫，先接续本次
目录检查并冻结新来源计划，再继续官方登记；原生 MimicGen 批次保持运行。

本轮无产品源码变化，不重复 CPU 全回归或前端 build；JSON 证据、相对链接、数目
和摘要交叉核对通过。目标 active，继续完整 43 项 MimicGen（含两项补验）、其余
四项 ManiSkill、12 项 RoboCasa 回放、130 项 LIBERO、实际浏览器缩放及 G0/G1
依赖集成。未合入 main、未推送，保留在用合成分支。


## 单元 38：LIBERO 新来源冻结与跨批次排他核验（2026-11-11）

从 `cc8f6e4` 的干净工作区继续。目录检查完成后，通过真实前端逐项选择第 3 阶段
新增的 12 个 LIBERO 来源，全部预检通过并保存批次
`gbatch-871eeb74c65545c698f9060e23316fd5`，冻结摘要
`34569cadb3961249a27c54e11ce915ded6d20c21096daa39e0516056b8ea0563`。
每项源轨迹 50 条、目标 1、候选 10、时间 1800 秒、步数 2000、种子 42、输出
1 GiB、TRAIN；批次预算 22020 秒、12 次派发、12 GiB、在途上限 1。
逐项核对来源 ID／固定摘要／大小、保存计划与批次内嵌计划、worker 摘要一致。
本批 READY，未启动；LIBERO 累计 63 项已冻结，67 项尚待来源／冻结，130 项正式
原生验收仍未完成。下载 PID 3058984 继续第 4 阶段，不重复下载已完成来源。

本轮核对统一数据根的容量调度实现与运行配置：生成作业全部申请 exclusive 租约，
cpu_slots=1。通过前端将既有 RoboCasa 12 项回放批次加入队列；观察到 MimicGen
作业 → 回放作业 → MimicGen 作业的实际租约／worker 交接，253 次采样中的原生
worker 峰值为 1，没有同时运行两个原生 worker。只读观察器 PID 3373095／会话
42663，期限 1800 秒；未增加容量或 GPU 可见范围。批次活动时间包含排队时间，
因此短时单项补验仍留 READY，没有一起盲目启动。

回放首项 `gen-a0893109bfcd41cfa47d` 在官方 `playback_dataset` 导入阶段失败：
独立 `generation-robocasa` 环境缺少 `lerobot`，returncode=1、worker_error、
候选数 0。这是执行环境异常，不是任务自身失败，也不是原生通过。发现后通过
前端取消回放批次；最终 CANCELLED，已派发 2 项：首项失败、第二项排队取消，
其余未执行。保留原失败日志和计划；下一步只修复本工作区的回放环境，优先复用
本地锁定包，验证官方 reset_to 导入，再重新冻结受影响计划、前端补验。本轮尚未
修改环境或运行身份，不能把取消后的旧批次恢复当作已完成修复。

MimicGen 首批继续推进，报告快照为 9 succeeded、4 failed、1 queued、18 PENDING；
正式登记仍为此前 6 项。新增失败成员 11 OpenToasterOvenDoor、13 OpenDishwasher
各有 10 次正常任务失败、执行异常 0，与此前成员 5／8 一并保留待补验。
本轮未新增官方登记，正式总数保持 **163/346**。
证据见 [LIBERO 新冻结计划与排他队列核验](../../validation/validation-native-synthesis-libero-stage3-20261111.json)。

收尾 HTTP 8081 返回 200；隔离守护 stop_reason=null，GPU 0 评测进程
3353963／3353926 仍在运行。仅合成本工作区的回放批次被取消，未修改评测的目录、
环境、数据库、队列或进度。未产生新的成功轨迹副本，无新增可清理数组；失败复现、
正式数据、来源、环境、模型和缓存保留。本轮仅文档更新，核对 JSON、计划绑定、
相对链接和 diff，不重复既有 CPU 全回归／前端 build。G2 目标保持 active；待完成
回放环境修复、全部剩余原生及官方验收、实际浏览器缩放和 G0/G1 依赖集成。
未合入 main、未推送，保留在用分支。


## 单元 39：回放环境修复及首项正式验收（2026-11-11）

从 `0c492a2` 的干净合成工作区继续。核实服务、MimicGen 原观察器及 LIBERO 下载
进程仍存活，不重复启动。上一轮失败是已定位的回放环境导入缺项，原失败批次保持
CANCELLED，不改写其结果。

检查独立 `generation-robocasa` 环境无在途解释器后，从本工作区已验证的
`lerobot-export` 分发包复制补充依赖，17,458 个普通文件、889,432,923 字节逐文件
SHA256 相符；共补齐 37 个包，无联网下载、无可写环境链接。fsspec 2026.9.0 不符合
datasets 4.8.5 的约束，保存原包 64 文件恢复副本后换为 2025.3.0；其余既有包及
NumPy 2.2.5／MuJoCo 3.3.1／PyArrow 25.0.1 等仿真数值版本不变。补充版本写入
[回放导入依赖锁](../../../config/runtime-specs/robocasa/replay-imports.lock)，并更新
[回放环境说明](../../benchmarks/robocasa-source-generation.md)。该锁覆盖实际数据集导入接口，
不声称提供 LeRobot 全部训练／机器人依赖；重建时以 `--no-deps` 使用明确的补充锁。

在无 GPU 设备、评测目录只读的命名空间执行 CPU 导入检查。初次直接导入命中了
历史 editable 默认路径；随后严格采用生产 provider 的冻结源码优先顺序，确认
`reset_to` 可调用，RoboCasa／robosuite 与所有新增依赖均导入当前 worktree，
CUDA 未初始化。没有为通过检查改动官方源码或放宽成功判定。37 个锁定版本与
实际安装元数据一致；生成 worker 摘要保持原值。

通过真实前端重新预检、冻结和保存 12 项回放，核对全部为新计划，再启动批次
`gbatch-70c55fa5153e422e951fab26024bf714`，冻结摘要
`8e9157127aacbd5ce5a3230232312f7261bf37f7e58f7dcd87c31b7babc6c61a`。
保留目标 1／候选 10／1800 秒／2000 步／1 GiB／种子 42／TRAIN，批次 22020 秒、
12 次派发、12 GiB、在途上限 1。与 MimicGen 共用当前数据根的 exclusive 队列，
不增加原生并发；新只读观察器 PID 3389823／会话 31623，期限两小时。

首项 PickPlaceCounterToSink 的新作业 `gen-c57ed1a95fb140419e5e` 已完成真实回放：
1 候选、1 成功、155 步，全部源命令执行、末态原生成功、执行异常 0。通过前端
完成官方 LeRobot v3 写入／逐帧读回及登记，冻结计划、配方身份、worker、数据集
和 155 frames 均交叉核对。正式总数增至 **164/346**：ManiSkill 57、RoboTwin 100、
MimicGen 6、RoboCasa 回放 1；其余原生成功不提前计入。
证据见 [回放环境修复及首项验收](../../validation/validation-native-synthesis-robocasa-replay-repair-20261111.json)。

按清单和宿主 fd／maps／cwd 无引用核验，删除该已结束作业的一份 publication
重复数组，回收 8,818,661 逻辑字节；清理后正式证据读回仍通过。最终数据集、
官方导出、worker 原始数组、原失败证据、在途数据、原始来源、模型及缓存保留。
fsspec 恢复副本暂留至其余 11 项回放验证结束，之后按清单清理。

本轮报告快照：MimicGen 首批 12 succeeded、4 failed、1 running、15 PENDING；
回放修复批次 1 succeeded、1 queued、10 PENDING，原生 worker 峰值 1，未发现并发
越界。隔离守护 stop_reason=null，评测 GPU 0 正常，未修改评测目录、环境、数据
或任务。只修改依赖锁及文档，无生成源码／前端变化；完成真实 CPU 导入、原生
闭环、官方读回及清理后复核，不重复全回归或 build。G2 保持 active，继续剩余全部
原生验收、失败补验、浏览器缩放及 G0/G1 依赖集成；未合入 main、未推送，保留分支。

## 单元 40：MimicGen 六项登记、失败补验与服务恢复（2026-11-11）

从 `d50b028` 的干净合成工作区继续。通过真实前端完成 OpenOven、CloseOven、
CloseToasterOvenDoor、CloseDishwasher、OpenMicrowave、CloseMicrowave 六项官方
LeRobot v3 导出、逐帧读回与登记；各 1 条合格成功轨迹，共 1,208 frames。
核对批次成员、冻结计划、配方身份、当前 worker 摘要和数据集原生成功字段。
正式总数为 **170/346**：ManiSkill 57、RoboTwin 100、MimicGen 12、RoboCasa 回放 1。
证据见 [MimicGen 第二组验收及恢复记录](../../validation/validation-native-synthesis-mimicgen-second-group-20261111.json)。

首批五项 OpenFridgeDrawer、SlideToasterOvenRack、OpenToasterOvenDoor、
OpenDishwasher、OpenStandMixerHead 均为 10 候选正常任务失败：完整回合、原生成功
未满足、退出码 0、执行异常 0。保存全部 50 候选分类；不改写旧作业。通过前端以
种子 100／候选 100／3600 秒重新预检冻结，其他源输入、成功判定及目标不变。
新批次 `gbatch-94411424fe0e41acb925f7aaf164ebcb`，摘要
`cabcb115686a83aab8fcca645013af20ec5a3b3cf0102835eb0650215a5a9a98`，
5 项、18210 秒、5 GiB、在途上限 1；保持 READY，等待队列窗口后启动。

本轮发生一次合成服务中断：宿主新开的 GNOME System Monitor 纯图形进程未被既有
桌面程序名单识别，资源守护停止了合成服务，退出码 137。核实旧服务及子进程已退出、
8081 空闲后，确认程序为同 UID、root 所有的 `/usr/bin/gnome-system-monitor`，
将该准确路径加入本工作区忽略目录中的运维守护名单。仍要求进程启动身份一致、
仅 G 类型且新增图形显存不超过 256 MiB；未知程序、身份不符及 C／C+G 计算继续拒绝。
8 项守护测试通过。GPU 0 设备隐藏、评测目录只读、12 GiB 内存／100 GiB 磁盘下限
均未调整，没有修改产品生成源码、环境包或 worker 身份。

恢复服务 PID 3418639，scope `sim-platform-synthesis-8081-unit40.scope`，仍监听
`127.0.0.1:8081`。随后实际浏览器正常显示工作台，HTTP 200；用户也确认已能访问。
中断前后的 GPU 0 评测进程 3409891／3409853 均在运行；未停止或修改评测服务、
环境、目录、任务及进度文件。这里记录的是进程存活和隔离核查，不推定评测成绩。

回放 PickPlaceCounterToCabinet 作业 `gen-6824f6e5aac94c968a79` 被正确恢复为
interrupted，0 候选、无数据集，不从半回合续跑。通过前端冻结新的完整重验计划
`gplan-6f5bb183f3c94f6e8dbc`，批次 `gbatch-cd4ed0444696426abcfe4b8849fa9a1f`，
摘要 `ff51cd3ceae815a83e8bbb471cfe076a11b7a23e3426c0942c61be4d11776c61`。
保留目标 1／候选 10／1800 秒／2000 步／种子 42／1 GiB／TRAIN，批次 1890 秒，
保持 READY。原批次继续其余成员；MimicGen 的既有派发意图恢复后继续执行。
两个在中断时尚未产生正式记录的微波炉登记请求，在恢复后由真实前端重新提交，
现均通过；没有重复运行已经成功的原生作业。

新只读队列观察器 PID 3419633／会话 79534，期限两小时，记录 exclusive 原生
worker 峰值 1、无越界。报告快照：MimicGen 首批 16 succeeded、5 failed、1 running、
10 PENDING；回放 5 succeeded、1 interrupted、1 queued、5 PENDING。LIBERO 下载
原进程继续第 4 阶段，63 个已有冻结计划不变。下载就绪不计入原生验收。

按逐文件计划、摘要及宿主 fd／maps／cwd 引用检查，清理六份已结束作业的
publication 重复数组，共 39,958,088 逻辑字节；清理后六项正式证据全部读回通过。
引用检查未发现命中，其他 UID 及已核对的 systemd／sd-pam 受限进程单独记账。
保留最终数据、官方导出、worker 原件、失败复现、在途数据、官方源、模型与缓存。
中断导出仅遗留一个 0 字节 worker.log，没有遗留大数组；作为中断元数据保留。
单元 39 的 fsspec 恢复副本继续保留至剩余回放验证结束。

本轮仅提交验收与进度文档，检查 JSON、链接及 diff；未重复无关 CPU 全回归或前端
build。G2 目标保持 active，仍需全部剩余原生及官方验收、补验、实际浏览器缩放
和 G0/G1 依赖集成。未合入 main、未推送，保留在用分支。

## 单元 41：四项 MimicGen 与四项回放正式登记（2026-11-11）

从 `813fbce` 干净工作区继续，确认合成服务 3418639、只读观察器 3419633 和 LIBERO
下载 3058984 实际存活，不重复启动。真实前端完成下列八项官方 LeRobot v3 写入、
逐帧读回和登记，均为本次冻结身份的原生成功数据：

| 方法 | 任务 | 读回帧数 |
| --- | --- | ---: |
| MimicGen | CloseStandMixerHead | 97 |
| MimicGen | OpenElectricKettleLid | 137 |
| MimicGen | CloseElectricKettleLid | 65 |
| MimicGen | TurnOnElectricKettle | 120 |
| 官方示范回放 | PickPlaceCabinetToCounter | 158 |
| 官方示范回放 | PickPlaceStoveToCounter | 221 |
| 官方示范回放 | PickPlaceCounterToStove | 245 |
| 官方示范回放 | PickPlaceCounterToDrawer | 219 |

共 8 条、1,262 frames，正式累计 **178/346**：ManiSkill 57、RoboTwin 100、
MimicGen 16、RoboCasa 回放 5。逐项核对前端成员／作业、冻结计划、配方身份、当前
worker 摘要、原生成功及官方导出。四项回放还确认全部源命令执行、完整回合、初态
未成功而末态成功；保留锁定源码的实际成功判定，不将任务名称扩展为额外检查。
证据见 [RoboCasa 后续八项验收](../../validation/validation-native-synthesis-robocasa-next-group-20261111.json)。

新增 TurnOnSinkFaucet 首次验收失败，作业 `gen-f39166c6a9d547868de1`：10 候选
完整回合、174–260 步、原生任一步及末态成功均为 false，执行异常 0、退出码 0。
保留全部原始候选证据；待首批其余结果明确后另冻结有界补验，不改写旧结果。
单元 40 的五项 MimicGen 补验和中断回放补验批次保持 READY，未提前消耗排队预算。

清理前逐文件核对内容摘要、保留副本及宿主 fd／maps／cwd 引用，删除八份已结束的
publication 重复数组，共 51,078,283 逻辑字节；清理后八项正式证据全部读回 passed。
受权限限制的其他 UID 进程和精确核对的既有 systemd／sd-pam 单独记账，不声称所有
宿主进程均可读。最终数据、官方导出、worker 原件、失败复现、在途任务、官方源、
模型与缓存保留；fsspec 恢复副本继续等待剩余回放完成。

报告快照：MimicGen 首批 19 succeeded、6 failed、1 DISPATCHING、6 PENDING；回放
8 succeeded、1 interrupted、1 queued、2 PENDING。共享数据根的 exclusive worker
峰值 1，无并发越界；守护无停止原因，未触碰评测资源。LIBERO 第 4 阶段继续下载，
已有 3 份源就绪，63 份既有冻结计划不变，不计为原生验收。

只读查阅评测窗口最新进度，G0/G1 全量长测仍在途，不能合入完整依赖链。本轮无
产品、环境或守护改动；完成身份／完整轨迹／官方读回及清理后检查，文档核对 JSON、
链接和 diff，不重复无关全回归或 build。当前浏览器只暴露 viewport／visibility，
尺寸检查不冒充实际缩放，缩放待办保留。G2 保持 active；未合入 main、未推送，
保留在用分支，继续所有剩余原生及官方验收与最终集成。

## 单元 42：九项登记及回放首批收尾（2026-11-11）

从 `390222e` 干净工作区继续，实际确认服务 3418639、队列观察器 3419633 与 LIBERO
下载 3058984 存活，复用原进程。通过真实前端逐项选择成员、核对作业并完成官方
LeRobot v3 写入／读回，新增登记如下：

| 方法 | 任务 | 读回帧数 |
| --- | --- | ---: |
| MimicGen | TurnOffSinkFaucet | 153 |
| MimicGen | AdjustWaterTemperature | 181 |
| MimicGen | TurnSinkSpout | 120 |
| 官方示范回放 | PickPlaceDrawerToCounter | 357 |
| 官方示范回放 | PickPlaceCounterToMicrowave | 446 |
| 官方示范回放 | PickPlaceMicrowaveToCounter | 355 |
| 官方示范回放 | PickPlaceSinkToCounter | 303 |
| 官方示范回放 | OpenDrawer | 168 |
| 官方示范回放 | CloseDrawer | 160 |

共 9 条、2,243 frames，正式累计 **187/346**：ManiSkill 57、RoboTwin 100、
MimicGen 19、RoboCasa 回放 11。六项回放逐项确认全部源命令执行、完整回合、初态
未成功且末态成功；配方、冻结计划、作业、当前 worker、原生数据和官方导出身份
一致。回放不增加原始独立示范数量。证据见
[RoboCasa 第三组验收](../../validation/validation-native-synthesis-robocasa-third-group-20261111.json)。

回放修复批次 `gbatch-70c55fa5153e422e951fab26024bf714` 已结束为 **PARTIAL**，
11 succeeded、1 interrupted；未将部分完成改写为全部通过。唯一缺口是单元 40
中断的 PickPlaceCounterToCabinet，其独立批次 `gbatch-cd4ed0444696426abcfe4b8849fa9a1f`
继续 READY，等待短时执行窗口。MimicGen 首批报告快照为 22 succeeded、6 failed、
1 queued、3 PENDING，已派发 29/32；未登记的成功作业不提前计入正式总数。
此前五项补验仍 READY，TurnOnSinkFaucet 的正常任务失败保持待补验，不改变成功条件。

九份 publication 重复数组逐文件比对最终保留副本摘要，并检查宿主 fd／maps／cwd
引用后清理，共回收 98,342,302 逻辑字节；清理后九项正式证据全部读回 passed。
其他 UID 和精确核对的既有 systemd／sd-pam 受限进程另记，未宣称全宿主无读取限制。
最终数据、官方导出、worker 原件、失败复现、在途任务、官方源、环境、模型和缓存
保留。fsspec 恢复副本仍待最后一项回放补验通过后处理。

隔离守护 stop_reason=null，exclusive 原生 worker 峰值 1，无并发越界，未修改评测
目录、环境、数据库、任务或进度。LIBERO 第 4 阶段仍在下载，5 份源已安装；既有
63 份冻结计划不变，不把源就绪计为原生验收。页面与官方响应等待期间持续核实活跃
句柄和服务，未因超时或慢响应重复提交、重启服务。

本轮仅验收及进度文档变化，核对 JSON、链接、diff 和清理后证据，不重复无关 CPU
全回归或前端 build。G2 继续 active，仍需其余 MimicGen、最后一项回放、ManiSkill
四项、LIBERO 全量、实际浏览器缩放以及完整 G0/G1 依赖集成。未合入 main、未推送，
保留在用分支。
