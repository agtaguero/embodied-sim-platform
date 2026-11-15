# 固定环境修复与双卡执行（2026-11-14 至 2026-11-15）

初始基点为 `main@8f38207`，独立分支 `codex/runtime-gpu-repair`，接续时已线性
更新到 `main@e3dc91e` 并重新完成验证。不依赖另一分支 `codex/mimicgen-bindings`。
此前因 GPU 故障保存的 WIP 已补齐本轮环境与双卡执行验证。
具体检查、故障与清理计量见
[专项记录](../../validation/validation-runtime-gpu-repair-20261115.json)。

## 依赖与安装边界

[`dependency-profiles.json`](../../../config/runtime-specs/dependency-profiles.json) 固定兼容
版本并逐条列明上游冲突；检查器核对完整包声明，声明变化或新增冲突都会失败。
不改第三方 METADATA，也不将范围检查通过称为原始 pip check 全通过。

| 环境 | 实际修复及范围 |
| --- | --- |
| generation-robocasa-mimicgen | 保留 Tianshou 所需 protobuf 3.19.6，改用兼容的 TensorBoardX 2.5.1，补 chardet 7.7.0；安装文件全部解除缓存硬链接。 |
| generation-maniskill | 保留 mplib 的 NumPy 1.26.4、SciPy 1.15.3；固定 OpenCV 4.11.0.86、contourpy 1.3.2，避免 NumPy 2 依赖。安装入口同步固定。 |
| robocasa / generation-robocasa | 仅仿真及原生回放，未安装 tianshou 0.4.10、lerobot 0.3.3 的训练栈；这两项缺失明确计入例外。 |
| policy-robodojo-pi05 | 保留官方 LeRobot 0.4.4；推理经 checkpoints 间接导入 data_loader，不能移除。Rerun 0.22.1 兼容 OpenPI 的 NumPy <2，与 LeRobot 查看器 >=0.24,<0.27 声明存在例外。训练和查看器不在本轮推理验证范围。 |
| robodojo | IsaacLab 固定 Starlette 0.49.1；配套 FastAPI 0.121.3、annotated-doc 0.0.4。IsaacSim kernel 固定 FastAPI 0.115.7 与之无法同时满足，单列兼容覆盖；HTTP 和原生 GPU 启动、步进均通过。 |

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
原生复验已显式加载这两个指定版本，核对实际路径，并完成 GPU 物理及渲染步进。
复验后逐文件摘要仍与迁移清单一致，旧位置不存在。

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

新数据根的 GPU 池默认关闭，旧配置不会自动升级。双卡复验通过后，在平台空闲时配置：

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
被驱动标记 `Node Reboot Required`，当时停止了后续 GPU 负载，未擅自重置或重启。

重启清除了 `/tmp/sim-runtime-gpu`，已从 `fee1f67` 和持久安装日志恢复到
`.local-data/worktrees/runtime-gpu/`。该工作区仅用于未完成任务，完成合入后清理。
另一个失效 `/tmp/sim-mimicgen-bindings` 登记及其分支不属于本任务，未修改。

用户随后要求维持双卡方案继续。本次接续检查两卡恢复状态均为 `None`，实际完成：

- 全量平台回归 8165 通过、8 跳过，前端构建通过。
- 20 个环境的声明范围依赖检查通过；原始上游声明仍有 5 个环境的 10 条明确例外。
- 两物理卡 CUDA 计算重叠 2.230 秒；ManiSkill CUDA 物理和 GPU RGB 重叠 1.992 秒。
- 真实平台 Manager 同时调度两条 PushCube 任务，逐 PID 核对实际 GPU UUID 与租约
  一致；两条任务均成功，各完成 2 个 episode，退出后租约为零。
- RoboDojo 在物理 GPU 1 上加载上述指定扩展，完成 5 步 GPU 物理及渲染，结果有限。
- π0.5 seed 2 的同模型 direct/WebSocket 输出和最终 RNG 完全一致，补齐本任务
  seed 0、1、2 的配对前向验证；不宣称完整 RoboDojo 任务成绩。
- MimicGen 使用当前 OpenDrawer 输入生成并验收 1 条轨迹，共 201 步，原生成功。
  这是依赖修复的环境验证，43 项完整正式生成验收仍为 `pending_revalidation`。

全部原生任务结束后两卡恢复状态仍为 `None`。这说明本轮执行成功，不保证 GPU 0
硬件长期稳定。继续使用双卡方案，若驱动再次报告故障，健康检查将阻止新租约。
本次报告保存在 `.local-data/maintenance/runtime-gpu-continue-20261115/`；历史故障
记录保持原样，未将旧失败改写为成功，也未放宽现行准入门禁。

迁移检查点 `checkpoint/2026-11-14-before-runtime-gpu-repair` 不包含忽略数据。
包回滚材料、Kit 迁移日志及所有本轮结果在
`.local-data/maintenance/runtime-gpu-repair-20261114/`。MimicGen 旧环境在原生验证
通过后逐文件核对现环境、安装缓存和回滚包，按清单退役；原配置另存精简恢复记录。
Python 安装缓存、当前平台数据、正式源数据和有效验收证据不在本轮清理范围。

## 合入与当前实例

完整实现已在 `09cf9807` 快进合入 `main`，主线目录冒烟 39 项通过，前端重新构建
通过。当前 `.local-data/platform/` 实例已启动并配置 GPU 0、1，验证任务全部退出，
卡槽为零。任务 worktree 和 `codex/runtime-gpu-repair` 已正常删除，另一 MimicGen
分支不动。此处仅在主线补精简收尾文档，按明确文件提交，不包含其他任务改动。

普通 fetch 受到已有无效 `refs/codex/turn-diffs/checkpoints` 引用影响；通过隔离裸
仓库核验远程 `main@e3dc91e` 是本地主线祖先，原引用未改动。自动审批拒绝向
GitHub 的初次推送，要求补充明确外部发布授权。用户随后明确授权推送 `main`，
已成功推送并核验远程 `f3201500`；本记录提交同样按该授权同步。最终 SHA 收据在
接续账本 `integration-final.json`。目标仅为既有 `origin` 的 `main`，未推送其他
分支或标签。
