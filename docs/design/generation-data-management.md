# 数据导出与保留管理

数据集详情中的「训练格式导出」提供两种 HDF5；原有 ZIP 仍用于平台间无损交换和示范导入。
控制面需要 `h5py==3.11.0`，已纳入 `config/requirements/local.lock.txt`。
依赖缺失时页面明确显示原因，导出接口返回 503，不影响 ZIP 或原生生成。

## 格式和兼容范围

| 格式 | 数据布局 | 适用范围 |
|---|---|---|
| 原样 HDF5 | `data/demo_N/<原数组名>`，T+1 观测/状态、T 命令；每条轨迹含完整 `metadata_json` | 所有通过平台数据合同校验的 profile，包括 RoboTwin 多字段、15 子步命令。训练代码需显式理解该控制语义 |
| robomimic 离线 HDF5 | `data/demo_N/{actions,obs,next_obs,rewards,dones}`；`num_samples`、`total` 和 `mask/{train,valid,test}` | 仅相同 profile、相同字段结构且单个二维数值命令字段；必须明确选取 `obs__` 观测和每个动作维度的实际控制上下界 |

布局依据 [robomimic 官方数据格式](https://robomimic.github.io/docs/v0.4/datasets/overview.html)。
兼容的是离线读取布局，并未验证 robomimic 训练器、模型收敛或原生环境回放。导出元数据
`env_args` 明确使用 `type: null`、`offline_only: true`、`requires_custom_env_adapter: true`，
不会冒充 robosuite、Gym 或已注册的环境类型。接入训练器前应按官方
[自定义环境适配说明](https://robomimic.github.io/docs/modules/environments.html) 配置环境、
观测 modality、模型和控制接口，或采用只读取 HDF5 的离线训练路径。

robomimic 布局使用显式仿射变换把每个动作维度从 `[low, high]` 映射到 `[-1, 1]`。
上界和下界必须来自实际控制器合同；不从样本最大/最小值猜测，不裁剪超界动作。
导出记录逆变换 `native = low + (normalized + 1) * (high - low) / 2`。
训练后部署必须应用该逆变换并匹配原始控制频率、关节顺序和单位。
未经映射的实际命令和特权状态分别保留在 `native/command__*`、`native/state__*`，
特权状态不会混入 `obs`。`obs` 是原数组 `[:-1]`，`next_obs` 为 `[1:]`；
`dones = terminated OR truncated`，原始两个标记仍分别保留。
RoboTwin 的密集子步和多命令字段不可用这一映射导出，不会自动展平、丢弃掩码或假造单步动作。

API 使用流程：

1. `GET /api/datasets/{id}/export-options` 查看实际 profile、字段及兼容限制。
2. `POST /api/datasets/{id}/exports`，请求 `{"format":"native_hdf5"}`；返回独立导出文件的下载地址。
3. robomimic 请求另外提供 `action_key`、`action_low`、`action_high`、`observation_keys`。
4. 通过返回的 `/api/dataset-exports/{export_id}` 下载；导出文件包含源 manifest 及其摘要。

导出逐条验证读取，写入临时文件后原子发布；错误不留下可下载的半文件。每次导出生成
独立副本，保存于 `.local-data/generation/exports/`，不会更改原始数据、成功验收状态或划分。
导出期间持有可检查的读取引用，不长期占用生成管理锁；生命周期接口会保护正在导出的源版本。
测试使用 h5py 实际读回数组、类型、T/T+1 对齐与动作逆变换；没有以此声称训练质量或机器人控制验收。

## 保留和删除边界

「数据集」页面的「数据保留策略预览」默认考虑 30 天前的版本，每个任务与划分至少保留
最新一版。始终排除测试集、固定保留版本、被派生数据引用的版本及被活动作业使用的源家族。
策略只是建议，`automatic_deletion` 永远为 false，没有后台计时删除。预览不会写入数据文件。

单版本详情可固定保留，或先查看删除范围，再输入完整数据集 ID 永久删除。服务在执行前
重新检查数据、文件清单和引用，预览摘要不匹配时返回 409，要求重新预览。
活动作业包含排队、运行中的作业，以及状态虽已取消但进程仍在收尾的作业。
源数据和重试父版本被其他已发布版本引用时必须保留；先处理派生版本后才可删除父版本。

删除只覆盖 `.local-data/datasets/{id}/`。源家族与划分账本、生成计划、候选原始文件、
历史作业记录、已经导出的独立副本继续保留；删除并重导入不能绕过 TRAIN/DEV/TEST 防泄漏限制。
因此预览的可删除体积仅指已发布副本，并不代表所有同源数据总占用。
扫描发现符号链接或特殊文件时拒绝删除，不访问其目标。执行时先原子移入隐藏目录，再清理文件；
若文件系统删除失败，错误和剩余文件位置写入 `generation/dataset-deletions/{id}.json`，
失败目录不会再被呈现为完整 READY 数据集，需依据记录检查并完成恢复或清理。

API：

- `POST /api/dataset-retention/preview`：`older_than_days`、`keep_latest_per_task_split`。
- `GET /api/datasets/{id}/deletion-preview`：可否删除、引用、文件数、体积及 `preview_sha256`。
- `PUT /api/datasets/{id}/pin`：`{"pinned":true}` 或 false。
- `DELETE /api/datasets/{id}`：必须提供当前预览的 `preview_sha256` 和 `confirm_dataset_id`。

本轮验证全部使用临时目录；没有删除现有用户数据。生成作业及候选缓存的独立清理、自动删除调度、
训练收敛与环境回放均不在这些接口的完成声明内。

部署新增生成模块后，`worker.code_identity()` 的完整代码摘要会变化，旧冻结计划需要重新创建；
不能绕过代码身份检查继续执行或重试旧计划。原生 provider 能力证据覆盖的文件未改变，
本轮没有重写或复用不同 provider 身份的验收报告。
