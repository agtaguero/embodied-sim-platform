# 单机正式评测的素材覆盖

2026-12-02，工作站 `byd-MS-7E06`，正式项目 `sim-owner-invite`。排查起点是成员保存的 `twin test`，计划 ID 为 `pp-98dea9dba1e3408d8bab8d46b87d6be1`。计划含种子 0 的 `click_alarmclock:hard` 和 `click_bell:easy`，各 100 回合。原先的 RoboTwin 运行配置仅挂载机械臂和物体，Hard 预检读取 `assets/background_texture` 时失败。

## 固定输入与容器挂载

正式对象库在 data2 保存带版本的归档或模型文件。发布时按对象版本读回、验 SHA-256，再把普通文件展开到 data3 的本地持久卷。worker 以只读方式挂载该修订的目录。初始化容器比较文件树身份和发布时保存的校验记录。下面的容量为解包字节数，含清单。

| 输入 | 布局或登记 | 内容 |
| --- | --- | --- |
| RoboTwin | `robotwin-native/serial-easy-hard-v4` | 20,415 个文件，16,443,474,997 字节。保留 Aloha-AgileX 和物体，加入 10,000 张 seen、1,000 张 unseen 背景。152 个 Objaverse 干扰物变体均有对应网格。 |
| RoboDojo | `robodojo-native/assets` | 15,365 个官方文件和 3 个包记录，41,279,044,813 字节。3 个训练检查点均已接入完整包，覆盖 54 种配置、162 个配置与评测种子组合，共 8,070 个候选布局。精简包保留给 `stack_bowls` 的场景种子 0。 |
| ManiSkill PPO | `maniskill-ppo-checkpoints.v1` | 26 组官方检查点。新增的 22 组各自固定检查点、轨迹元数据和 PhysX，按检查点路由。其余机器人文件由相应的固定仿真镜像或模型卷提供。 |

正式对象库按不可变版本读回了下列两个归档，SHA-256 与上传前一致。执行时，新素材从 data3 的 `formal-evaluation-inputs-1202` 只读挂载。RoboTwin 的三个目录分别挂到仿真镜像 `/app/.runtimes/sources/robotwin-source/assets/` 下的 `embodiments/aloha-agilex`、`objects` 和 `background_texture`。RoboDojo 的素材挂载点是 `/app/.runtimes/assets/robodojo/63fcc045f2e974902eb7800d29de48004cf86016`。双容器任务的策略容器单独读取固定的模型卷。

| 归档 | 压缩字节 | data2 对象版本 | SHA-256 |
| --- | ---: | --- | --- |
| RoboTwin | 14,919,840,292 | `6712ab2918f339df3f77beb8a3c6bbb6` | `c0b3dc59ba758b90d118a84d563d2c3b6e1199762146f000595f83ce8dc9805c` |
| RoboDojo | 38,418,963,048 | `6712a72e29e12f7ec341969458f5af78` | `a9f24a7c0a123508c7547c76005157db48b6e66bee00a3508da0151f4726ef8f` |

切换前已核对现有五种评测素材包。LIBERO 40 个任务的 BDDL 与初始状态均匹配协议摘要。RoboCasa 50 项配置共用的原始清单列有 124,377 个文件。SimplerEnv 已核对 248 个 Visual Matching 预设、8 个 Bridge 配置及其引用的 13 个相机覆盖图路径。既有 RoboTwin Easy 包覆盖 50 项 Easy 配置。RoboDojo 精简包有 55 个候选叠碗布局，种子 0 的官方预算为 25 回合。

## 正式站发布与验收

12:34（北京时间），K3s Job `184ff2a6-85f5-43e4-bad0-3bb39279aade` 使用正式 worker 的只读 PVC 核对 37 个执行配置、42 个不同输入版本。RoboTwin 的 100 个 Easy / Hard 条目和 ManiSkill 的 26 组 PPO 检查点通过文件核查。12:35，正式 Helm 修订 36 在 29.64 秒内完成滚动更新，两个 API、两个调度器和原 Web 副本就绪，接单队列开放。

12:32 起，SeaweedFS 对新写入返回 HTTP 500。原因是正式集合的 416 个逻辑卷槽已全部分配，每槽 512 MiB，data2 文件系统仍有约 2.4 TiB 空间。13:13 在线增加独立的 128 GiB 卷服务后，总槽位升至 672，原对象 Pod 的 UID 保持 `abd2a998-eecb-4808-9e75-97f513f56656`。PickCube 随后正常写入并完成预检。RoboDojo 从原上传记录的前 1,536 段、12 GiB 继续传输。恢复任务从接手至提交耗时 1,659.48 秒，随后将 38,418,963,048 字节按版本完整读回，耗时 611.66 秒。

13:21，本机 Chrome 在正式会员会话中为原始 `twin test` 选择完整素材模型，复现了第二个问题。仿真器内有全部背景图，固定 SDK 还要比对官方安装回执与 `background_texture.zip.revision`。该镜像继承自 Easy 版本，缺少背景修订标记。失败回执的 SHA-256 为 `6ce96fd4266cf329893d324062b53241ace747e57d2a27ceda0326863f142d4d`。发行层现复制官方安装生成的两份文件，并保留原生源码目录的所有者。13:41，使用正式只读卷和修复后仿真器自身的解释器对 100 项配置全部执行原生身份预检，50 项 Easy、50 项 Hard 均通过。

ManiSkill 的 26 组权重均已载入固定策略镜像，并用各配置的观测形状核对前向输出。扩容后又通过正式业务服务为新增的 22 组各执行一个原生回合，累计 1,390 步，22 个任务均发布了可读回的首步、HDF5 轨迹及录像。逐段解码共 1,412 帧，11 个回合的末步达到任务目标。原有四组分别核对既有正式运行号 `9afe7dfaa34e4ac3`、`aef05246d6e74220`、`b04c9a020d994662`、`ddbe3ac0ba6f4a8f` 的 Pod、轨迹和视频版本。

| 新增 22 个正式 PPO 回合 | 最短（秒） | 中位（秒） | 最长（秒） |
| --- | ---: | ---: | ---: |
| 接单至分配尝试 | 0.01 | 0.50 | 1.01 |
| 分配至 worker 获准执行 | 2.01 | 2.44 | 9.63 |
| 获准执行至原生结果就绪 | 15.49 | 28.59 | 36.24 |
| 原生结果就绪至版本提交 | 2.59 | 3.34 | 11.94 |
| 接单至版本提交 | 21.48 | 34.78 | 58.42 |

PickCube 的第一次尝试与双 GPU 模型核验重叠，在调度前以 `QUEUE_DEADLINE` 到期。核验释放资源后，在原执行记录中重试成功。表中采用完成回合的账本时间。

正式 API 两次验证了错误选项会在 GPU 入队前返回具体原因。原始 `twin test` 配历史 Easy 模型时，0.302 秒返回闹钟 Hard 所需的 `assets/background_texture`。对齐积木种子 1 配叠碗精简包时，0.225 秒返回完整包要求。两次均为 HTTP 409，预检任务账本增量均为 0。计时包含集群管理客户端的往返。

13:56，K3s Job `c85e9574-b0a7-4746-978c-adaeba4e933d` 在正式只读卷确认三个训练检查点覆盖的完整布局库可满足 6,300 个官方预算案例。13:57，Helm r37 用时 30.59 秒发布，更新集群执行配置和两个控制面 Deployment，全部副本就绪并继续接单。正式对象库、会员网关与 Web 使用原服务。

项目已保存两个小型验收方案，均可在正式站查看。[RoboTwin 闹钟 Hard 与按铃 Easy，各 1 回合](https://sim.agtaguero.win/#/evaluation/protocols?plan=pp-5ccfe566743345368a26053e1f4e503f) · [RoboDojo 对齐积木，场景种子 1](https://sim.agtaguero.win/#/evaluation/protocols?plan=pp-e0ca6369cbe04fae89e9772bb9168379) · [原始 twin test](https://sim.agtaguero.win/#/evaluation/protocols?plan=pp-98dea9dba1e3408d8bab8d46b87d6be1)

### 公网会员复测

在工作站的 Chrome 使用正式项目已有的普通会员会话。RoboTwin 选择「π0.5 · RoboTwin Easy / Hard · 原生场景」，版本 `a135c360338945c5`。它绑定本次修复的仿真镜像，资格核验保存了形状为 `50 × 14` 的真实前向输出。进入「模型评测 → RoboTwin」，选择「twin test」会自动预热。已经打开过旧模型的页面，可以先打开「模型版本详情」确认末尾的版本号。[带已验证模型的 RoboTwin 入口](https://sim.agtaguero.win/#/evaluation/robotwin?model=a135c360338945c5)

原方案仍含两个各 100 回合的配置。此次预热的是第一项闹钟 Hard。会员选方案到 worker 就绪约 318 秒，正式原生预检占 109.21 秒。从就绪到空闲回收请求为 90.36 秒，2.06 秒后回收完成，租约已撤销。该尝试没有提交动作。[原方案预热记录](https://sim.agtaguero.win/#/evaluation/robotwin?execution=rws-25400978cd0840b58cfa2de195a408dd)

会员随后选择「twin test / 每项 1 回合素材验收」，在页面点击「提交已就绪评测」运行闹钟 Hard，结束后从同一任务点击「执行全部未开始配置」运行按铃 Easy。RoboDojo 选择「对齐积木 / 种子 1」、训练检查点 seed 1 和「完整官方资产」，依次点击「核验安装与方案」「冻结并创建任务」「执行全部未开始配置」。两张 GPU 的 K3s 作业都按任务分配各自的策略容器和仿真容器。

| 公网会员提交 | 原生结果 | 关键耗时 | 结果页 |
| --- | --- | --- | --- |
| RoboTwin 闹钟 Hard `4765b90e81b742de` | 实际执行 400 步、8 次策略前向，异常 0，原生判定未达目标。头部录像 400 帧。 | 小方案预检 68.87 秒，选方案至就绪 272.50 秒，**选方案至首动作 278.01 秒，点击至首动作 1.37 秒**。点击到浏览器收到回执 6.08 秒，对时误差上限 0.87 秒。 | [查看闹钟尝试](https://sim.agtaguero.win/#/evaluation/robotwin?execution=rws-dabad5efc2c9416cb7fd75cf6ac4f2db&stream=rws-8b66751fc6a36e2effc7eac469edfa073874cfff7de2803e71aaf47db339de2b&attempt=4765b90e81b742de) |
| RoboTwin 按铃 Easy `79ba841391824c8f` | 400 步、8 次前向，异常 0，原生判定未达目标。头部录像 400 帧。 | 此配置从任务详情直接启动，排队 0.32 秒，接单至结果提交 300.59 秒。该入口没有就绪点击时间。 | [查看双回合任务，在按铃一栏点「查看尝试」](https://sim.agtaguero.win/#/evaluation/robotwin?execution=rws-dabad5efc2c9416cb7fd75cf6ac4f2db) |
| RoboDojo 对齐积木 `e8e9f580cade467d` | 种子 1 的布局 0。首个实际动作的 14 个分量和策略输出一致，异常 0，原生得分 0。三路录像各 201 帧。 | 预检 249.68 秒，其中等待当时的模型核验释放 GPU 占 95.95 秒。正式执行排队 0.58 秒，worker 获准至产生结果 598.14 秒，接单至结果提交 604.77 秒。 | [查看对齐积木的三个视角](https://sim.agtaguero.win/#/evaluation/robodojo?execution=rdj-9b25cda64db644ba98ebfd38d410e93f) |

RoboTwin 两个回合使用协议种子 0，上游实际种子均为 100000。闹钟回合的就绪、提交和首动作回执来自同一 Pod，实际动作摘要也与固定版本的首个前向向量一致。两份 320 × 240 录像均在本机 Chrome 播放。RoboDojo 的 640 × 480 头部及双腕录像均在 Chrome 播完 8.04 秒。另在会员页面播完 PickCube 的 512 × 512 录像，全长 1.70 秒。正式对象库精确版本读回与校验耗时分别为闹钟 0.254 秒、按铃 0.282 秒、对齐积木三个视角 0.272–0.286 秒，全部通过逐帧解码。此处记录的是对象读回耗时。公网按铃播放器在点击后 15.14 秒的采样尚无已解码帧，在 34.41 秒的采样已播放 15.31 秒。[PickCube 正式尝试](https://sim.agtaguero.win/#/evaluation/maniskill?execution=msk-4e0806d02d9e4122b5c2d971c2e7163f)

本轮为新增的执行路径逐一核对了输入，并在涉及变更的三个基准执行代表回合。LIBERO、RoboCasa 和 SimplerEnv 沿用此前的正式原生结果。RoboDojo 全目录的 6,300 个官方回合及原 `twin test` 的 200 个回合没有整批执行。

### 发布与存储清理

按三个集群与恢复点的 171 条引用对账，r37 登记 42 个现役镜像摘要，保留已验证的 r35 回退。退役了两份无引用的失败候选和 r33 独有的两个发布标签。发布后再次对账，差异为空。公开域名、登录回退和项目会员策略沿用既有配置。[镜像发行登记](../../config/kubernetes/images/workstation-release.json)

两个归档完整读回、只读副本和正式原生回合均验收后，共清理 78,832 个临时文件，释放 155.42 GiB。其中发布暂存占 104.48 GiB，两个重复 ZIP 占 49.68 GiB，测试输出约 1.27 GiB。工程 `.cache` 为 192.32 GiB，主要为 uv 115.67 GiB、离线 wheels 30.74 GiB 和两个基准的 uv 缓存 30.51 GiB。`.local-data` 为 163.18 GiB，主要为源数据回放 103.87 GiB、平台运行数据 43.44 GiB 和验收材料 14.93 GiB。`.runtimes` 为 221.16 GiB，其中环境 133.68 GiB、固定源码 43.05 GiB、运行资产 41.47 GiB。这些目录分别供离线安装、既有数据读回和原生执行使用。逐文件清单与素材版本回执保存在本地维护目录和正式项目的 `ops/evaluation-assets-20261202`。

### 验收后的控制面中断

14:42 采样时业务队列开放，API 和调度器各 2/2、Web 1/1，活动 worker 为 0。data2 对象服务已分配 467 / 672 个逻辑卷槽，余 205 个。扩容前取消的一个资格任务遗留的上传已按 ID 回收，已发布版本数和删除对象数均为 0。

14:46 起正式节点容器多次因控制器续租失败自动重启，宿主自 11 月 18 日持续运行。etcd 记录多次 ReadIndex 超时，14:52 的两次 WAL 同步耗时 7.13、8.41 秒，15:11 又一次耗时 17.40 秒。data2 的两秒采样中，写请求平均等待 6.53 秒。14:54 本机 Chrome 从公网重新打开同一任务，仍显示两个配置、两个案例和 1.37 秒首动作记录。节点此后仍有重启。上述回合已经持久化，持续可用性需在独立盘维护后另行核验。

## 复核单个场景包

在源码根目录运行以下命令，第二个参数指向已按版本展开的 `source` 目录。脚本核对固定清单、路径、大小及协议所需的场景输入。发布时另行核对 data2 对象的完整内容摘要和只读挂载身份。

```bash
"$ROBOTWIN_PYTHON" scripts/validation/verify_evaluation_scene_coverage.py \
  robotwin-native/serial-easy-hard-v4 "$ROBOTWIN_SOURCE_REPLICA" \
  --robotwin-simulator "$ROBOTWIN_SIMULATOR_SOURCE"
```

代表回合的完成情况和任务成功率分别记录。历史版本的正式原生回合见[此前的评测接入验收](single-node-formal-evaluations-20261130.md)及[预热与首动作验收](single-node-formal-evaluation-startup-20261201.md)。

在正式集群上下文查询对象服务的逻辑容量，同时核对 data2 的实际磁盘余量。新增卷及素材卷采用 `Retain` 策略。

```bash
df -h /mnt/data2
echo 'volume.list -v=0' | kubectl -n sim-launch-preview exec -i launch-preview-objects-0 -- /weed shell -master=127.0.0.1:9333
```

本次实现基于 `636a5774`。在独立 PostgreSQL 与 S3 上，最终完整软件回归 9,809 项通过、46 项跳过、26 项按原生或硬件标记另验，用时 869.18 秒。发行工具、原生素材和文档专项另有 24 项通过，变更涉及的 Python 源码通过 Ruff 检查。
