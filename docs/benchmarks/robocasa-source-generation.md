# RoboCasa 官方示范重放

本文主体记录 2026-10-24 的历史来源与验收。当前目录包含该来源及另外 11 项
registry 回放；G2 独立环境下的全量重验进度以[独立进度](../progress/native-synthesis-progress.md)
为准，历史通过不替代当前执行身份的验收。

本单元接入 `PickPlaceCounterToSink` 的固定官方 human/pretrain/20250819 来源，
不代表 RoboCasa365 全覆盖。108 条示范共 22,410 条原始 float64 命令；
归档 88,647,680 字节，SHA256 为
`0d97a84e438e82fc40704e52ea52132d202387575fccd81ae1487030b8048ed5`。
登记在 `config/generation/robocasa-sources.json`。当前完整资产身份已通过 2 条小批、
20 条正式批与独立读回审计；只开放这一项配方。

源来自 RoboCasa 0.5.1、Robosuite 1.5.2、MuJoCo 3.3.1；当前运行使用固定
RoboCasa 1.0.1 源码、固定 Robosuite 1.5.2 和 MuJoCo 3.3.1。成功由当前
`PickPlaceCounterToSink._check_success()` 判定：物体位于水槽内且夹爪远离物体。
它是有限官方示范重放，不扩增场景，也不声称复现官方基准成绩。

## 命令与初态

源 LeRobot 动作列为 base x/y/yaw、torso、mode、末端平移三维、旋转三维、夹爪；
实际原生控制器需要末端六维、夹爪、base 三维、torso、mode。固定列置换
`[5,6,7,8,9,10,11,0,1,2,3,4]`，保持 float64 逐值不变，同时记录原始与实际提交命令。
本包所有 base/torso 输入为零、mode 为 -1，仅证明臂控制场景。

官方 `reset_to` 在首次加载模型前设置源 episode metadata，再恢复一次源 XML 与
time/qpos/qvel。运行时断言 Kitchen 的 `load_model_on_init=False` 且构造后
`sim=None`，禁止随机 bootstrap 场景。全程不再写入源状态。
每个原动作按当前 20 Hz 控制器执行一次，完成全部源命令后要求末态成功。
中途成功不提前截断；每步另存原生 success/done，数据集终止标记表示完整源重放结束。

源 T 个动作仅附 T 个状态，首段源时间差为 0.1 秒，其余为 0.05 秒；平台不猜测
缺失命令，也不强制匹配该源时间轨迹。新执行每动作 0.05 秒，原生物理步长 0.002 秒，
重新记录 T+1 状态和两个 128×128 RGB 相机。全部相机调用不得改变物理状态或时间。

## 依赖与准备

440 个源数据文件和 7,305 个逻辑模型资源名均由独立审计固定。除最终模型的
6,754 个资源，还包括首次 KitchenArena 构造所读的 441 个 XML、110 个 YAML，
共新增 5,163,840 字节；这些资源决定水槽内部区域等成功语义，不能只冻结最终网格。
静态清单覆盖 108 个源回合的 105 个 layout/style 组合，worker 预检不构造原生场景。
既有资源软链接保留，每个计划冻结实际解析目标摘要，worker 再验全部字节。
原生源码必须保持固定版本且无跟踪文件修改。Mesa 软件 EGL 设备、驱动文件与环境
一起冻结，实际 renderer 必须为 llvmpipe/Mesa；不自动改用 NVIDIA。

本机使用已有 `/home/byd/miniconda3/envs/robocasa`，通过新的被忽略入口
`.runtimes/generation-robocasa` 引用；旧 `.runtimes/robocasa` 和用户环境均保留。
归档必须先从登记的官方 URL 下载并保存，准备程序只接收登记来源和本地归档：

```bash
PYTHONPATH=. .runtimes/generation-robocasa/bin/python scripts/setup/prepare_robocasa_generation_source.py \
  --source-id robocasa-counter-to-sink-pretrain-20250819-bootstrap-v2 \
  --archive .cache/downloads/robocasa/generation-sink-20250819/lerobot.tar
```

安装在 `.local-data/source-replay/`，不进入 Git。worker 与目录预检不下载数据。
已安装来源不会被覆盖；归档路径穿越、非普通成员、外部 XML/plugin 和闭包摘要变化
均拒绝。独立发布后审计使用：

```bash
PYTHONPATH=. .runtimes/generation-robocasa/bin/python scripts/validation/validate_robocasa_source_replay.py \
  <独立验收目录中的数据集> --report <新的审计报告.json>
```

当前正式批 20／20 成功、0 拒绝，完整执行 4,142 条原始 float64 动作、103,550 个
实际物理步，保存 4,162 个 T+1 状态和 8,324 个相机观察样本。独立工具核对源动作、
初态、实际时钟、原生标记、RGB 和源家族；末态成功来自固定 worker 的原生谓词，
该读回工具不独立复算末态物理。见[正式验收](../validation/validation-generation-robocasa-source-20261024.json)。

旧 v1 的 2 条及 20 条轨迹曾通过动作读回，但初始化语义资产闭包不完整，
不用于当前门禁。v2 使用新安装 ID 和输出目录；旧 manifest、原始数据与报告原样保留。
来源归档、task、episode 家族键未变，重新安装不产生新来源家族。


## G2 独立回放环境补充（2026-11-11）

当前合成 worktree 使用 `.runtimes/envs/generation-robocasa`，不使用上文历史 Conda
入口。官方 `playback_dataset.reset_to` 的模块级导入还需要 LeRobot 数据集库；仅有
基础 RoboCasa 安装并不能证明该入口可调用。所需补充包固定在
[replay-imports.lock](../../config/runtime-specs/robocasa/replay-imports.lock)。
本次从本工作区已核验的 `lerobot-export` 分发包复制独立普通文件，逐文件比较 SHA256；
没有链接 site-packages、联网下载或改动评测环境。保留 NumPy 2.2.5、MuJoCo 3.3.1、
PyArrow 25.0.1 和官方仿真源码版本，仅替换不兼容的 fsspec 2026.9.0 为 2025.3.0。

该锁只覆盖官方回放导入所需的数据集接口，使用 CPU Torch 2.7.1、torchvision
0.22.1 和 LeRobot 0.4.4，不声称提供 LeRobot 的全部训练、机器人或可选硬件功能。
重建时在独立基础回放环境中以 `--no-deps` 安装该补充锁及完整列出的依赖，避免
全量 LeRobot 解析改写仿真数值库；优先复用锁定安装缓存。基础环境本身仍须按
`requirements.txt` 和固定官方源码建立。

导入检查须与生产 provider 相同，显式优先导入冻结的本工作区 RoboCasa／robosuite
源码，并核对实际 `module.__file__`；旧 editable 元数据的默认解析路径不代表
worker 的实际导入。CPU 导入通过不等于原生回放通过：环境调整后重新冻结计划、
经前端提交，并完成成功轨迹质检及官方 LeRobot 写入读回，才能形成新验收证据。
