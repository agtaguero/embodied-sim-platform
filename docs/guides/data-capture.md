# 原生示范采集

本文记录 Portable v1。原生 ManiSkill / RoboTwin 的 v2 控制语义和独立采集门禁见 [原生 benchmark 示范采集](native-data-capture.md)。

采集入口位于工作台侧栏“示范采集”。当前实现独立任务
`portable_panda_push_cube_v1` 的 MuJoCo 后端，沿用原生配方的可用性、运行身份和成功判据。
它不是 ManiSkill / RoboTwin 的多引擎迁移，也不控制真实机器人。

## 网页操作

1. 选择键盘/屏幕按钮或浏览器 Gamepad，指定场景种子、TRAIN/DEV 和 10–600 秒会话预算。
2. 点击“开始采集”。本机计算资源忙时会明确拒绝，等待当前评测/生成/训练结束后重试。
3. 键盘按住空格启用，W/S 控制世界 X，A/D 控制世界 Y，Q/E 控制高度；屏幕方向按钮按住即启用。
   手柄按住按钮 0（通常 A / ×），左摇杆控制 X/Y，右摇杆纵轴控制高度。映射随设备而异，先确认方向。
4. 将橙色方块推到绿色目标，松开方向并继续按住空格或“保持”按钮，让物体在原生物理中稳定。
   点击“结束并校验保存”。只有达到任务原生成功条件且 RGB 合格的示范才会发布。

每个输入包仅运行一个 0.05 秒控制步，内部执行 12 个 240 Hz 物理步。
松开启用键后不再推进物理；不存在服务器持续重放上一次速度的控制循环。
浏览器失焦会清空键鼠状态，手柄也仅在页面可见且有焦点时启用；检测到已连接手柄断开会取消会话。
离开采集页面会请求取消。
如果网络断开或页面崩溃，8 秒失联租约自动停止原生子进程并清理未发布轨迹。
服务端还独立限制 1–1200 控制步、10–600 秒、1–128 MiB，网页默认 1200 步和 96 MiB。
原生子进程创建环境前重新核对冻结的解释器、Python/包版本、生成与采集代码摘要；不匹配时拒绝启动。

## 数据与来源

保存的文件仍使用 `local-generation-episode.v1` / `local-generation-dataset.v1`，
可通过现有数据集列表、下载、回放和训练读取器访问。它包含 T+1 帧真实 RGB 和测量状态，
T 个实际关节目标、笛卡尔目标、设备速度请求和设备序号，另有奖励、终止标志与仿真时钟。
设备速度请求与实际关节命令、测量状态分别保存，不将指令冒充观测。

清单 `quality_origin=native_teleoperation` 区分采集与脚本生成、导入声明。
episode 的 `device` 标明 `keyboard_mouse`、`gamepad` 或 `external`；外部输入方法标为
`EXTERNAL_DEVICE_INPUT`，键鼠/手柄标为 `HUMAN_TELEOPERATION`。
这表示所选输入通道，并不是对真实操作者身份或设备真实性的认证。
原生成功、引擎版本、RGB 来源、任务/配方/采集代码摘要同时记录。

采集发布与生成/导入/删除共用 `GenerationService.lock`，保留源家族指纹和 TRAIN/DEV 划分。
已有源家族不能跨划分发布。已发布数据集独立保存，不随会话取消或服务重启删除。
如果完整轨迹已经写出，但发布因身份变化、划分冲突或磁盘故障失败，会话标记 `failed`，
返回 `recovery_directory` 并保留该完整候选；服务重启也不自动删除。恢复发布前仍需重新校验身份、来源和完整性，
保留候选不会开放未验收能力。正常取消、失联、失败示范和未写完的输出按会话清理。
成功采集的数据保留 portable 扩增所需的场景参考系与末端目标，可作为同引擎扩增的源数据；
创建扩增计划仍执行现有门禁和源数据校验。

## 外部设备与 VR 协议

`GET /api/capture-options` 返回当前任务可用性、协议、世界参考系和速度范围。
创建 `POST /api/capture-sessions`，请求示例：

```json
{
  "recipe_id": "portable.panda_push_cube.mujoco.script_planner.v1",
  "device": "external",
  "seed": 42,
  "split": "TRAIN",
  "max_steps": 600,
  "max_wall_seconds": 300,
  "max_bytes": 100663296
}
```

创建响应给出 `id` 和随机 `token`。后续请求携带 `X-Capture-Token`；凭证不写入公开会话摘要，
磁盘仅存 SHA-256。不可将 token 放进 URL、日志或共享链接。

`POST /api/capture-sessions/{id}/input`：

```json
{
  "protocol": "local-capture-input.v1",
  "sequence": 1,
  "deadman": true,
  "velocity_m_s": [0.06, 0.0, 0.0]
}
```

- 输入为机器人基座原点、右手 Z 向上世界参考系中的笛卡尔速度，单位 m/s；每轴绝对值 ≤ 0.1，模长 ≤ 0.15。
  当前控制固定末端姿态的三维平移，不包含旋转、抓夹、双臂或真机指令。
- `sequence` 从 1 开始连续递增，包括未启用的空闲包；最近一包的完全相同重试只返回状态，不重复物理。
  其他重复或跳序包会拒绝，状态响应返回当前已接收序号。调用者应串行发送输入并等待确认。
- `deadman=false` 不推进物理。`deadman=true` 与零速度可用于让物体稳定。
  目标工作空间为 X [0.15, 0.75]、Y [-0.4, 0.4]、Z [0.025, 0.5] 米；IK 不可达时拒绝该输入。
- 无输入时每秒 `POST .../heartbeat`；`GET ...` 只读取状态，不续租。`POST .../finish` 校验并保存，
  `POST .../cancel` 停止清理；取消可重复调用。接口返回即时 JPEG 预览、测量状态、步数和目标位置。
- 连接、步数、时间或内存预算耗尽会结束会话。未通过成功判据的结束操作标记 `rejected`，不发布失败示范。
- VR 适配器需要自行完成标定、参考系变换、速度限制、手柄启用开关与断联检测；当前仅实现协议入口，
  未连接或验收 VR、实物手柄、真机设备。禁止将该仿真接口当作真机安全控制器。

## 验证与边界

CPU 回归覆盖门禁、计算锁、死手开关、连续序号、重试、预算、T+1/T 对齐、来源标记、
发布时身份变化、取消/失联及重启清理。自动原生验收脚本使用明确标记为 external 的测试输入，
在隔离目录运行真实 MuJoCo/RGB，不是人工或硬件操作验收：

```bash
SIM_PLATFORM_RUNTIME_ROOT=/home/byd/Projects/sim-platform \
PYTHONPATH="$PWD" /home/byd/Projects/sim-platform/.venv/bin/python \
  scripts/validation/validate_data_capture.py \
  --data-dir /tmp/new-capture-validation \
  --report /tmp/capture-validation.json
```

数据目录必须尚不存在。运行需要当前 portable MuJoCo 配方已验收，以及可用 EGL 渲染设备；
GPU 验证需要与其他任务串行。精简证据见 [采集验收记录](../validation/validation-data-capture-20261024.json)。
本轮无可连接的浏览器自动化 surface，因此网页通过 TypeScript/Vite 构建，未将它计为真实浏览器交互或实物设备验收。


### 2026-10-25 当前身份重新验收

状态刷新与原生 float64 保存修复合入后，冻结 `c9976f2` 以在线默认 EGL/NVIDIA
绑定完成新的小批 2／2 和独立正式批 20／20。每条包含 120 个真实控制输入、
1,440 个物理步、121 帧 RGB；22 个种子、源家族和初态互不重复。历史小批与
旧同帧审计失败记录原样保留，本轮不拼接历史轨迹。三项既有原生采集门禁逐值保留，
新增 Portable 的独立采集准入；生成配方和执行代码身份未改变。

验收记录每次 HTTP 输入与状态响应，以原始 float64 值核对保存数据、首个目标积分
和重复包不推进物理。独立审计直接向 MuJoCo `MjData.ctrl` 提交保存命令并重放，
逐帧检查 FK、物体状态、重放时钟及原成功条件；另以独立 NumPy 运动链核对
全部 2,640 条关节命令与笛卡尔目标，最大残差 0.386 mm，低于原生 8 mm 阈值。
四元数动力学重放最大误差为 `1.33e-15`，其余主审计状态项在本批中一致。

重放复用已审阅的模型 XML 与初始 IK；保存的时钟为 50 ms 排序时间，实际物理时钟
由运行时守卫及独立重放检查，并非另有现场时钟采样。RGB 检查为保存帧读回，
不宣称独立重新渲染。设备型号记录于 provenance，未单独纳入采集执行身份。
22 次取消清理和 22 个扩增源 READY 计划通过，但本单元未执行扩增，也未验收
实物键鼠、手柄、VR 或人工操作者。完整回归 1,252 项及前端构建通过。

完整命令、预算、摘要与证据边界见
[Portable 采集重新验收记录](../validation/validation-portable-capture-refresh-20261025.json)。
新批次使用 `validate_capture_batch.py --task portable_panda_push_cube_v1`，先以
`--count 2` 完成小批并运行 `audit_portable_capture.py --count 2`，再使用独立目录
执行 `--count 20` 与对应审计。目录必须尚不存在，GPU 与其他原生任务串行。
