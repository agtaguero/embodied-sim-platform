# 单机部署增量验收

2026-11-29，隔离项目 `libero-demo`。现场基点 `e9b0d15b`。成员登录方式为隔离 OIDC，角色为已批准的普通项目成员。正式站与隔离项目共用一个 K3s 控制面。

## 已有网页证据

LIBERO π₀.₅、RoboTwin、SimplerEnv、RoboCasa、RoboDojo 和 ManiSkill 都已有普通会员网页小测。各次原生任务成败见[既有回执索引](../design/roadmap.md#单机部署实施计划)。RoboCasa π₀.₅ 与独立复算前向结果的两处差异继续保留。三个已经实跑的 PPO 配置沿用原回执。正式、隔离和工作站旧外部模型登记均为空，本次按所有者确认跳过。

## ManiSkill 剩余 PPO 配置

本轮在工作站用已登记版本和官方 PPO 策略逐组检查了以下 23 组。核对项包括协议、任务源码摘要、机器人、控制器、权重和示范元数据的大小与 SHA-256，以及观测和动作维度。每组检查点均用严格参数匹配加载，CPU 零观测前向的确定性输出均为有限值。表中维度按观测／动作排列。

| 任务 | 机器人 | 控制器 | 维度 | 权重 SHA-256 前 12 位 |
| --- | --- | --- | --- | --- |
| PickCube-v1 | panda | pd_ee_delta_pos | 42／4 | `0b17b5ed9690` |
| PickCube-v1 | panda | pd_ee_delta_pose | 42／7 | `5b7c5d2da3e1` |
| PickCube-v1 | panda | pd_joint_delta_pos | 42／8 | `789594172798` |
| PokeCube-v1 | panda | pd_ee_delta_pos | 54／4 | `c78517e7ac9e` |
| PokeCube-v1 | panda | pd_ee_delta_pose | 54／7 | `b2debaac0673` |
| PokeCube-v1 | panda | pd_joint_delta_pos | 54／8 | `eeb259372a0a` |
| PullCube-v1 | panda | pd_ee_delta_pos | 35／4 | `76a7275c0c67` |
| PullCube-v1 | panda | pd_ee_delta_pose | 35／7 | `796b1a1a8930` |
| PullCube-v1 | panda | pd_joint_delta_pos | 35／8 | `fe27ff2ebfc0` |
| PushCube-v1 | panda | pd_ee_delta_pos | 35／4 | `5210b0d48bed` |
| PushCube-v1 | panda | pd_ee_delta_pose | 35／7 | `56daf5e46c99` |
| PushCube-v1 | panda | pd_joint_delta_pos | 35／8 | `3651c85eb563` |
| PushT-v1 | panda_stick | pd_ee_delta_pos | 31／3 | `310ca96750e2` |
| PushT-v1 | panda_stick | pd_ee_delta_pose | 31／6 | `86f00ce334ac` |
| PushT-v1 | panda_stick | pd_joint_delta_pos | 31／7 | `80d76a22a2bd` |
| RollBall-v1 | panda | pd_ee_delta_pos | 44／4 | `fb2b81ce7001` |
| RollBall-v1 | panda | pd_ee_delta_pose | 44／7 | `189994541503` |
| RollBall-v1 | panda | pd_joint_delta_pos | 44／8 | `1a71ec851f4e` |
| StackCube-v1 | panda_wristcam | pd_ee_delta_pos | 48／4 | `ab2525bf1ead` |
| StackCube-v1 | panda_wristcam | pd_ee_delta_pose | 48／7 | `c97bbcafa3e6` |
| StackCube-v1 | panda_wristcam | pd_joint_delta_pos | 48／8 | `680031c3f423` |
| TwoRobotPickCube-v1 | panda_wristcam + panda_wristcam | pd_joint_delta_pos | 66／16 | `d0d89fad8d02` |
| TwoRobotStackCube-v1 | panda_wristcam + panda_wristcam | pd_joint_delta_pos | 76／16 | `96a6f3bc2676` |

完整固定权重与来源示范摘要见[登记表](../../config/runtime-specs/maniskill/ppo-checkpoints.json)。以上 23 项只计配置与接口核对。双臂的分臂动作字典和独立 RGB 视觉输入按各自的真实路径登记。

## ManiSkill RGB 网页实跑

隔离项目 `libero-demo` 的普通会员通过工作台提交 `PickCube-v1` 视觉评测。
执行 `msk-ed2e6e6478404f8c87e315c10a821256`、运行 `a8536701cc704cfc`，
种子 7。仿真容器使用 1 张 GPU，策略容器在 CPU 上只读加载固定 TorchScript 权重。
从 data2 按原 VersionId 读回 2,453,925 字节权重和首步观测，用相同输入独立复算，
4 个策略动作值与原生执行记录逐项相等。相机帧为 128×128 RGB，
Panda 运动学适配后实际执行 8 维动作。权重 SHA-256 为
`399c65c23b9d21666b86cec04a2461d5873ea1e98e8b657b57f8ffb1b83ef260`。

| 网页校验 | 点击至页面确认 | 业务排队 | Pod 启动 | 原生执行 | 原生结果 |
| --- | --- | --- | --- | --- | --- |
| 42.807 秒 | 0.207 秒 | 0.333 秒 | 4.576 秒 | 17.440 秒 | 50 步，回报 23.604628，全程未达任务目标 |

会员网页从头播完 50 帧、2.5 秒录像。data2 的版本 `671388688a9dbcd9e644fe1d6ba20a73`
读回 22,522 字节，SHA-256 与浏览器下载相同，为
`32dbe029f78687914a585e760af4d74f28e13142f00cb7d84afececcef4aacbd`。
目录查询、原生预检与回合各使用一个 data3 临时输入卷，三个 Pod 的卷申请、绑定卷和目录均已回收。输入卷、路由与 ManiSkill 原生路径的 144 项定向测试通过。

## 普通会员网页生成

隔离会员首次打开新建数据合成页时，六个基准目录均可选择，默认目录列出 20 个任务。配方、能力与会话请求均返回 HTTP 200，浏览器没有页面异常。

| 原生样例 | 作业 | 网页计划校验 | 点击至页面确认 | 业务排队 | 业务执行至发布 | 结果 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| LIBERO 官方关抽屉示范回放 | `gen-d340654ca9cf48438577` | 12.918 秒 | 0.099 秒 | 0.167 秒 | 51.696 秒 | 1 次尝试，1 条合格轨迹，71 帧 |
| ManiSkill PickCube 专家运动规划 | `gen-db8ba162e5ab4c4dbd22` | 85.277 秒 | 0.391 秒 | 0.980 秒 | 37.233 秒 | 1 次尝试，1 条合格轨迹，96 帧 |

两项均达成各自的原生成功条件。发布清单为 `READY`。从 data2 固定版本实际读回候选轨迹、发布数据与两个 LeRobot v3 ZIP。两份压缩包均通过 CRC 检查，均为一回合、20 Hz。普通测试成员在数据集详情核对已有导出并点击保存。独立环境使用官方 `lerobot==0.4.4` 的 `LeRobotDataset` 逐帧读取 v3.0，每一帧的值均与原生记录相符。

| 会员网页下载 | data2 原 VersionId | ZIP 字节数 | ZIP SHA-256 | 官方读回 |
| --- | --- | ---: | --- | --- |
| LIBERO 回放 | `67138eb05f3369691e92e864ad22429c` | 7,527,059 | `cc8024f687ad7ee606839de10a4cb6a54ed774f3931cb75ef64ec07f18b7ba0b` | 71 帧、24 个字段 |
| ManiSkill 专家 | `67138e9000cac9f1cbdcb91325269a88` | 7,776,084 | `f979720ee1ad0594f25dbf1413fe23012b0b978a8fc59cd0611afdc711f0f28f` | 96 帧、26 个字段 |

RoboCasa CloseBlenderLid 扩增作业 `gen-f00de66612aa4c24bf40` 完成了 5 个原生候选，5 个均未达到任务成功条件，执行错误为 0，可发布轨迹为 0。网页校验用时 296.434 秒，点击至确认 0.244 秒，业务排队 0.403 秒，执行 615.400 秒。随后用已登记的历史样例种子 1062 提交 `gen-9414a9c4bf274b66a7e8`，网页校验 1.454 秒，点击至确认 0.173 秒。这次在准备固定输入时遇到共用节点重启，尚未执行原生动作。

首次 LIBERO 回放计划在冷 Pod 中检查已登记源码时超时，未产生生成作业。复核当前主线源码后重建隔离镜像，将该完整源码状态检查的时限从 10 秒调整为 30 秒。首次官方导出发现控制服务与导出镜像的一项执行依赖摘要不同。按相同源码快照重建导出镜像后，执行器完成导出。

15:32 起，会员对种子 1062 的同一份扩增计划完成冷启动校验。约 12.17 GB 的包从 data2 取回，展开约 24.73 GB、124,813 个文件。自点击至服务端校验完成用时 1,380.615 秒。浏览器重新进入同一校验时用时 0.980 秒，提交作业 `gen-4477d8ad0ae3425db50d` 至页面确认 0.116 秒，业务排队 0.459 秒。16:00 共用节点续租失败，此时生成 Pod 正在准备自己的输入。作业最终失败，原生候选数为 0。尚缺扩增的成功轨迹、质检、发布和导出。

## 管理子页与结果比较

普通会员在隔离项目访问了数据集、生成任务、来源管理、新建数据合成、结果比较、运行历史和资源维护七页。七页均正常渲染，浏览器未记录未捕获异常。新建数据合成页的能力与配方请求均返回 200。资源维护页告知该功能尚未对受邀项目开放，两个回收接口按权限返回 403。

项目网关原先拦住了原生比较来源请求。本次补齐比较来源、建立报告、案例查询和导出所需的具体路由。普通会员在网页选取两项已有 LIBERO 记录，点击后 2.162 秒看到可比报告。重新进入后读回首个案例，并下载 14,038 字节 JSON。下载的 SHA-256 为 `a5dafeee811b83180eeb22c00e3d8a2b36b5b648a86cf54cba1ddd90b19daaa5`，与 data2 业务库按顺序读回的报告分块一致。报告标识为 `pcr-e4dbc1050ca73792f8fc4cb12135c2599133c9e8a2a3c8c0e52c6099a1c96049`。

## 正式站与待验项

14:35 共用 K3s 节点的调度器等组件续租超时，服务端退出后自动重启。同期观察到 etcd 请求过慢，主机 I/O 等待升高，节点退出状态未标记 OOM。已停止本轮两个大镜像的并行构建。14:37:58 正式站 7/7 Pod 就绪，全局与项目均接单、排队均为 0；任务数 60、对象修订数 152，和开始时相同。公网入口 302，源站 401，回退入口 403，OIDC 就绪 200。无法证明故障期间持续可接单。

15:12 再次遇到 etcd 请求延迟和组件续租失败。15:14 正式站恢复 7/7 和两级接单。经所有者授权短暂停单，已复核快照、隔离磁盘 I/O、重启核验并在接单状态测试并发读写。[控制面 I/O 维护回执](single-node-k3s-etcd-20261129.md#1528-控制面-io-维护)

第二个真实 OIDC 账号的联验、签名密钥和站点证书在 data2 整盘故障时的独立恢复仍待所有者配合。第 0 步原回执继续保留。[data1 联合恢复点与凭据回执](single-node-step0-20261128.md)

## data1 项目增量恢复

恢复点 `step4-libero-demo-increment-20261129` 保存在 data1 的受控备份目录。15:54:13.230 取得隔离身份库快照，15:54:13.395 取得隔离业务库快照。协调这两个读视图时短暂锁定了身份变更，正式站继续接单。此次对象范围是清单中选定的 10 个原版本，共 259,294,821 字节。

16:23:51 在已有的独立 K3s 演练集群新建两块内存数据卷和两个私网服务。PostgreSQL 使用与源库一致的 `en_US.utf8` 排序规则，恢复两个数据库并核对账号、绑定、成员与审批记录摘要。已绑定的普通成员数分别为 `lab-a` 2 个、`libero-demo` 1 个。两版黄油块场景的内容摘要一致，变换读回为平移 0.1 米、旋转 90°。

SeaweedFS 在空卷重新分配数据块后，以原 VersionId 列举、读取并核对全部 10 项的长度与 SHA-256。TorchScript 权重实际加载出 18 个参数张量，原生录像解码出 51 帧、512×512。两份 LeRobot v3 ZIP 能完整解压，分别为 71 和 96 帧。结果比较报告也与会员下载的字节一致。至 16:24:14 完成内容读回，用时 22.506 秒；随后移除了本次演练命名空间。恢复点覆盖本次列出的隔离项目变化，原第 0 步恢复证据另行保留。
