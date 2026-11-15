# native-synthesis-progress · 阶段记录 4

[返回章节索引](../native-synthesis-progress.md)

## 单元 43：回放全量完成、MimicGen 首批登记及 ManiSkill 补验（2026-11-11）

从 `5bfbcbd` 干净工作区继续。真实前端完成九项官方 LeRobot v3 写入、读回和登记：

| 方法 | 任务 | 读回帧数 |
| --- | --- | ---: |
| MimicGen | TurnOnToaster | 138 |
| MimicGen | AdjustToasterOvenTemperature | 197 |
| MimicGen | TurnOnToasterOven | 121 |
| MimicGen | TurnOnMicrowave | 109 |
| MimicGen | TurnOffMicrowave | 159 |
| MimicGen | TurnOnStove | 253 |
| MimicGen | TurnOffStove | 251 |
| RoboCasa 官方回放 | PickPlaceCounterToCabinet | 207 |
| ManiSkill 官方回放 | PushCube-v1 / panda / pd_ee_delta_pose | 6 |

共 9 条、1,441 frames；正式累计 **196/346**：ManiSkill 58、RoboTwin 100、MimicGen 26、
RoboCasa 回放 12。逐项核对真实前端成员与作业、冻结计划、配方身份、当前 worker、
完整合格轨迹及官方导出。PushCube 保留其真实 6 步完整回放，不另加轨迹长度门槛；
初态未成功、原生成功及数据时序检查通过。证据见
[回放全量及补验接续记录](../../validation/validation-native-synthesis-replay-complete-20261111.json)。

MimicGen 首批 32 项已结束为 PARTIAL：26 succeeded、6 failed，执行异常全部为 0；
26 项成功结果现均正式登记。六项正常任务失败保留原记录：五项已有 READY 补验，
TurnOnSinkFaucet 仍待冻结新的有界补验。第二批 11 项保持 READY，后续继续全部验收。

旧两批均已终止、独占租约／等待队列／原生 worker 均空后，核查守护新鲜且 GPU 1
无外来计算；宿主可用内存约 40.5 GiB、磁盘约 2797 GiB，GPU 0 评测仍在运行。
通过前端启动柜体回放补验 `gbatch-cd4ed0444696426abcfe4b8849fa9a1f`，新作业
`gen-b0ad3a2ab26a43cc895e`，1 候选成功、执行异常 0、207 步，批次约 80.2 秒结束。
官方登记后 RoboCasa 回放达到 **12/12**；旧 interrupted 作业及 PARTIAL 批次不改写。

再次核查空闲容量和守护后，启动 PushCube 补验
`gbatch-a425bcca339548ce8f6e1bd83403a2ee`，新作业 `gen-a03ce7270aab4e1dac74`，
1 候选成功、执行异常 0，批次约 54.3 秒结束。两个单项批次均为 COMPLETE，均沿用
1890 秒／1 GiB／在途上限 1，未让短时补验长期排在旧批次后消耗预算。

PushCube 原生结束后，逐项核对三项 ManiSkill 冻结 worker 身份，通过前端启动
`gbatch-c2b2844ec0e6453799685a2a3a13aa14`，摘要
`cb78f4081cefcb7404aa8bdd3f95bde6b6484f9fac332a5a4216bb754e9e1c79`。
每项目标 1／候选 100／3600 秒／2000 步／种子 100／1 GiB／TRAIN；批次 10950 秒、
3 次派发、3 GiB、在途上限 1。报告快照为 PlugCharger 和 PokeCube succeeded、
PushT running，尚未计入正式总数。观察器继续核查整个数据根的独占租约和本服务
原生子进程，峰值 1、无越界；新批次状态另外以只读数据库快照记录。

按清单、保留副本摘要及宿主进程引用核查，清理九份 publication 重复数组，回收
51,577,599 逻辑字节；九项清理后读回全部 passed。引用检查首次自动批准审核超时，
没有执行；按工具提示重试一次成功、确认无引用后才清理，没有索取用户逐次批准。
其他 UID 及精确核对的既有 systemd／sd-pam 读取限制仍单独记录。

12 项 RoboCasa 回放全部正式通过后，复核现行 fsspec 2025.3.0 元数据和旧备份逐文件
摘要，确认无运行引用，清理单元 39 的旧 fsspec 2026.9.0 临时恢复副本 64 文件、
810,762 字节；12 项回放证据清理后仍全部读回 passed。旧 `manifest.json` 和安装／
替换记录保留，备份目录标注仅剩元数据，不能再从该目录恢复旧包字节。现行环境、
安装缓存、官方数据、模型、worker 原件、正式数据与导出、失败及在途数据全部保留。

服务 3418639 和原只读观察器／下载进程复用，未修改评测目录、环境、数据库、任务
或进度。LIBERO 第 4 阶段下载继续，报告时 8 份源已安装；既有 63 份冻结计划不变。
本轮未修改产品、已安装环境或守护代码；检查正式身份、原生数据、官方读回、清理后
证据及文档 JSON／链接／diff，不重复无关全回归或 build。G2 保持 active，继续剩余
三项 ManiSkill 正式验收、17 项 MimicGen、LIBERO 130 项、实际缩放及 G0/G1 依赖集成。
未合入 main、未推送，保留在用分支。
