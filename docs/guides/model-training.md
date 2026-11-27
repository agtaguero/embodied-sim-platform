# K3s 最小模型训练

数据集详情的「K3s 最小模型训练」使用当前数据集已有的 LeRobot v3 导出编号。
先检查输入，明确选择数值 `observation.*` 与 `action` 字段，再设置优化步数和学习率。
当前训练器是 CPU 行为克隆 MLP，不包含视觉编码器，不授予模型执行资格，也不代表任务成功率。
只接受包含平台来源记录、官方 0.4.4 读回已通过的 v3.0 ZIP，以及全部属于 TRAIN 的轨迹。
拒绝特权状态、下一帧观测、图像输入、混合机器人合同和非有限值。动作保持导出的原始控制单位及顺序。

输入固定为数据集摘要、导出编号、ZIP 长度和 SHA-256、源 artifact revision 与 VersionId。
Worker 从同一份 ZIP 经官方 reader 读取数值列，检查 episode 和帧数，在训练数据内计算观测均值与标准差。
网络为 Linear–Tanh–Linear，使用 Adam 和 MSE；页面默认批大小 32、隐藏维度 32、种子 7、学习率 0.001、20 步。
步数范围 1–1000，显式观测总维度不超过 512。ZIP 最多 128 MiB，展开最多 512 MiB、2048 个条目。

## 部署与运行合同

Control 和 Web 使用包含训练入口的同一候选源码。`cli.lerobot_train` 是固定镜像 handler，
使用 `config/kubernetes/images/Dockerfile.platform` 的 `cpu-data` 目标中已锁定的
`.runtimes/envs/lerobot-export/bin/python`、Torch CPU 和 LeRobot 依赖。训练可与官方导出共用镜像 digest，
但需独立 `training` profile 与路由，明确 CPU、内存、GPU、暂存和时限。代表性小包建议 2 CPU、4096 MiB 内存、
0 GPU、2048 MiB 暂存；部署方根据数据规模核算。当前训练器拒绝请求 GPU 的 profile。
本机路径和物理设备号不进入业务请求。HF 数据缓存仅位于 attempt 私有临时输出，离线读取并在封存前删除。

训练直接使用持久 v2 task 队列，无独立线程调度器或新业务表。公共 API 只完成准入及输入封存，编排器创建 Worker。
排队额度、租约、超时、取消、Worker 回收和版本化产物发布沿用统一执行合同。
相同 Idempotency-Key 与相同参数读回原任务，参数不同时返回 409。刷新页面可按数据集读取最近 20 条训练记录。
失败的已回收 Worker 保留可读诊断日志；未完成发布的 checkpoint 不能下载。

公开网关仅新增以下路径，项目、普通成员、来源检查继续由现有邀请网关执行：

| 方法 | 路径 |
| --- | --- |
| GET | `/api/datasets/{dataset_id}/training-options?export_id=...` |
| GET、POST | `/api/trainings`，GET 以 `dataset_id` 查询 |
| GET | `/api/trainings/{task_uuid}` |
| POST | `/api/trainings/{task_uuid}/cancel`，提供当前 revision 和幂等键 |
| GET | `/api/trainings/{task_uuid}/files/{checkpoint.pt,report.json,worker.log}` |

具体白名单在 `config/kubernetes/invited-workbench-routes.json`。该改动不放行通用任务提交、任意 handler、
任意 artifact 或文件路径。生产边缘还需应用相同的确切路径和方法，并保留原路由回退点。
独立 PostgreSQL/版本桶软件测试验证准入、幂等、关闭队列后的原任务恢复、取消、任务范围与网关项目隔离；
正式上线仍以真实 Chrome 提交、Job/Pod、精确对象版本下载的端到端记录为准。

## 产物与验收

任务完成并回收后，页面展示优化步数与每步损失，并下载 `checkpoint.pt`、`report.json`、`worker.log`。
文件下载绑定已发布 artifact revision 和对象 VersionId，响应包含长度与 SHA-256 ETag。
checkpoint 保存权重、观测归一化、字段顺序、超参数、输入身份及机器人控制合同。
Worker 必须观察到有限且实际更新的参数；保存后使用 `torch.load(..., weights_only=True)` 重新加载，
用同一条原始观测前向，要求与保存前严格一致。该结果写入报告。

验收须另外从浏览器下载产物核对 SHA-256，在独立进程重新加载并前向；不能只把 Worker 自检当作浏览器下载证明。
将新训练输入、任务记录和产物纳入新的联合恢复点，并在隔离恢复目标验证确切对象版本和实际读取。

下载后的独立读回使用同一锁定 LeRobot 解释器，并指定实际下载路径：

```bash
PYTHONPATH=. SIM_PLATFORM_CPU_SLOTS=2 .runtimes/envs/lerobot-export/bin/python \
  scripts/validation/validate_training_checkpoint.py \
  --checkpoint /path/to/downloaded-checkpoint.pt \
  --export /path/to/original-lerobot.zip --output /path/to/readback.json
```

线程数是此次独立验证的资源配置，部署 Worker 从已分配 CPU 预算读取。该脚本不执行或部署模型到机器人。
