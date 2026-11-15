# 本地平台验证记录

> 此页保留早期状态模式的验收快照。下面“尚未覆盖”描述的是当时范围，不代表当前版本。后续原生画面与录像见 [可视化说明](visualization.md)，LIBERO / Isaac Lab 见 [v0.9 验收](../validation/validation-v0.9.json)，公开模型与当前实测状态见 [VLA 集成说明](vla-models.md)。

验证日期：2026-10-22。所有以下仿真运行均为真实环境检查，未加载评测模型，不用于模型排行榜。

## 工作台与执行器

- React / TypeScript 生产构建通过；浏览器完成创建任务、查看实时日志、回合结果和观测轨迹。
- FastAPI 执行器测试 32 项通过，覆盖持久化、重启恢复、幂等提交、取消、运行时版本冻结、结果来源核验、残留子进程清理，以及原生关闭时的结果落盘和退出码保留。
- 服务仅监听本机 `127.0.0.1:8080`；硬件识别为 32 CPU 线程、RTX 4090 24 GB，驱动 595.99.02。

## 真实执行

| 环境 | 任务与配置 | 结果 |
|---|---|---|
| Gymnasium 1.4.0 | CartPole，脚本控制器，2 × 200 步 | 完成，平均回报 200；任务未定义 success |
| MuJoCo 3.16.0 | HalfCheetah，随机动作，2 × 100 步 | 完成，平均回报 -35.36346 |
| robosuite 1.5.2 / MuJoCo 3.3.1 | Panda Lift，随机动作，1 × 30 步 | 完成，原生任务 success 为 false |
| Physics Lab / MuJoCo 3.16.0 | Cube Drop，2 × 200 步 | 两回合落体接触检查均通过 |
| ManiSkill 3.0.1 / SAPIEN 3.0.3 | PickCube、PushCube，各 2 × 20 步 | 完成，CPU 状态观测；原生 success 为 false |
| Isaac Sim 6.2.0.0 / PhysX | Cube Drop，2 × 200 步 | 两回合均通过；物理设备 CPU，最终高度 0.25 m |
| Isaac Sim 6.2.0.0 / Newton | Cube Drop，2 × 200 步 | 两回合均通过；物理设备 `cuda:0`（RTX 4090），最终高度约 0.2499245 m |

ManiSkill 另通过浏览器提交 PickCube 2 × 20 步，结果成功落盘；相同种子的直接执行复测得到相同奖励及记录轨迹。单一通过案例不表示完整基准案例集或所有控制策略均已验收。

目录中其余 11 个开放任务均通过随机策略短运行检查，累计 11 回合、104 步：Pendulum、MountainCarContinuous、Ant、Hopper、Walker2d、Reacher、InvertedPendulum、Stack、Door、NutAssembly、PushCube。InvertedPendulum 在第 4 步触发原生终止，其余完成 10 步。因此四套原生 benchmark 当前公开的 15 个任务均已有真实初始化/重置/步进证据。

每次 HTTP 检查均核对冻结计划、解释器与包版本、结果来源和日志。紧凑机器记录见 [validation/validation-local.json](../validation/validation-local.json)；本机完整记录保存在 `.local-data/runs/`，不提交 Git。

## Isaac Sim 6.2 验证细节

Isaac Sim 两种后端均记录每回合 3 个预热物理步，之后再执行 200 个检查步。首个观测高度约 1.98365 m，配置创建高度为 2 m。不同解算器的微小数值差异按物理容差检查，不声称逐位一致。当前落体场景关闭渲染，不代表摄像机、视频或跨引擎机器人任务验收。

首次测试暴露了 Isaac Kit 完整清理之后 Python 退出的原生崩溃，平台正确标记为失败并保留日志。已改为先原子保存并输出结果，再按官方快速关闭路径退出；两个后端重跑后均以退出码 0 完成。成功运行 ID 分别为 `77e59d73fc0044a7`、`645b49fa79a84771`。

## 尚未覆盖

LIBERO 的固定任务资产和适配器尚未验收，页面保留不可执行的待配置入口。正式模型评测、图像/视频生成、Isaac Lab 机器人任务及集群部署不属于本轮已通过内容。

## 复查命令

```bash
.venv/bin/python -m pytest tests -q
cd apps/web && npm run build
```

端到端复查可在工作台选择上述任务及参数。安装和启动方式见 [本地开发说明](local-development.md)。
