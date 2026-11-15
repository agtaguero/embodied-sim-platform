# RoboCasa 原生评测与恢复边界

当前开发入口使用 `robocasa-target50-pretrain.v3` 和
`robocasa-target50-target.v3`。两者分别锁定50任务、每任务50次、默认seed 7，
每划分2,500例。当前仍在开发验收，不能将单案例成功、前向READY或历史v2记录
视为完整原生评测通过。进度及本机证据索引见[持续改造记录](../progress/native-modules-progress.md)。

## 执行责任与模型边界

`robocasa_execution/reference.py` 校验固定OpenPI源码和客户端摘要，加载完整原始
模块，通过独立策略进程替换模型调用端点。原始 `eval_env` 决定环境构造、reset、
图像处理、动作块消费、终止、成功判定、统计和录像。锁定版本 `eval_main` 使用了
Args未声明的task_soup，因此平台按冻结任务顺序调用原始 `eval_env`，不重写回合循环。

原始代码向Gym传入split与seed；NumPy在任务序列开始时播种一次，每任务仍构造其自身
环境随机流。策略RNG跨回合和任务连续，不插入reset或重新播种。原生输入处理后为
三路224×224 RGB、16维状态与指令；IPC无损传输，不补黑图或二次resize。PandaOmron
使用12维动作，预测50步，每次原生循环消费前5步。每任务步数来自锁定原生注册表。

动作传输协议 `robocasa-policy-json.v3` 使用 float64 小端字节编码与摘要，并在握手和
资格证据中检查动作类型。原生策略反归一化输出为float64，不能先降为float32：
`0.49999999999999994` 会被舍入到0.5，改变原生夹爪和底盘模式的阈值判定。
状态仍遵循原生float32格式；RoboTwin自身原生流程中的float32转换不受此修复影响。
本次局部验证见[动作精度修复](../validation/validation-robocasa-action-precision-20261113.json)。
旧资格与已取消计划不沿用，新身份资格、真实闭环和完整方案尚待执行。

现有EGL旧模拟器释放保护明确记录在运行身份中；该保护不构成完整管线等价证明。
公开权重为pretrain multitask checkpoint，在target场景的结果属于预训练模型迁移
测试，不能标为目标域微调成绩。官方成绩可比性保持未验证。

## 平台入口与恢复

前端RoboCasa任务页使用 `/api/robocasa-serial-executions`。每个seed是一个完整选定
任务序列，模型与原生环境在独立进程中运行，共用调度容量和持久化进程所有权记录。
取消、墙钟预算或日志预算中断后，必须确认两层进程均退出才释放容量。

运行身份按序列保存一份公共源码/依赖/解释器信息，以及有序任务与逐任务步数，
不按50个任务复制完整源码清单。预检与启动分别重新采集并严格比对；不跨调用缓存身份。

重试从整个选定序列的首例、初始策略RNG开始，创建新运行并保留旧尝试。平台不再重放
已提交动作恢复旧游标，不把执行异常计为任务失败。原始stats与每任务每episode录像
交叉核对后才发布结果；页面保留完整录像解码是否已验证的单独状态。

模型资格仍由 `/api/robocasa-executions/models/*` 共享端点管理。READY只说明当前
固定模型在真实三相机观测上完成前向，原生闭环和完整方案需另行验证。
依赖安装使用 `scripts/setup/setup_robocasa_reference.sh`，先用项目缓存，缺失时再
下载；`--offline` 禁止联网。仿真环境使用CPU Torch及原生录像后端，JAX模型环境独立。

## 历史边界

v2创建、执行、恢复及旧页面已退役，旧runner/worker/probe与逐案例重放核心已删除。
历史定义、账本、媒体、比较及清退能力保留；读取不依赖当前模型READY状态。
历史协议描述仍用于验证旧快照及固定源码，不出现在当前新建目录。

2026-11-02文档中的run3/run4/run5、资格和主线检查只适用于当时v2实现，不能沿用为
此次v3验收。旧源码及旧说明可通过Git历史读取，例如
`git show 8564cba:local_platform/robocasa_execution/runner.py`。
真实历史数据尚未永久删除；清理仍受用户确认范围约束。
