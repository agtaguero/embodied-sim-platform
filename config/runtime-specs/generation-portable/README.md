# Portable Panda PushCube generation v1

`portable_panda_push_cube_v1` 是独立任务，不是官方 ManiSkill、LIBERO、RoboCasa 或
RoboTwin 任务的移植验收。机器人 ID 为 `panda_7dof_primitive_pusher_v1`：采用 Panda
七关节运动链和限位，以显式 capsule/sphere 近似连杆碰撞和惯性；末端是刚性矩形推板，
没有抓取、吸附或约束焊接。它不等于官方 Panda mesh、真实硬件动力学或已认证机器人。

共同定义位于 `local_platform/generation/portable/task.py`。MuJoCo 解析同一 MJCF
执行物理；Isaac Sim 6.2 使用该模型的质量、惯性、关节框架和几何创建 USD articulation，
仅 PhysX 推进物理。Isaac 路径中 MuJoCo 只计算 FK/Jacobian，不执行 `mj_step`。
两引擎都禁用机械臂自碰撞、对机械臂补偿重力，物体仍受重力、桌面及机械臂碰撞。
关节位置驱动的增益、力矩限制、armature 和被动阻尼一致。引擎求解器与接触数值算法
不同，不承诺逐帧一致轨迹或相同视觉风格。

任务是在平面上把 5 cm、80 g 方块沿对象参考系 X 方向推 16 cm。对象初始 XY 和 yaw
随机化；脚本使用 6D 阻尼 IK + 接近/推/保持阶段，在 20 Hz 提交七关节目标，每次推进
12 个 240 Hz 物理步。成功条件：末态物体 XY 距目标 ≤ 3.5 cm、实际位移 ≥ 9 cm、
高度 2.5 ± 2.5 cm、末速 < 0.12 m/s。这是已知空场景的专家脚本，不是通用避障规划器。

`SCRIPT_PLANNER` 从任务参数生成 Cartesian 目标；`DEMO_AUGMENT` 读取成功源示范的
Cartesian 目标，经源/目标对象参考系变换，重新求 IK 并在新场景中完整物理执行。扩增
使用独立随机流，因此相同用户 seed 也不会复制源场景。源 joint actions 不是回放命令。
当前目录只允许同引擎、同机器人、同控制语义的来源；没有宣称跨引擎数据迁移已验收。
这条扩增路径不是 MimicGen，不能推广为任意任务的扩增能力。

观测、实际状态与提交命令分开保存：`obs__joint_*`、原生 `obs__rgb_overview`、
`state__cube_*`、测量关节 FK 的 `state__tcp_position_m`、`command__joint_position_target_rad`
及 `command__ee_target_world_m`。坐标为米、弧度、右手 Z 向上世界系，四元数 `wxyz`。
T 条命令对应 T+1 个状态/RGB/仿真时间。RGB 为 160×120，每帧断言不推进物理；非空且
非恒定图像是发布门禁的一部分。平面全景相机在两引擎中共享位置、朝向和视场角。

## 安装和验证

本机 `.venv/bin/python` 已有 MuJoCo 3.16.0；保留的 `.runtimes/envs/isaaclab/bin/python`
是独立 Isaac Sim 6.2.0.0 完整快照（不是已清理的 `.runtimes/isaacsim-6.2`）。本实现不
修改它们、不重建退役评测入口。新机器可按需创建全新的环境：

```bash
bash scripts/setup/setup_generation_portable.sh mujoco
# Isaac 包较大；优先复用安装缓存，不复用/升级现有共享环境。
bash scripts/setup/setup_generation_portable.sh isaacsim
```

在已合入共同 dataset 模块的代码树执行，每次使用新的输出目录：

```bash
MUJOCO_GL=egl .venv/bin/python scripts/validation/validate_generation_portable.py \
  --engine mujoco --output-dir /tmp/portable-mujoco-script
MUJOCO_GL=egl .venv/bin/python scripts/validation/validate_generation_portable.py \
  --engine mujoco --source-directory /tmp/portable-mujoco-script/dataset \
  --output-dir /tmp/portable-mujoco-augment
OMNI_KIT_ACCEPT_EULA=YES .runtimes/envs/isaaclab/bin/python scripts/validation/validate_generation_portable.py \
  --engine isaacsim --output-dir /tmp/portable-isaac-script
OMNI_KIT_ACCEPT_EULA=YES .runtimes/envs/isaaclab/bin/python scripts/validation/validate_generation_portable.py \
  --engine isaacsim --source-directory /tmp/portable-isaac-script/dataset \
  --output-dir /tmp/portable-isaac-augment
```

每次输出新的 NPZ/JSON 数据集、逐候选状态、首尾 PNG 和 `validation.json`。脚本读取并
核对发布的数组摘要、T/T+1 对齐、原生成功、仿真步数、RGB 与零渲染物理步。安装成功
不代表原生验收成功。默认使用 GPU 渲染；MuJoCo 也已通过 Mesa EGL/llvmpipe 软件渲染
验收，可在安装了 Mesa EGL 的主机上设置 `PYOPENGL_PLATFORM=egl`、
`__EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/50_mesa.json` 和
`LIBGL_ALWAYS_SOFTWARE=1`（仍保持 `MUJOCO_GL=egl`），实际 renderer 名称写入 provenance。
Isaac 需要 NVIDIA GPU，并必须使用独立 worker 进程；
该进程应先保存结果再关闭 Kit。

上游依据：[Panda 运动链定义](https://github.com/ARISE-Initiative/robosuite/blob/master/robosuite/models/assets/robots/panda/robot.xml)、
[Isaac articulation API](https://docs.isaacsim.omniverse.nvidia.com/6.0.0/py/source/extensions/isaacsim.core.experimental.prims/config/python_api.html)。
