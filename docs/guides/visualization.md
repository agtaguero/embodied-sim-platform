# 本地原生画面与视频回放

2026-10-22，版本 `0.8.0-local`。

本文的环境列表与实际验收结果属于历史版本。当前仅开放[五套机器人基准](../benchmarks/benchmarks.md)；旧 Classic Control、Physics Lab、Isaac Cartpole 等不再接受新运行，原有录像仍可回放。旧 Isaac 安装和资产已按[退役文件清理说明](../records/2026-11/project-layout-history.md#退役功能文件清理)撤除，构建缓存保留。

## 使用方式

创建运行时选择“画面采集”：

- 视频录制＋实时预览：默认选项，每回合生成独立 MP4。
- 仅实时预览：更新最新原生 RGB 帧，不生成录像。
- 不采集画面：保持原状态运行方式，避免渲染开销。

运行详情的“画面与回放”页显示最新实际画面。仿真按可用算力推进，预览约每 500 ms 读取最新帧，不承诺按墙钟实时播放所有帧。回合完成后可切换录像、拖动进度、调整 0.25–2 倍速或下载。历史未录制运行不会补造视频。

## 画面来源和时间

| 环境 | 真实画面来源 |
|---|---|
| Classic Control | Gymnasium 的 `rgb_array`，pygame |
| MuJoCo Locomotion / Physics Lab | MuJoCo 原生离屏渲染 / EGL |
| robosuite | 原生 MuJoCo `frontview` 相机 |
| ManiSkill | SAPIEN GPU/Vulkan 相机，原生 Color 图像读回 CPU；物理仍为 CPU |
| LIBERO-10 | 官方 agentview 相机，按参考方向翻转 |
| Isaac Lab Cartpole PhysX / Newton | 辅助原生 RTX 相机，保持任务原始状态观测与物理步进 |
| Isaac Sim 6.2 PhysX / Newton | 原生 RTX 相机、USD 光照与材质、Replicator RGB |

输出为 640×480、20 FPS、H.264 / yuv420p MP4，按模拟时间采样，低频控制间隔保持上一帧。一个完整片段包含初始画面，时长相对最终采样模拟时间可能多一帧（50 ms）。非 4:3 原始画面等比例缩放并留黑边，不拉伸。

Isaac 捕获使用 `delta_time=0` 且保持时间线回调，每次采集核对物理步数、模拟时间与刚体位姿未改变；初始化预热另记，录像和结果都在原生 Kit 关闭之前保存。两后端开启/关闭录像的 61 个轨迹点逐值相同。其他五个原生组合也完成了开启/关闭录像的状态轨迹对照。

## 产物与中断

每次运行的 `.local-data/runs/<id>/` 包含 `media.json`、`preview.jpg` 和 `episode-0001.mp4` 等片段。JPEG 和清单采用原子替换；MP4 完成编码后才加入清单。只提供已登记且完成的片段，支持 HTTP Range 拖动。取消和服务重启保留已经完成的录像，未封装临时文件不会显示为可回放视频。

单次运行限制最多 12,000 个采集/编码帧、256 MiB 媒体。超限或原生渲染失败会显式失败，不静默退成无画面成功。当前没有浏览器遥操作、自由相机控制、WebRTC 或多机视频服务。

## 实际验收

- 自动化回归：46 项通过，包含原生进程退出、编码失败、媒体预算、视频 Range、取消与文件边界。
- CPU：CartPole、Pendulum、MountainCar 的真实画面及录像/预览。
- 原生任务：HalfCheetah、MuJoCo Cube Drop、Panda Lift、ManiSkill PickCube/PushCube、Isaac PhysX/Newton Cube Drop。
- HTTP 全链路：7 个引擎/环境组合均完成提交、原生执行、JPEG、完整 MP4 解码、帧数与首尾画面变化、Range 请求检查。
- 浏览器：H.264 成功解码（640×480），实际播放与 0.25 倍速通过，机器人画面可见。

紧凑证据见 [validation/validation-media.json](../validation/validation-media.json)。当前可执行平台测试，并显式选择仍启用的基准检查媒体；旧脚本默认用例和 `--cpu-only` 包含退役任务，不用于当前目录验收：

```bash
.venv/bin/python -m pytest tests -q
.venv/bin/python scripts/validation/validate_media_http.py --benchmark libero --benchmark maniskill
```

该录像是环境检查的真实过程，并不表示随机策略完成了机器人任务，也不构成正式模型分数。

## v0.9 补充验证

LIBERO 的官方初态索引49已从前端提交并得到61帧真实机器人录像；倒立摆模型从前端训练、注册、评测后生成10个可回放片段。Isaac Lab 两个后端均经实际 HTTP 提交完成41帧录像、JPEG读取、完整H.264解码及Range拖动检查。最新回归为137项通过；v0.8的原始验收记录保持不变。

![LIBERO 原生机器人录像回放](../assets/workbench-video.png)
