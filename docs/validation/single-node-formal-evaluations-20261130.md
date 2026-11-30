# 正式公网模型评测验收

正式项目为 `sim-owner-invite`，普通会员登录后显示「SimLab 工作台」。本轮由运维通过正式项目 API 提交单回合，会员使用工作站原有的 Google Chrome 查看公网结果和录像。[正式评测模型](https://sim.agtaguero.win/#/evaluation/models)

## 在工作台查看和复跑

- 在「模型评测 → 评测模型 → 选择版本」选择 **π0.5**，版本适用范围分别标为「RoboTwin 双臂」和「RoboCasa 移动机械臂」。选中版本后可点「选择固定方案并检查资格」。**GR00T N1.7** 和 **OpenVLA-OFT** 各有独立的算法入口，本轮使用 LIBERO-10 的同一食材入篮初态。
- 在「模型评测」侧栏选择相应基准，打开名称含「正式验收」的任务，点击「查看尝试」，可见完整回合、原生判定和录像。RoboDojo 分头部、左腕、右腕三个视角。
- 要自己提交，选择下表对应的单回合方案与模型，填写任务名称，依次点击「核验安装与方案」「冻结并创建任务」「执行全部未开始配置」。RoboDojo 的三个训练种子均选「stack_bowls / seed 0 最小组件」。ManiSkill 的 PPO 权重随方案中的控制模式固定。SimplerEnv、RoboDojo 和 ManiSkill 的可选检查点也可在「评测模型 → 基准固定模型」查看。

## 正式站变更

正式隧道从版本 23 更新至 24。变更前，抽查的 53 个请求中仅 9 个同时匹配公网入口与会员网关。发布后，53 个请求全部匹配预期规则。此次为五个基准补全评测路径，并开放所需的固定权重核验。先前已发布的 LIBERO 评测入口继续服务。六个基准沿用原 Cloudflare Access、业务 OIDC、项目成员鉴权及校验 TLS 的源站。仓库会员规则将 RoboTwin、RoboCasa 的固定权重核验限定为 `POST`。

正式对象库原卷已用完 160 个可写逻辑卷，写入返回 `No writable volumes and no free volumes`。在 data2 为现有对象服务在线增加 128 GiB、256 个逻辑卷槽位，扩容期间原对象 Pod 持续提供服务。data3 为正式 worker 增加 96 GiB 只读权重卷，作业按封存清单摘要挂载自己的权重目录。每个原生运行使用固定镜像、隔离站已验的模型与仿真输入，并重新取得正式项目的执行记录。

19 份正式输入修订共 255 个文件版本、101.52 GiB，其中 1 份复用已有的正式修订。新增对象封存时按确切版本读至末尾并校验大小及 SHA-256。第二次节点容器自动启动后，重新解析全部 19 份正式清单，逐文件核对源与目标的版本、大小及摘要。复用的 LIBERO 输入也按原版本重新读完 244,862,086 字节。data3 只读模型文件去重后的实测大小为 84.83 GiB。

## 公网中断与恢复

11 月 30 日 21:38:54（北京时间），etcd 读取控制器租约耗时 4.998 秒，控制器续租失败。K3s 节点容器于 21:38:55 退出、21:38:59 自动启动。随后本机 Chrome 两次打开同一正式入口收到 503，第二次显示「项目邀请目录暂不可达」。21:39:58 的采样中，API、调度器就绪副本均为 0。21:40:38 两者均恢复至 2。随后原会员会话重新打开模型中心，RoboTwin、RoboCasa、GR00T 和 OFT 的四个版本均可见。宿主自 11 月 18 日起持续运行。

此前 21:37:28，内核记录系统盘 `sdd` 的 SATA 读命令失败，链路当秒复位并恢复。data2 为 `sdc`，data3 为 `sda`。从零时至 21:40，内核共记录 16 次 SATA 链路复位，全部来自 `ata4`。此次中断时段未查到内核 OOM 事件。系统盘链路事件与后续 etcd 延迟的因果关系仍待定位。

这次中断终止了 RoboCasa 的首个预检 `ac7dcc1b-507e-4d25-97e7-dd61c7df0271`，worker 尚未启动，资源已回收。复测沿用已核验的正式权重，重新发起同一单回合方案的预检。剩余权重搬运与该回合错开，运维搬运的读取和上传上限由 48 调为 24 MiB/s。

22:57:56，全部 19 份输入已封存，正在复核一份既有输入。etcd 连续等待读取索引超时，云控制器失去租约，K3s 节点容器于 22:58:04 自动启动。RoboDojo 的任务提交数当时为 0。此时段未记录新的 SATA 复位或内核 OOM，公网中断时长未测量。恢复后 etcd 就绪，正式 API 与调度器各 2 副本、Web 1 副本，全局和项目准入开启，活动任务、未结束上传均为 0。两次事件均出现 etcd 延迟和控制器续租失败。运行挂载显示 etcd 与正式对象卷共用 data2，容器运行时和准备卷使用 data3。第二次中断后宿主过去 60 秒的完整 I/O 停顿比例为 27.98%，具体磁盘请求与续租失败之间的因果关系尚未查实。

## 会员页面与原生结果

本机 Chrome 的正式「评测模型」页显示 π0.5 有 3 个固定版本，分别对应 LIBERO、RoboTwin 和 RoboCasa。GR00T N1.7 与 OpenVLA-OFT 各有 1 个 LIBERO-10 版本。四个新增版本的「前向验证通过」状态与正式模型清单一致。RoboTwin 与 RoboCasa 各从正式对象版本读回原生观测和前向动作，矩阵分别为 50 × 14、50 × 12。OFT 为 8 × 7，GR00T 为 16 × 7，全部动作值有限。

OFT 与 GR00T 在同一 LIBERO-10 食材入篮初态分别用 373、268 步成功。RoboTwin 在 `adjust_bottle / easy`、原生 seed 100001 下执行 122 个动作并成功。RoboCasa 在 `CloseBlenderLid / pretrain`、seed 7 下执行到第 900 步，成功数 0、执行异常 0。从正式 data2 逐项核对了原始 `stats.json`、初态、首个实际动作的五组分量和 181 个观测采样点。RoboTwin、RoboCasa 两个实跑 Pod 的仿真和策略容器各分配 1 张 GPU。

同一普通会员会话播放了上述四个版本的录像。RoboCasa 左相机为 256 × 256、20 fps，本机 Chrome 正常播至 22.55 秒结束。RoboCasa 任务页显示完整解码校验值尚未登记，本轮独立下载该正式对象并用 FFmpeg 解码了全部 451 帧。

公网会员还播放了 SimplerEnv 的 Octo-Small、ManiSkill 双 Panda，以及 RoboDojo `stack_bowls` 训练 seed 0 的头部和双腕录像。RoboDojo 的三个相机均为 640 × 480，在本机 Chrome 各自播完 12 秒。匿名访问正式首页、模型 API 和 RoboCasa 任务列表时，三条请求均收到指向既有 Cloudflare Access 登录页的 302。

## 单回合实测

时间单位为秒。预检从正式任务入队计至预检结束，排队从执行入队计至 K3s 接收，启动含调度和输入暂存，执行从 worker 启动计至完成。视频读取耗时为已鉴权的正式 API 在集群内返回整段 MP4 的时间。公网播放另在会员浏览器中核验。

| 基准与模型 | 原生结果 | 预检 | 排队 | 启动 | 执行 | 录像帧数 | API 读录像 | 正式结果 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| LIBERO-10 · OpenVLA-OFT | 食材入篮，第 373 步成功 | 149.62 | 7.74 | 86.27 | 239.62 | 374 | 0.017 | [624688a06adb410b](https://sim.agtaguero.win/#/evaluation/libero?execution=lbr-05a99899533d4baea1fce415439a692a) |
| LIBERO-10 · GR00T N1.7 | 食材入篮，第 268 步成功 | 149.35 | 0.08 | 57.02 | 236.13 | 269 | 0.013 | [2c01f32bcb784aa6](https://sim.agtaguero.win/#/evaluation/libero?execution=lbr-cab07e9eec3b46aa95295a6c54e4c3bc) |
| RoboTwin · π0.5 | adjust_bottle / easy，122 个原生动作，成功 | 391.14 | 0.75 | 324.27 | 281.38 | 123 | 0.015 | [30f2a75b446e4626](https://sim.agtaguero.win/#/evaluation/robotwin?execution=rws-d33227845d72469594da56ee09eecf9c) |
| RoboCasa · π0.5 | CloseBlenderLid，第 900 步，未成功 | 1039.62 | 0.39 | 869.20 | 492.41 | 451 | 0.021 | [d9dba4f8de004520](https://sim.agtaguero.win/#/evaluation/robocasa?execution=rcs-2815f45577fa4e658cab5b7bbe7e6934) |
| SimplerEnv · Octo-Small | WidowX 放胡萝卜，未成功 | 58.22 | 1.61 | 20.00 | 89.77 | 61 | 0.012 | [37d6a8dabde74d41](https://sim.agtaguero.win/#/evaluation/simpler?execution=spl-cd8f8518bafc43b48b0edc8d54ccf71d) |
| SimplerEnv · Octo-Base | WidowX 放胡萝卜，未成功 | 49.74 | 0.93 | 34.92 | 114.53 | 61 | 0.020 | [12fbc0a307a44d2d](https://sim.agtaguero.win/#/evaluation/simpler?execution=spl-c7e62753ced34c7fa6f2032b8599ac94) |
| ManiSkill · PPO / ANYmal-C 到达目标 | 138/200 步达到目标，末步成功 | 30.17 | 0.50 | 6.18 | 21.64 | 201 | 0.017 | [9afe7dfaa34e4ac3](https://sim.agtaguero.win/#/evaluation/maniskill?execution=msk-93dc119752b14114985c7f88cb30cd2c) |
| ManiSkill · PPO / Panda 末端位姿举栓 | 14/50 步达到目标，末步未成功 | 15.08 | 0.68 | 6.40 | 15.60 | 51 | 0.011 | [aef05246d6e74220](https://sim.agtaguero.win/#/evaluation/maniskill?execution=msk-f581dc3d99bf44f894d94b1bddefffc7) |
| ManiSkill · PPO / Panda 关节增量举栓 | 0/50 步达到目标，末步未成功 | 12.64 | 0.54 | 5.42 | 14.65 | 51 | 0.019 | [b04c9a020d994662](https://sim.agtaguero.win/#/evaluation/maniskill?execution=msk-a13295b94384452d845d5f4128e776bf) |
| ManiSkill · PPO / 双 Panda 拾块 | 80/100 步达到目标，末步成功 | 18.61 | 1.12 | 8.04 | 23.80 | 101 | 0.017 | [ddbe3ac0ba6f4a8f](https://sim.agtaguero.win/#/evaluation/maniskill?execution=msk-41dfc7ced2ba44d0b3cdae58f62cfe26) |
| ManiSkill · RGB-SAC 拾块 | 50 步，全程未成功，末步未成功 | 18.00 | 0.60 | 8.09 | 21.93 | 50 | 0.010 | [b5b589a9dcde4c3e](https://sim.agtaguero.win/#/evaluation/maniskill?execution=msk-c59abba47c88424caf6c33a007fb2372) |
| RoboDojo · π0.5 检查点 seed 0 | 布局 0 叠碗，成功，原生分 1 | 99.90 | 0.07 | 60.04 | 481.01 | 300 / 300 / 300 | 0.052 / 0.049 / 0.040 | [694f500c1f1e4c71](https://sim.agtaguero.win/#/evaluation/robodojo?execution=rdj-572134b41238464e910311df0fdb874e) |
| RoboDojo · π0.5 检查点 seed 1 | 布局 0 叠碗，成功，原生分 1 | 96.49 | 0.98 | 61.97 | 399.20 | 412 / 412 / 412 | 0.034 / 0.027 / 0.029 | [1a21b2ad80e0442d](https://sim.agtaguero.win/#/evaluation/robodojo?execution=rdj-d00a41fc6a6c49048146276f5371c129) |
| RoboDojo · π0.5 检查点 seed 2 | 布局 0 叠碗，成功，原生分 1 | 111.25 | 0.12 | 63.09 | 472.20 | 317 / 317 / 317 | 0.027 / 0.026 / 0.019 | [1da9dd102ac4477b](https://sim.agtaguero.win/#/evaluation/robodojo?execution=rdj-6d40211ad21648c98722d8c39831ae9f) |

正式 API 返回异步预检编号用时 0.26–7.39 秒，确认执行请求用时 0.18–0.40 秒。表中的预检与执行用时取自已完成任务的服务端时间戳。

## 固定权重前向验证

| 固定版本 | 正式模型 ID | 正式资格任务用时（秒） |
| --- | --- | ---: |
| RoboTwin · π0.5 | `bac37739fb00482b` | 582.31 |
| RoboCasa · π0.5 | `657a47cfd89e4204` | 1107.34 |
| LIBERO-10 · OpenVLA-OFT | `bab627f52d25408c` | 214.25 |
| LIBERO-10 · GR00T N1.7 | `fca65d705acb44fd` | 200.39 |

## 覆盖范围和交付状态

14 个正式评测均运行至终态。逐项核对了独立 K3s Job 和 Pod 的 UID、实际节点、运行容器的镜像摘要，以及资源回收完成标志。所有回合的执行异常数都是 0。20 段录像按 data2 对象原版本完整读取，核对字节数、SHA-256 并以 FFmpeg 解码至末帧。另从已鉴权的正式 API 重新读取整段 MP4，与对象摘要一致。普通会员的本机 Chrome 实际播放了六个基准中的七项结果。

RoboDojo 三份训练权重共用布局 0、评测 seed 0，三个回合均得 1 分。三个不同动作块的首个 14 维输出逐分量等于实际执行动作。三个相机在训练 seed 0、1、2 下分别各有 300、412、317 帧。RoboTwin、RoboCasa 和这三个 RoboDojo 回合均核对到运行中的双容器分别占用 1 张 GPU。

本轮覆盖隔离站已有 K3s 单回合实跑证据的 14 个新增组合，按 10 份固定单回合方案复测。此前正式上线的 LIBERO π0.5 沿用原正式回执。其他 22 组 ManiSkill PPO 仅有固定权重和接口核对记录。本轮未测全量 benchmark 成功率或重新执行中途取消。第二真人账号审批与撤权、整机重启及 data2 整盘故障后的独立签名密钥与证书恢复，仍按所有者决定后验。[此前正式公网会员验收](single-node-formal-public-20261130.md)

发布结束时正式 Helm 修订为 25，业务库 schema 为 26。按实际任务标识另核对了 76 个列表、详情、取消或录像请求的方法和路径。23:36 API 和调度器各 2 副本就绪，Web 1 副本就绪。全局和项目队列开放，活动任务、待回收尝试、在途上传、资源预留均为 0。20:59 至 23:37 共采样 236 次，233 次满足各服务至少一份就绪副本且对象服务就绪，另外 3 次发生于上述两次节点容器自动重启期间。

会员鉴权与模型资格专项共 40 项通过。平台软件回归有 9747 项通过、80 项跳过、26 项未选、2 项失败，耗时 606.81 秒。两项失败已在未含本轮改动的主线复现，分别为生成模块的导入循环检查 `test_top_level_packages_form_an_acyclic_import_graph` 和 ManiSkill 采集程序与已发布摘要核对 `test_published_maniskill_capture_evidence_matches_current_worker_sources`。所有者同意在正式评测通过后对此次合入作例外处理。

运维回执保存在正式项目 data2 的 `/mnt/data2/sim-platform/projects/sim-owner-invite/ops/formal-evaluations-20261130/`。其中 `values-r25.json`、`evaluation-storage-manifests.json` 和 `member-evaluation-routes.json` 记录部署，`evaluation-input-map.json` 记录源与正式对象映射，`verified/` 和 `formal-results.json` 保存逐项结果。本机精简副本位于 `.local-data/maintenance/formal-evaluations-20261130/`。

## 存储清理

移除了 data3 上本轮搬运的 217 个临时文件名，实收回 15.56 GiB。213 个正式权重文件按 inode 去重后占 84.83 GiB，已逐项核对并保留。下表为清理后工作区各目录实际分配的磁盘空间。

| 目录 | GiB | 主要内容（GiB） |
| --- | ---: | --- |
| `.cache/` | 192.32 | `uv` 115.67、`wheels` 30.74、`uv-robotwin` 15.76、`uv-robodojo-pi05` 14.75 |
| `.local-data/` | 163.00 | `source-replay` 103.87、`platform` 43.44、`validation` 14.76 |
| `.runtimes/` | 221.16 | `envs` 133.68、`sources` 43.05、`assets` 41.47、`tools` 2.45 |

主要占用分别来自依赖安装缓存、可核对的源回放和业务数据、已安装的运行环境和资源，符合这些目录的现行用途。
