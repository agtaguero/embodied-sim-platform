# 组合场景任务与可恢复实例

组合任务工作台消费[场景编辑器](scene-composition.md)保存的固定版本。
任务冻结场景及其文件依赖、机器人关节与执行器名称、TCP、物体/目标绑定、
初始化参数和成功判据。首个适配为 `composed_panda_push_v1`：七轴位置控制
机械臂推动自由物体。完整 Panda 的默认绑定必须与所选模型核对；不能仅凭
资产名称判断兼容，也不能把旧简化 Panda 的控制参数直接用于完整模型。

## 操作与证据

1. 在场景详情选择机器人、被推物体和目标节点，配置任务名称、控制步数。
   默认 TCP 是 Panda `hand` 局部偏移，物体和目标默认绑定各自的 `root` body；
   真实文件使用其他名称时，在高级绑定 JSON 中明确修改。目标必须固定。
2. 创建任务后，可检查配置或采样实例。配置检查不加载原生引擎。
   采样会校验文件、实际组合模型、检查执行器语义、初始化并稳定仿真，保存
   完整 `mjSTATE_INTEGRATION`、实际物体位姿和关节状态。
3. 实例试运行重新校验固定文件和身份，恢复保存的积分初态，再执行控制。
   报告分别显示执行状态和任务成功；达到时间上限但未完成任务属于正常失败。
   实际观测与控制命令分开记录，不能用发出的目标命令代替物体运动证据。
4. 任务、场景或资产修改产生新版本；需要重新采样。复制/导入实例元数据
   不迁移本机原生采样资格。模型、依赖代码或运行库身份变化后拒绝旧快照。

该入口是配置试运行，不计入官方 Benchmark 成绩，也不等同于用户模型评测。
场景原生预览的零控制初态与任务初始化后的初态是两种不同证据。
完整 Panda 的位置伺服使用任务明确声明的 `implicitfast` 积分器；实际执行
选项纳入执行模型身份，不能拿场景预览身份代替任务模型身份。

## 本地 API 与生命周期

- `GET /api/composed-tasks/capabilities`：模板默认绑定、执行范围与资源限制。
- `POST /api/composed-tasks/tasks`：用固定场景和显式节点绑定创建任务。
- `POST /api/composed-tasks/validate`：检查任务版本配置。
- `POST /api/composed-tasks/sample`：原生初始化并创建有本机资格的实例。
- `POST /api/composed-tasks/trials`：恢复指定实例并执行有界控制。
- `GET /api/composed-tasks/trials`：分页历史；`GET/DELETE .../trials/{id}` 读回/删除。

记录持久化在资源数据库。试运行持有实例及依赖闭包的引用；删除记录后释放。
重启只将孤立运行标记中断，不自动重复执行。文件私有暂存有持久所有权、逐文件
清理清单和跨父/子进程锁；清理不安全时保留文件与引用，并阻止后续运行。
输入 blob、模型下载缓存和用户资源不会随暂存清理删除。

当前执行器为单个本地子进程，最多 600 个控制步、65 秒超时，结果上限 2 MiB。
本地首尾图像默认选择 EGL 明确标记的软件设备，避免探测硬件设备时突破子进程
内存上限；显式 `MUJOCO_EGL_DEVICE_ID` 配置优先，无可用软件设备则返回诊断。
`SIM_PLATFORM_COMPOSED_TASK_PYTHON` 配置原生解释器；
`SIM_PLATFORM_COMPOSED_TASK_WORK_DIR` 配置暂存目录。版本和文件摘要用于逻辑
身份，暂存绝对路径不参与模型内容身份。后续容器 worker 可替换本地启动层；
当前未声明分布式调度、K8s 部署或训练/遥操接入已经完成。

控制器仅覆盖已明确支持的几何、关节、执行器和任务条件；不保证任意编辑后
场景都能成功。固定实例已接入[专家数据生成](resource-dataset-consumption.md)、
[真实模型评测](resource-model-evaluation.md)及[真实模型采集](model-rollout-collection.md)，
消费同一保存初态和固定依赖；不能用另一次 seed 重建或旧 portable 场景冒充。
首批专家数据读回与 π0.5 动作闭环分别见[生成验收](../validation/validation-resource-datasets-20261102.json)、
[评测验收](../validation/validation-resource-model-evaluation-20261102.json)和
[采集验收](../validation/validation-model-rollout-collection-20261102.json)。π0.5 的正常
任务失败如实保留，不代表任务成功；其他模型和任务组合仍需各自验收。
