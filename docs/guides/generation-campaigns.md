# 批量数据生产

`scripts/dev/run_generation_campaign.py` 将多个有明确预算的生成作业分发到配置的
平台服务。每个服务仍使用正常配方门禁、冻结计划、独立 worker 和计算锁。
每个节点最多有一个本 campaign 的活动作业，不修改原生专家，也不开放未验收配方。

## 单机使用

将配置放在本机数据目录，例如 `.local-data/campaigns/push-cube/config.json`：

```json
{
  "name": "push-cube-train-100",
  "max_total_bytes": 2684354560,
  "nodes": [
    {
      "id": "local",
      "url": "http://127.0.0.1:8080",
      "resource_id": "local/shared-compute"
    }
  ],
  "workloads": [
    {
      "id": "push-cube",
      "node_id": "local",
      "batches": 5,
      "request": {
        "recipe_id": "portable.panda_push_cube.mujoco.script_planner.v1",
        "target_episodes": 20,
        "max_candidates": 100,
        "max_wall_seconds": 600,
        "max_steps": 1000,
        "max_bytes": 536870912,
        "seed": 42,
        "split": "TRAIN"
      }
    }
  ]
}
```

先预检；此命令只查询配方，不创建计划或运行作业：

```bash
.venv/bin/python scripts/dev/run_generation_campaign.py \
  --config .local-data/campaigns/push-cube/config.json
```

显式运行并保存断点：

```bash
.venv/bin/python scripts/dev/run_generation_campaign.py \
  --config .local-data/campaigns/push-cube/config.json \
  --state .local-data/campaigns/push-cube/state.json --apply
```

重复同一命令从已保存的计划和作业继续。计划创建和提交分别使用固定幂等键，
响应丢失不会换节点重新生产；状态文件有独占进程锁。每个分批的种子由配方、
主种子和分批编号推导，同一配置中禁止重复主种子及派生种子碰撞。
改变配置须使用新的状态文件，不能把已有执行记录套到新的目标上。

节点返回成功后，协调器还核对 READY 状态、原生成功标记、目标条数、计划摘要，
保存数据集摘要并检查整个 campaign 的源家族划分。跨节点同一家族出现在 TRAIN
和 DEV 时会阻止该批次被认定成功；应保留原始数据用于排查，不自动删除远端数据。

失败或 PARTIAL 不自动重试或补足；报告如实保留不足数量。使用平台的显式重试
流程恢复候选边界后，应核对新的数据集，不把父子版本相加计算产量。

`--max-seconds` 默认 3600 秒，只限制协调器的派发时间。超时退出码为 2，节点上
已提交的作业仍按各自冻结预算执行。重启同一命令继续查询即可。停止所有本 campaign
活动作业及未派发项：

```bash
.venv/bin/python scripts/dev/run_generation_campaign.py \
  --config .local-data/campaigns/push-cube/config.json \
  --state .local-data/campaigns/push-cube/state.json --cancel
```

取消遇到网络故障时保留状态，可重复取消；已经发出但响应丢失的提交先按冻结计划
查询已有作业再取消。若提交结果仍不明确，取消保持未完成，不发送新的提交来猜测
结果；需恢复节点连接并核对作业列表。未派发项不会启动。节点取消收尾可能稍后发布已完成候选，最终
可保留数据以节点数据集列表为准，不能把取消命令当作数据已删除。

## 多服务节点与硬件边界

配置可以指定多个服务节点和各自的 workloads；它们可同时执行。不同节点的 URL
和 `resource_id` 必须不同。`resource_id` 是部署者声明的实际独占资源，例如
`host-a/GPU-<uuid>`；不能给同一张 GPU 起两个名字绕过资源约束。

每个服务必须使用独立的 `SIM_PLATFORM_DATA`，由部署端保证 GPU/容器设备隔离。
本工具不会启动远端服务、修改 GPU 绑定或开放网络端口。同机多 GPU 的 CUDA、
Vulkan、EGL、Isaac 渲染设备需分别验证；不能仅设置 CUDA_VISIBLE_DEVICES 就声称
全部后端已正确隔离。多个进程仅靠不同数据目录也不会共享计算锁。

远端服务使用 HTTPS，或通过现有 SSH 隧道映射到 loopback HTTP；不接受 URL 内
的密码、查询参数或路径。需要鉴权时配置 `token_env` 环境变量名，由已有鉴权代理
处理 Bearer 令牌；当前本地平台服务本身不提供远程访问认证。令牌不写入状态文件。

源数据集和产物均留在指定节点，不自动跨节点复制。示范扩增必须配置该节点上
已有的 READY `source_dataset_id`。节点各自重新核对运行身份和本机能力证据，
不能将一台机器的通过状态直接用于另一台。

目前自动测试覆盖多节点控制协议、单节点串行、响应丢失恢复、摘要核对和划分保护。
真实多 GPU/多节点吞吐与设备隔离仍需在提供相应硬件后验收；本工具的控制协议测试
不构成这些硬件验收证据。
