# 固定环境修复与双卡执行（2026-11-14 至 2026-11-15）

基点为 `main@8f38207`，独立分支 `codex/runtime-gpu-repair`。不依赖另一分支
`codex/mimicgen-bindings`。本轮未完成原生验收时保留 WIP，不快进主线。
具体检查、故障与清理计量见
[专项记录](validation/validation-runtime-gpu-repair-20261115.json)。

## 依赖与安装边界

[`dependency-profiles.json`](../config/runtime-specs/dependency-profiles.json) 固定兼容
版本并逐条列明上游冲突；检查器核对完整包声明，声明变化或新增冲突都会失败。
不改第三方 METADATA，也不将范围检查通过称为原始 pip check 全通过。

| 环境 | 实际修复及范围 |
| --- | --- |
| generation-robocasa-mimicgen | 保留 Tianshou 所需 protobuf 3.19.6，改用兼容的 TensorBoardX 2.5.1，补 chardet 7.7.0；安装文件全部解除缓存硬链接。 |
| generation-maniskill | 保留 mplib 的 NumPy 1.26.4、SciPy 1.15.3；固定 OpenCV 4.11.0.86、contourpy 1.3.2，避免 NumPy 2 依赖。安装入口同步固定。 |
| robocasa / generation-robocasa | 仅仿真及原生回放，未安装 tianshou 0.4.10、lerobot 0.3.3 的训练栈；这两项缺失明确计入例外。 |
| policy-robodojo-pi05 | 保留官方 LeRobot 0.4.4；推理经 checkpoints 间接导入 data_loader，不能移除。Rerun 0.22.1 兼容 OpenPI 的 NumPy <2，与 LeRobot 查看器 >=0.24,<0.27 声明存在例外。训练和查看器不在本轮推理验证范围。 |
| robodojo | IsaacLab 固定 Starlette 0.49.1；配套 FastAPI 0.121.3、annotated-doc 0.0.4。IsaacSim kernel 固定 FastAPI 0.115.7 与之无法同时满足，单列兼容覆盖；HTTP 检查通过仍须验证原生启动。 |

MimicGen 的 robomimic 训练精确约束（NumPy 1.23.2、Torch 2.0.1、torchvision
0.15.2、diffusers 0.11.1）与现有 RoboCasa 生成主栈冲突，仍是明确例外。
固定上游源码及 Torch/JAX/CUDA 主版本保持原样。CPU 构建、转换环境继续保留；
MuJoCo 原生 CPU 物理不会因为安装 CUDA Torch 而自动迁移到 GPU。

```bash
.venv/bin/python -B scripts/setup/check_runtime_dependencies.py --root "$PWD"
# 在宿主确认环境空闲后，为每次修复使用全新 journal：
.venv/bin/python -B scripts/setup/apply_runtime_profile.py \
  --root "$PWD" --environment generation-maniskill \
  --journal "$PWD/.local-data/maintenance/runtime-repair-new"
```

安装器先解析本地缓存，确认缺失才访问官方 PyPI；采用 copy 安装，保留逐文件
摘要、原包恢复归档及安装输出。范围检查不替代原生仿真或模型前向。

两个 Kit 扩展 `omni.kit.pip_archive-0.0.0+69cbf6ad.lx64.cp311` 和
`isaacsim.asset.importer.urdf-2.4.31+107.3.3.lx64.r.cp311` 已从 runtime-home
移入 RoboDojo 自身环境的 `isaacsim/kit/data/Kit/Isaac-Sim/5.1/exts/3/`。
同文件系统重命名保留字节和内部相对库链接，不制造另一份安装副本。
`scripts/setup/materialize_robodojo_kit.py` 提供先计划、再凭摘要执行的入口。
目录摘要一致不代表 Kit 已实际加载这两个指定版本；原生复验仍需确认版本和路径。

## 双卡调度

每个本机数据根最多配置两张卡，配置时把 NVIDIA 序号绑定到完整 UUID。每卡一个
租约，子进程单独设置 `CUDA_VISIBLE_DEVICES=<UUID>`，进程内使用 `cuda:0`。
父进程不改全局环境。任务保存 UUID、租约与 fencing token；继承锁的子进程
尚未退出时，卡槽不会提前释放。旧租约数据库在取得所有权后事务迁移。

目前白名单是 ManiSkill 环境检查、原生 PPO 评测和官方 PPO 生成。
其他原生基准、外部模型服务仍全局排他。CUDA 可见性不能直接证明 Kit/Vulkan、
MuJoCo/EGL 的渲染隔离；[NVIDIA 设备枚举说明](https://docs.omniverse.nvidia.com/dev-guide/latest/linux-troubleshooting.html)
解释了这个区别。白名单的完整物理双卡验收状态以专项记录为准。

ManiSkill 默认使用 PhysX CUDA，显式 `physx_cpu` 仍保留；其他基准沿用原生固定
后端。安装入口默认 CUDA，`setup_maniskill.sh --cpu` 保留 CPU 安装。
GPU 不可用时报告错误，不静默切换物理后端。

GPU 池默认关闭，旧数据根保持串行。完成双卡复验且平台空闲时配置：

```bash
curl --fail-with-body -X PUT http://127.0.0.1:8080/api/execution-capacity/config \
  -H 'Content-Type: application/json' -d '{"cpu_slots":1,"gpu_devices":[0,1]}'
```

`gpu_devices:[1]` 选择单卡，`[]` 恢复串行；省略该字段保留原配置。更改配置
要求没有运行或等待任务。GPU 发现容忍另一张卡输出错误行，但只接纳完整 UUID、
容量可读、空闲显存至少 2048 MiB 且 `gpu_recovery_action=None` 的卡。
Reset、Reboot、N/A 或未知恢复状态均阻止新租约。可枚举不等于可运行。

这只是同一个数据根的本机预算，不是跨数据根/主机的全局锁；外部 GPU 作业须
另外协调。2048 MiB 是轻量入口门槛，不是大模型的容量保证。

```bash
# 平台和其他 GPU 作业空闲时运行；每次使用全新 output。
.venv/bin/python -B scripts/validation/validate_gpu_execution_capacity.py \
  --runtime-root "$PWD" --devices 0 1 --engine maniskill \
  --output "$PWD/.local-data/validation/gpu-capacity-new"
```

验证使用独立数据库与真实 CUDA/PhysX/RGB 子进程，核对 UUID、时间重叠及退出后
卡槽归零。`--devices 1 --engine torch` 可单卡诊断；报告明确区分单卡检查与
`dual_physical_gpu_validated:true`，不代表基准成绩或模型准入。

## 故障与接续

11 月 14 日 GPU 0 的 Xid 79 故障发生在本轮修改之前。用户授权的单次重置被
`sudo` 密码要求阻止，未实际执行，也未结束桌面会话。11 月 15 日重启后两卡
恢复可读，但在 13:51:25 原生启动负载下 GPU 0 再次 Xid 79 掉线；两卡随后均
被驱动标记 `Node Reboot Required`。本轮未继续重置、重启或尝试 GPU 0 负载。

重启清除了 `/tmp/sim-runtime-gpu`，已从 `fee1f67` 和持久安装日志恢复到
`.local-data/worktrees/runtime-gpu/`。该工作区仅用于未完成任务，完成合入后清理。
另一个失效 `/tmp/sim-mimicgen-bindings` 登记及其分支不属于本任务，未修改。

后续先处理硬件/驱动稳定性，再运行双卡验证；RoboDojo 要确认指定扩展版本、
GPU 原生启动与步进；π0.5 补 seed 2 配对前向；MimicGen 使用当前输入重新验证。
保留现行 pending_revalidation 门禁，不用旧任务或模型成绩代替本次验收。

迁移检查点 `checkpoint/2026-11-14-before-runtime-gpu-repair` 不包含忽略数据。
包回滚材料、Kit 迁移日志及所有本轮结果在
`.local-data/maintenance/runtime-gpu-repair-20261114/`；MimicGen 原环境保留在
`.local-data/runtime-isolation-backups/`。原生验证未完成前保留必要恢复材料。
Python 安装缓存、当前平台数据、正式源数据和有效验收证据不在本轮清理范围。
