# 本地模型注册、训练与评测 · v0.9

> 历史说明：0.11 已收敛为五套机器人基准，前期控制任务与倒立摆训练入口已移除。当前安装及目录以[五套基准接入说明](benchmarks.md)为准；下文保留早期实现和验收证据。
当前链路面向 MuJoCo `InvertedPendulum-v5` 的真实连续控制基线：外部 NumPy CEM 训练器通过 gRPC 向原生环境采样，更新参数并导出 safetensors；平台验证检查点后，由独立策略进程参与固定留出用例评测。它不具备 VLA、多模态或通用机器人策略能力，也不是完整集群 V1。

## 在工作台中使用

先按[本地开发说明](local-development.md)运行 `./scripts/setup/setup_local.sh` 和 `./scripts/run_local.sh`，打开 [http://127.0.0.1:8080](http://127.0.0.1:8080)。

1. 进入“模型与训练”，填写名称和训练参数，点击“启动真实训练”。默认 10 次迭代、每轮 16 个候选、每候选 2 个回合、seed 42；墙钟预算 600 秒、原生环境步数预算 100000。
2. 查看真实训练日志、迭代回报与采样证据。训练后的检查回报使用训练种子，仅用于学习过程诊断；不作为正式评测成绩。
3. 训练正常完成后，平台校验报告与权重来源，再自动注册检查点。也可导入符合下文格式的已有 safetensors 文件。只有 `READY` 模型能够评测，`REJECTED` 模型保留错误和验证信息。
4. 选中模型，选择是否预览/录像，点击“启动模型评测”。运行详情展示每回合结果、固定协议评分及视频；模型卡片可以下载权重、模型清单和验证报告。

少量迭代或有限预算不保证学出高分策略。初始化、优化或依赖出错会失败，不能用预先写入的权重、空轨迹或常量动作替代真实训练。

## 固定评测协议

| 字段 | 当前值 |
|---|---|
| 协议 ID | `inverted-pendulum-baseline.v1` |
| 任务/后端 | Gymnasium `InvertedPendulum-v5` / MuJoCo |
| 模型算法 | `linear-tanh-v1` |
| Policy IO | `inverted-pendulum-state-v1` |
| 案例 | 10 回合，`case-100000` 至 `case-100009` |
| 随机种子 | `100000–100009`，按回合递增 |
| 控制步数 | 每回合最多 200 步 |
| 成功定义 | 执行满 200 步，且期间没有原生 `terminated` |
| 成功率分母 | 固定 10 个案例 |

这是平台定义的 `survival_to_horizon` 指标，不能称为 Gymnasium 官方 success 指标。原生 reward、步数、termination/truncation 同时保留。策略服务已接受但执行失败的命令记为该案例 `POLICY_ERROR`、成功为 false；其失败仍计入分母。无法恢复的传输/进程故障使整个运行失败，不把剩余案例填充成成功。

控制面复核模型、权重、manifest、协议和 policy epoch 身份，并核对案例种子、回合成功条件及汇总。训练种子全部小于 100000，与上述留出案例分开。当前训练完成不触发自动评测，用户需明确启动模型评测。

## 进程与 RPC 边界

```mermaid
flowchart LR
  subgraph T[训练]
    CEM[独立 CEM 训练进程] <-->|训练四 RPC| Native[独立 MuJoCo 环境进程]
    CEM --> Weights[safetensors 与训练报告]
  end
  Weights --> Validation[独立检查点验证进程]
  Validation --> Registry[SQLite 模型注册记录]
  subgraph E[正式评测]
    Policy[独立策略进程] <-->|策略五 RPC| Eval[独立原生环境与评分进程]
    Eval --> Result[案例结果与原生录像]
  end
  Registry --> Policy
```

训练环境实现 `DescribeShard`、`Reset`、`Step`、`GetCommandResult`，使用 loopback 临时端口、Bearer metadata token 和任务/worker epoch 隔离。接收的命令有严格 sequence、重复请求缓存与冲突检查；丢失响应先查询结果，不能再次推进同一个物理 transition。DONE 环境不自动 reset，下一回合必须显式 Reset。CEM 当前只使用一个原生环境槽；另有两个独立 CPU 槽的 batch/mask/subset-reset 回归，不代表 GPU batch 训练已完成。

策略进程实现 `Describe`、`OpenEpisode`、`Act`、`GetActionResult`、`CloseEpisode`。环境进程传递 float32 观测、接收动作，再推进物理状态，不读模型权重。训练器不导入 Gymnasium/MuJoCo；策略进程不推进环境。训练和评测共用 `linear_tanh_action`，以减少 PolicyIO 语义差异。

本地控制面仍是一个 FastAPI 进程，使用独立队列和子进程组管理执行，不包含多节点调度、生产认证/租户隔离或集群配额控制。

## 检查点格式和产物

当前仅接受 **1 MiB 以内**的 safetensors 文件，包含恰好两个有限 float32 张量：

| 张量 | 形状 | 含义 |
|---|---|---|
| `W` | `[1, 4]` | 原生四维状态的线性权重 |
| `b` | `[1]` | 偏置 |

策略计算 `action = 3 × tanh(W @ observation + b)`，输入为 `proprio: FLOAT32[4]`，输出为 `command: FLOAT32[1]`，动作范围 `[-3, 3]`。这是状态控制策略，没有图像编码器、语言输入、历史窗口或动作 chunk。可用 `safetensors.numpy.save_file({"W": W, "b": b}, path)` 导出自己训练得到的同格式张量；不接受 pickle、任意 Python 模块或模型路径反射。

平台生成 manifest，记录模型 ID、名称、算法、任务、IO profile、`weights_sha256` 和训练来源。manifest 用排序键、紧凑 JSON 计算 SHA-256。独立验证器检查张量类型/形状/有限值、哈希及固定观测的 golden 动作；验证报告保存在 `validation.json`。导入文件仅声明 `user_import`，不会伪造平台训练来源。

真实训练还生成 `training.json`、`training-progress.json` 和 `golden.json`，包含候选回报、迭代参数变化、实际 transition 数、训练种子、进程身份及最终权重 SHA。控制面核验报告与本任务配置、RPC epoch、环境 endpoint 和权重字节一致后才发布。每个训练任务在提交时冻结执行配置摘要、Python/依赖版本和训练代码哈希；启动与发布前再次检查，变化会使任务失败，需重新创建。

默认存储位置：

| 路径 | 内容 |
|---|---|
| `.local-data/models.sqlite3` | 模型与训练任务状态 |
| `.local-data/models/<model_id>/` | `weights.safetensors`、`manifest.json`、`validation.json` |
| `.local-data/training/<job_id>/` | 冻结配置、原生训练日志、训练与采样报告 |
| `.local-data/runs/<run_id>/` | 评测 spec、日志、结果和媒体 |

模型下载端点只开放 READY 模型的三种登记产物，并核对权重/manifest 摘要。私有 RPC token、ready 文件和任意目录路径不开放下载。训练报告可从任务详情 API 获取；媒体规则见[可视化说明](visualization.md)。

## HTTP 使用示例

创建真实训练任务，返回的 `id` 是训练任务 ID：

```bash
curl -sS http://127.0.0.1:8080/api/training/jobs \
  -H 'Content-Type: application/json' \
  -d '{"name":"CEM 基线","iterations":10,"population":16,"episodes_per_candidate":2,"seed":42,"max_wall_seconds":600,"max_env_steps":100000}'
```

查询任务 `GET /api/training/jobs/{job_id}`。状态为 `succeeded` 后取其 `model_id`，创建固定评测：

```bash
curl -sS http://127.0.0.1:8080/api/evaluations \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: my-checkpoint-evaluation-1' \
  -d '{"model_id":"替换为返回的模型ID","capture_mode":"video"}'
```

评测返回运行 ID，随后查询 `GET /api/runs/{run_id}`。相同评测 idempotency key 和内容返回原运行；变更内容应使用新 key。训练创建接口没有该幂等协议，重复 POST 会建立新任务。

已有检查点通过 JSON 字段 `name`、`weights_base64` 上传到 `POST /api/models`。例如，从根 `.venv` 运行以下 Python 代码，替换为已有训练文件：

```python
import base64
from pathlib import Path
import httpx

weights = Path("checkpoint.safetensors").read_bytes()
response = httpx.post("http://127.0.0.1:8080/api/models", json={
    "name": "导入的线性策略",
    "weights_base64": base64.b64encode(weights).decode("ascii"),
}, timeout=40)
response.raise_for_status()
model = response.json()
print(model["id"], model["status"], model.get("error"))
```

HTTP 201 表示注册记录已创建，仍应检查 `status` 是否为 READY。可用以下地址下载已验证产物：

- `GET /api/models/{model_id}/artifacts/weights.safetensors`
- `GET /api/models/{model_id}/artifacts/manifest.json`
- `GET /api/models/{model_id}/artifacts/validation.json`

全部请求字段和范围见[本地 OpenAPI](http://127.0.0.1:8080/docs)。

## 取消、时限和恢复

训练 API 接受 1–20 次迭代、4–32 个候选、每候选 1–4 个回合，墙钟预算 30–3600 秒、采样预算 1000–500000 个真实 transition。为预留训练种子范围，必须满足 `seed + (iterations + 3) × episodes_per_candidate < 100000`。环境每回合最多 200 步，达到上限显式 truncated。

`POST /api/training/jobs/{job_id}/cancel` 取消训练；`POST /api/runs/{run_id}/cancel` 取消评测。控制面停止所属进程组，Linux 子进程另有父进程死亡信号保护。取消及失败保留已有日志和诊断，不继续参数更新，不自动发布检查点。检查点 READY 与任务 succeeded 同事务提交：取消先提交则模型拒绝发布，成功先提交则后续取消返回已完成状态。

墙钟/采样超限、非零子进程退出或身份核验失败均不进入成功态。验证器单次运行有 30 秒上限；环境/策略启动和 RPC 恢复也有界限。停止服务或重启不会自动重放未完成的训练和评测，持久化记录保留以供诊断，新尝试需要重新提交。当前没有 checkpoint resume、断点续训或跨机器 failover。

## 实测与边界

[validation/validation-models.json](validation/validation-models.json) 摘录已保存的真实 HTTP 执行：10 轮 × 16 候选 × 2 回合训练，34579 个原生 transition、10 次参数更新，训练检查均回报从 26.0 到 199.5；同一注册权重的独立评测完成 10 个留出案例、2000 步，均回报 200、平台成功率 1.0。它证明这次连续控制基线运行，不能推广为其他种子、模型或任务的保证。

[原生参考对照](validation/validation-model-reference.json) 比较了同一检查点的直接原生 Gym 循环和已记录 gRPC 评测：10 回合结果一致，第一回合保存的 201 个状态样本一致。该 QA 对照共用已验证的策略数学实现，不是独立模型算法实现，也没有逐像素比较视频。

原 HTTP 证据发生在后续取消/产物验收加固之前，保留其原始 ID 和内容；加固后另在宿主执行 `tests`，**97 passed，21.28 秒**，含真实原生训练、缓存重放不重复推进、取消提交边界、报告/权重错配拒绝、冻结身份漂移拒绝和正式评分验收。不把早先记录改写为新的整链路复跑。

加固后还通过工作台 UI 实际提交并完成了完整链路：训练 `4643b0bfd95b4bf5` → 新模型 `e5b4c27bee2546b7` → 录像评测 `fac5bd044b7e40ed`。只读核对 SQLite 与产物确认训练 `execution_binding` 已保存，训练报告/注册权重/模型清单与冻结评测身份一致；34579 个原生 transition、10 次更新使训练检查回报由 26.0 升至 199.5，10 个留出评测回合均完成 200 步、回报 200。生成 10 段 640×480、20 FPS 录像，每段 161 帧、8.05 秒；首段文件另经 FFmpeg 完整解码通过。浏览器实际播放检查记录 `readyState=4`、`error=null`、`paused=false`，[UI 录像截图](assets/workbench-model-video.png)保留了本次评测页面。新证据追加在 `validation/validation-models.json` 的 `post_hardening_ui`，早期记录保持不变。

LIBERO-10 目前支持 10 个任务的原生环境检查，初态索引 `0–49`，不接收此倒立摆线性模型作为机器人模型评测。Isaac Lab 原生 Cartpole 的 PhysX/Newton 环境检查与录像已另行通过验收，它不接收此倒立摆模型作为策略评测。机器人可移植任务、合成数据生产与完整集群 V1 仍在实现范围之外。
