# 资源原生试运行：MuJoCo + Portable Panda

此入口在独立子进程内执行真实 MuJoCo 物理，用于检查资源配置、保存初态与任务判据。
它不产生官方 Benchmark 成绩、不调用用户模型、不发布训练数据。资源登记 API 的
`metadata_only=true` 仍表示登记本身没有执行资格；原生检查结果由实例证据与试运行记录提供。

## 支持范围

首个模板为 `portable_panda_push_cube_v1`。Panda 七关节运动链使用 primitive 碰撞和
惯性近似，末端是刚性推板，没有夹爪抓取；机械臂自碰撞关闭并补偿重力。一个方块、
目标标记与平面，固定相机和光照。模板来源与旧生成执行器一致，但新执行包独立计算身份。

场景版本允许修改方块 XY（X 0.35–0.45 m，Y ±0.055 m）、同 Y 的目标 X（0.48–0.65 m，
与方块距离 0.10–0.22 m）、质量（0.03–0.20 kg）和摩擦（0.2–0.9）。随机化目前只支持
`cube/goal.position.x`，使用保存的 seed，最多尝试 32 次。其他节点、朝向、物理、相机、
灯光、控制模式或规则字段若尚未实现，会明确拒绝，不能只改元数据就声称已应用。

`minimum_distance` 按节点位置的三维欧氏距离判断；`above_support` 按前一节点中心 Z
减后一节点中心 Z 判断。它们是本模板的位置约束，不是一般网格表面碰撞检测。采样先
验证配置位置，再对实际 settling 后的物体位置检查，后者显式记录 1 mm 接触容差。

## 页面入口

“资产与场景”页的“原生配置试运行”提供创建 Panda 模板、选择固定任务版本校验、
输入种子采样和保存初态。采样后自动选中实例，可设控制步数和是否保留首尾图像。
同一实例刷新或重跑时保留用户输入的步数，切换实例版本才读取新任务的上限。

下方历史区分页显示记录，详情分别呈现执行状态与任务结果、五项判据、图像、版本
及代码身份。资源详情列出原生试运行的外部引用；删除记录可解除该项引用，仍存在
资源副本或其他依赖时继续阻止删除实例。复制元数据不复制原生采样资格。
场景现在也可使用[组合编辑器](scene-composition.md)编辑，任务仍可用版本表单配置。
组合编辑器的能力不会自动放宽本模板的控制、节点和任务判据边界；超出模板的编辑需另行接入任务执行。

## 实际流程

1. `GET /api/resource-execution/templates` 查看范围和本地执行限制。
2. `POST /api/resource-execution/templates/panda-push`，请求 `{"name":"Panda实验"}`，
   原子创建四个资产、场景及任务版本。用原有资源版本 API 编辑场景，再让任务新版本引用它。
3. `POST /api/resource-execution/validate`，提交任务的精确四元引用，验证配置支持范围。
   返回 `native_checked=false`，此步骤没有运行物理。
4. `POST /api/resource-execution/instances`，提交 `task` 四元引用、`seed`、`name`。
   worker 加载模型、求初始 IK、运行 120 个 settling 物理步，保存实际姿态和关节位置，
   以及 MuJoCo 的完整 `mjSTATE_INTEGRATION` 状态。初态含速度、控制、积分时间和求解器状态，
   不以 seed 代替。记录绑定实例版本内容摘要与初态摘要。
5. `POST /api/resource-execution/trials`，提交 `instance` 四元引用，可选 `max_steps`、`render`。
   worker 校验模型、代码和运行库身份，恢复保存状态，按测得关节位置求每步 IK 并推进物理。
   执行请求的全部控制步（最多 120），`termination=time_limit`；末态任务结果单独记为
   `task_result=success/failure`。120 步对应 6 秒仿真时间，不是回合数量。
6. `GET /api/resource-execution/trials` 分页列出记录；`GET /trials/{id}` 读取精确资源闭包、
   初态摘要、逐步观测、物理步数、末态判据及可选首尾 PNG。`DELETE /trials/{id}` 删除已结束记录。

成功要求同时满足距目标 ≤0.035 m、实际位移 ≥0.09 m、物体高度 0.025±0.025 m、
末速 <0.12 m/s 和有限数值。短步完成但未达标会显示任务失败；worker 异常单独显示
`status=failed`，不能把进程结束视作任务成功。

试运行保留精确实例引用，进而保护任务、场景和资产依赖；删除其引用资源会返回 409。
导出的资源包总量限 8 MiB。复制或手写实例仅具备元数据，不会继承本机原生采样资格。
若代码或 MuJoCo/NumPy/Python 身份变化，旧实例仍可查看，但执行会明确要求重新采样。

## 本地运行与后续容器边界

API 和 worker 是两个进程；`SIM_PLATFORM_RESOURCE_PYTHON` 可指定独立解释器，默认使用
API 当前解释器。数据随 `SIM_PLATFORM_DATA`，不在协议里固定宿主目录。逻辑引用、模型 XML
摘要和代码身份不使用工作区绝对路径，方便后续容器映射。当前适配器为 Linux 本地单 worker，
进程锁防止并发执行；worker 有独立时间/输出限制及父进程死亡联动。

API 重启或下一次取得执行锁时，把孤立的 running 记录标为 interrupted，保留原因，
不自动重试。此实现不是持久任务队列，也不宣称跨节点调度或恢复正在进行的物理步。
G2.3 将统一评测和生成的任务领取、资源预算、取消及恢复。

状态存于 `resources/resources.sqlite3`，临时 worker 输入输出在 `resource-execution/`。
普通请求结束删除临时目录；进程被强制终止时的遗留临时目录应在确认无进程引用后清理。
迁移时需停止服务并一致备份整个数据根，或使用 SQLite 备份机制；不能只复制运行中 WAL
数据库的主文件。仅导入资源元数据包不会迁移本机采样证据，需重新采样。镜像应固定代码、
Python、MuJoCo 和 NumPy 版本；真正的镜像、PVC 和 K8s 部署留在五功能本地完成之后。

## 真实验证

复用既有环境，在全新的隔离目录运行：

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/validation/validate_resource_execution.py \
  --output-dir /tmp/resource-native-check
```

脚本检查真实推块、121 个观测逐值重放、短步未成功、编辑位姿/质量/摩擦后的新模型及
原版本不变，并保存首尾 PNG 与精简报告。默认优先使用已安装 Mesa EGL 软件渲染，记录
实际 renderer。测试后的数据库和临时产物按[工程目录规则](../project-layout.md)清理；
报告、需要的初态和少量截图可以保留。没有声称完成任意资产文件导入、三维编辑器、
跨引擎转换、评测/生成消费接口或完整 Benchmark 验收。
