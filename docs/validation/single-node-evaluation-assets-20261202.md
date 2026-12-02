# 单机正式评测的素材覆盖

2026-12-02，工作站 `byd-MS-7E06`，正式项目 `sim-owner-invite`。排查起点是成员保存的 `twin test`，计划 ID 为 `pp-98dea9dba1e3408d8bab8d46b87d6be1`。计划含种子 0 的 `click_alarmclock:hard` 和 `click_bell:easy`，各 100 回合。原先的 RoboTwin 运行配置仅挂载机械臂和物体，Hard 预检读取 `assets/background_texture` 时失败。

## 固定输入与容器挂载

正式对象库在 data2 保存带版本的归档或模型文件。发布时按对象版本读回、验 SHA-256，再把普通文件展开到 data3 的本地持久卷。worker 以只读方式挂载该修订的目录。初始化容器比较文件树身份和发布时保存的校验记录。下面的容量为解包字节数，含清单。

| 输入 | 布局或登记 | 内容 |
| --- | --- | --- |
| RoboTwin | `robotwin-native/serial-easy-hard-v4` | 20,415 个文件，16,443,474,997 字节。保留 Aloha-AgileX 和物体，加入 10,000 张 seen、1,000 张 unseen 背景。152 个 Objaverse 干扰物变体均有对应网格。 |
| RoboDojo | `robodojo-native/assets` | 已打包 15,365 个官方文件和 3 个包记录，41,279,044,813 字节。完整包面向 3 个训练检查点。当前已挂载的精简包只覆盖 `stack_bowls` 的场景种子 0。 |
| ManiSkill PPO | `maniskill-ppo-checkpoints.v1` | 26 组官方检查点。新增的 22 组各自固定检查点、轨迹元数据和 PhysX，按检查点路由。其余机器人文件由相应的固定仿真镜像或模型卷提供。 |

RoboTwin 新归档的 SHA-256 为 `c0b3dc59ba758b90d118a84d563d2c3b6e1199762146f000595f83ce8dc9805c`，data2 已读回版本 `6712ab2918f339df3f77beb8a3c6bbb6`。RoboDojo 上传源归档的 SHA-256 为 `a9f24a7c0a123508c7547c76005157db48b6e66bee00a3508da0151f4726ef8f`。RoboTwin 将三个目录挂到仿真镜像 `/app/.runtimes/sources/robotwin-source/assets/` 下的 `embodiments/aloha-agilex`、`objects` 和 `background_texture`。RoboDojo 的素材挂载点是 `/app/.runtimes/assets/robodojo/63fcc045f2e974902eb7800d29de48004cf86016`。双容器任务的策略容器单独读取固定的模型卷。

切换前已核对现有五种评测素材包。LIBERO 40 个任务的 BDDL 与初始状态均匹配协议摘要。RoboCasa 50 项配置共用的原始清单列有 124,377 个文件。SimplerEnv 已核对 248 个 Visual Matching 预设、8 个 Bridge 配置及其引用的 13 个相机覆盖图路径。既有 RoboTwin Easy 包覆盖 50 项 Easy 配置。RoboDojo 精简包有 55 个候选叠碗布局，种子 0 的官方预算为 25 回合。

## 正式站验收进度

12:34（北京时间），K3s Job `184ff2a6-85f5-43e4-bad0-3bb39279aade` 使用正式 worker 的只读 PVC 核对 37 个执行配置、42 个不同输入版本。RoboTwin 的 100 个 Easy / Hard 条目和 ManiSkill 的 26 组 PPO 检查点通过文件核查。12:35，正式 Helm 修订 36 在 29.64 秒内完成滚动更新，两个 API、两个调度器和原 Web 副本就绪，接单队列开放。

12:32 起，SeaweedFS 将正式集合的对象写入返回为 HTTP 500。主卷的 160 个槽和评测扩展卷的 256 个槽均已分配，每槽 512 MiB。此时 data2 文件系统仍有约 2.4 TiB 可用。RoboDojo 的 38,418,963,048 字节归档已确认前 1,536 段，共 12 GiB。另一次 PickCube 预检写入也收到 500。原有 PickCube 轨迹元数据按版本读回 192,132 字节，SHA-256 与登记值一致。

RoboTwin π0.5 的完整素材资格任务在正式 Pod 内产出了成功结果。写回 data2 时遇到同一容量限制，未取得可供会员选用的 READY 资格。12:52 已通过模型服务取消本次验收任务，调度账本确认 Pod 与资源回收完成。

12:55，正式站的两份固定 ManiSkill PPO 策略镜像分别从实际只读卷载入 25 组和 1 组权重。对 26 组逐组核对权重张量、执行确定性 CPU 前向，并检查动作维度、数值有限性与重复运行一致性。输入为按各配置形状构造的测试观测。新 PPO 回合、RoboTwin Hard/Easy 及 RoboDojo 新场景的原生结果、录像和公网点击计时仍待验收。

正式 API 两次验证了错误选项会在 GPU 入队前返回具体原因。原始 `twin test` 配历史 Easy 模型时，0.302 秒返回闹钟 Hard 所需的 `assets/background_texture`。对齐积木种子 1 配叠碗精简包时，0.225 秒返回完整包要求。两次均为 HTTP 409，预检任务账本增量均为 0。计时包含集群管理客户端的往返。

项目已保存两个小型验收方案，均可在正式站查看。[RoboTwin 闹钟 Hard 与按铃 Easy，各 1 回合](https://sim.agtaguero.win/#/evaluation/protocols?plan=pp-5ccfe566743345368a26053e1f4e503f) · [RoboDojo 对齐积木，场景种子 1](https://sim.agtaguero.win/#/evaluation/protocols?plan=pp-e0ca6369cbe04fae89e9772bb9168379) · [原始 twin test](https://sim.agtaguero.win/#/evaluation/protocols?plan=pp-98dea9dba1e3408d8bab8d46b87d6be1)

## 复核单个场景包

在源码根目录运行以下命令，第二个参数指向已按版本展开的 `source` 目录。脚本核对固定清单、路径、大小及协议所需的场景输入。发布时另行核对 data2 对象的完整内容摘要和只读挂载身份。

```bash
python scripts/validation/verify_evaluation_scene_coverage.py robotwin-native/serial-easy-hard-v4 "$ROBOTWIN_SOURCE_REPLICA"
```

代表回合的完成情况和任务成功率分别记录。历史版本的正式原生回合见[此前的评测接入验收](single-node-formal-evaluations-20261130.md)及[预热与首动作验收](single-node-formal-evaluation-startup-20261201.md)。

发布大包前在现有正式集群上下文查询对象服务的逻辑容量，并与 data2 的实际磁盘余量一同核对。此次修复的预演为 data2 新增一个 128 GiB、256 槽的独立卷服务。原有数据和服务进程可继续提供读取。

```bash
df -h /mnt/data2
echo 'volume.list -v=0' | kubectl -n sim-launch-preview exec -i launch-preview-objects-0 -- /weed shell -master=127.0.0.1:9333
```

本次实现基于 `636a5774`。完整软件回归有 9,807 项通过、46 项跳过、26 项按原生标记另验，唯一失败为新增文档尚未进入导航。补上导航后文档专项 4 项全过，92 份 Markdown 的链接均能解析。本次变更涉及的 Python 文件通过 Ruff 检查。
