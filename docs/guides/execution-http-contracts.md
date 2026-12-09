# 执行入口、重载与取消

以 [v0.11.0-dev](https://github.com/agtaguero/embodied-sim-platform/releases/tag/v0.11.0-dev) 固定重构前的接口。下列响应只列与重载有关的字段。尖括号代表同一份响应中取得的 ID。所有请求沿用实例鉴权。

本轮软件验收记录了发布基线上的失败、修正后的完整回归及补验、HTTP 实际错误体和真机验收缺口。[E01 验收记录](../validation/validation-kubernetes-e01-20261123.json)

## 评测

| 请求 | 成功与重载 | 重发和拒绝条件 |
| --- | --- | --- |
| `POST /api/maniskill-executions`，正文 `{"plan_id":"<plan>"}` | 201，返回 execution 的 `id`、`requested_cases` 和 `streams[].stream_id`。可按 execution ID 再 GET | 创建键在该原生执行服务中有效。同键同参返回原 execution，同键改 `name` 返回 409 |
| `POST /api/robotwin-serial-executions`，正文 `{"plan_id":"<plan>","model_id":"<model>"}` | 201，返回该方案冻结的串行配置流，保留任务、难度、seed 和回合预算 | 键由 RoboTwin 自己的执行表管理。同键异参返回 409。预检另行核对模型准入 |
| 两个入口下的 `POST /<execution>/streams/<stream>/execute`，正文 `{}` | 200，返回当前 execution，选中流的 `run_id` 即本次领域尝试。GET 该流的 `attempts/<run>` 同时返回三者身份 | 前一尝试仍运行或清理时，重复请求返回 409，即使携带相同创建键。非法预算返回 422。显式 resume 的单位由各原生协议决定 |
| `GET /api/runs/<run>` | 200，本机原生运行在执行中返回 `completed_episodes`、已有的 `native_episodes` 和可用的 `current_episode`。列表同步显示已完成数 | 原生执行结束并发布正式报告后，案例来自 `result.cases` |
| 回合记录提供的 `video_url` 或 `video_urls` | 已完成录像支持 HTTP Range。正式案例发布后，原播放地址可跳转到该案例录像 | 运行归属、回合、相机或文件校验不匹配时无法播放 |
| `GET /api/runs/<run>/logs?cursor=<cursor>` | 200，`lines` 和下一次查询用的 `cursor`。无增量时返回空数组和原 cursor | 游标属于平台事件。原生或策略日志用流下的 `attempts/<run>/logs?channel=native|policy`，200 返回 `text`、`available` 和尾部字节数，上限 64 KiB |

软件夹具在两种协议中都冻结 1 个流、2 个回合。ManiSkill 的两个指标分别是 `success_once`、`success_at_end`。RoboTwin 以完整配置调用为恢复单位，已取消尝试保留，显式重试使用新 Run。自定义两回合夹具的 `success` 来自两条案例。完整默认协议的成绩另按其覆盖条件计算。没有完整结果时，执行异常与任务失败分开记录。[跨接口回归](../../tests/native_execution/test_execution_http_contracts.py) · [RoboTwin 计分与恢复](../../tests/native_execution/test_robotwin_serial_service.py)

## 合成

| 请求 | 成功与重载 | 重发和拒绝条件 |
| --- | --- | --- |
| `POST /api/generation-plans`，正文含 `recipe_id`、预算和 seed | 201，返回 `{"id":"<plan>","status":"READY"}` 或带 `reasons` 的 `BLOCKED`。GET 计划 ID 读取冻结内容 | 计划创建有独立的键作用域，同键异参返回 409。官方 ManiSkill PPO 的 `max_steps` 低于对应原生 horizon 时得到 BLOCKED |
| `POST /api/generations`，正文 `{"plan_id":"<plan>"}` | 202，返回 `id` 和 `plan_id`。GET 作业 ID 取状态、已接受回合、数据集。其 `/logs?cursor=…` 返回增量 `lines` 和 `cursor` | 提交与建计划可以用同一字面键。提交键绑定计划和重试来源。同键换计划返回 409。已执行计划无键再提交同样返回 409 |
| `POST /api/generation-batches`，正文含 `name` 和 `members:[{kind,plan_id,expected_sha256}]` | 201，返回 batch ID。对该 ID 的 `/start` 返回 202。重载 GET 批次后从 `members[].current_job_id` 进入原作业及其日志 | 批次命令表同时核对键、操作、目标与请求摘要。创建键用于改名或用于 start 均返回 409。重复使用自己的 start 键返回同一批次 |

目录的温缓存可以继续显示上次检查为可用的配方。提交旧计划会重新读取验收归档，字节被更改时返回 409，重新冻结得到 BLOCKED。已经冻结的批次在派发该成员时也会记录原因，不创建子作业。恢复原始字节后可重新建计划并提交。[归档变更回归](../../tests/generation/test_generation_export_identity.py) · [批次合同](../../tests/generation/test_generation_batches.py)

## 资源引用与预览

| 请求 | 成功与重载 | 重发和拒绝条件 |
| --- | --- | --- |
| 资产的 `GET /api/benchmark-resources/<benchmark>/assets/<asset>/reference-plan`，随后 POST 同资产的 `/references` | GET 200，POST 201。请求携带 `{"snapshot_sha256":"<sha>"}`。保存的资产使用资源和版本 ID | 过期快照返回 409，资源表无部分登记。丢失响应后原样重发，固定资产复用原身份。若带 `create_task:true`，每次另建一对场景和任务 |
| `POST /api/benchmark-resources/<benchmark>/tasks/<task>/previews`，正文 `{"seed":7}` | 202，返回普通环境检查 Run。重载后 GET `/api/runs/<run>`，POST `/api/runs/<run>/cancel` 返回 200 | 必须携带 `Idempotency-Key`，缺失为 422。委托同一 Manager 和 Run 键表，原键原参数复用原 Run，同键改 seed 为 409。取消只影响选中的 Run |

资源试跑沿用既有 launcher。预览使用环境检查入口。正式模型评测的创建入口见上表及[模型评测](model-evaluation.md)。[引用与原子登记](../../tests/resources/test_benchmark_workflow.py) · [预览与 Run 重载](../../tests/resources/test_benchmark_resources.py)

## 取消、停止证据与发布

Run、原生 execution 和 stream、远程 attempt 分别保存业务运行、冻结方案、原生调用单位及一次资源执行。Kubernetes 启动和回调校验 attempt、fencing token、Job/Pod 身份。排队取消与运行中取消均先持久化取消屏障。已取消或被新尝试取代的工作不能发布。

成功回调之后仍需核对 Job 与 Pod 终止证据。已证实停止时账本先保存 `cleanup_complete`。后续对象 GC 遇到可恢复的网络故障，前台等待继续走当前 attempt 检查、封存清单和逐文件字节读回。GC 完成前保留 `objects_cleaned=false`，后台按原 attempt 重试。UID 冲突、所有权不符、权限拒绝和无效 API 响应会传给调用方。控制面重新打开账本时继续观察原 Job 和 Pod。业务任务或模拟器的恢复粒度仍受对应协议约束。[执行器故障与重启测试](../../tests/cluster_execution/test_executor.py) · [部署边界](../design/scheduling-deployment-audit.md)
