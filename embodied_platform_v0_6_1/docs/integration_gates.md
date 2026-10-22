# 真实系统发布门（不与当前 CPU 测试通过混淆）

本表用于完整集群版发布。本地平台先按项目根 `docs/local-development.md` 完成 L0–L4，不以 K8s、PostgreSQL 或三个后端全部安装为启动前置。通过本地环境检查不等于通过本表的正式模型、数据或集群验收。

| 门禁 | 责任组 | 命令/操作 | 必需证据 |
|---|---|---|---|
| G01 | BE + QA | `psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/001_initial.sql -f db/002_portable_binding.sql -f db/003_separate_policy_runtime.sql -f db/004_artifact_jobs.sql` | 新库按001→002→003→004迁移成功；跨项目FK、并发Claim、cancel/commit竞争、outbox重放；发布对象不能退回DRAFT或复活；验证/导入重试及迟到报告拒绝 |
| G02 | SDK + QA | `make proto-official` | 官方 protoc 编译、两份proto字段号与descriptor对照、Python/C++ 客户端互通 |
| G03 | SRE | 实际候选镜像构建、SBOM/安全扫描；`kubectl apply --dry-run=server -f rendered.yaml` | API server 校验、目标集群版本、驱动/device plugin、GPU 权限 |
| G04 | ENGINE-L | LIBERO 原生参考 runner 与 adapter 同案例回放 | commit、BDDL、初态、图像方向、动作缩放、horizon/warmup、success/done 对照 |
| G05 | ENGINE-M/I | ManiSkill/SAPIEN 与 Isaac Lab/Isaac Sim 各跑一个原生任务 | Vulkan/Kit 启动、RGB图像、真实动作、显式 reset 与终态保持 |
| G06 | POLICY | 同一真实 checkpoint 的训练侧/评测侧 PolicyIO | 预处理张量、动作 chunk、随机种子、反归一化与逐步动作 golden 样本 |
| G07 | DATA | 脚本规划及示范扩增在目标后端实际执行 | 有效轨迹、各阶段失败统计、源家族 split、训练平台可读取 |
| G08 | SDK + TRAIN | 独立训练平台真实采样、一次参数更新 | 训练侧推理/优化证据；sim侧无模型推理；终态观测与故障恢复 |
| G09 | SRE + QA | Kill worker、节点迁移、网络断开、重复 Pod、上传响应丢失 | 旧 fence 失效、重复分不增加、epoch变化后reset、资源释放 |
| G10 | SRE + PERF | 按实际图像配置测 1/2/4/... envs，每档持续负载 | p50/p95 step、渲染/网络时间、显存峰值、吞吐、稳定性；无未经测量的SLA |

这些门禁均待工程团队在真实环境执行；本交付不包含集群凭据、模型检查点或三个原生引擎镜像。

G01 命令在开发包目录、可丢弃的空测试库中执行。已有数据库须依据已应用迁移版本只执行后续脚本，并先审计002的历史回填，再 VALIDATE 约束；不能重跑001覆盖现存数据。004同时升级已存在的发布保护函数，因此仅修改001不被当作已有库的升级办法。SQLite本地测试不替代PostgreSQL语法、外键和并发验证。

G03/G09增加非默认预算用例：生成任务的 `max_wall_seconds`、评测配对的 `startup_timeout_seconds` 及清理宽限必须映射到实际监督循环和K8s deadline/probe。参考renderer中的默认值不作为所有任务的硬上限；长于7200秒的已准入生成预算不得被固定模板提前终止。G04/SP08固定检查warmup与评分步数边界：warmup不占 `max_control_steps`，评分轨迹从预热后的obs[0]开始。

## 0.5新增发布门

必须再完成 portability_spec.md 的P01–P08。重点：同一任务的多个后端证据、单会话/作业全部分片同绑定、初始化和动作转换、原生评测无回归。数据混训收益、联合仿真和热迁移不属于此门。


## 0.6 策略分离发布门

`docs/policy_separation_spec.md` 的 SP01–SP10 为新增门，与可移植任务 P01–P08 分开编号。必须验证镜像/权重权限确实分离、新算法不强制重建环境镜像、每步观测/历史/chunk语义、Act重放与物理应用一次、两侧资源预算、启动部分失败与孤立清理、真实计算预算和错误分类。双Pod真实集群验收与双进程本机Mock不得混报。

`kubectl apply --dry-run=server` 的输入由 `deploy/render_worker.py --spec examples/runspec.mock.json --policy-spec examples/policy_worker.mock.json --allow-mock` 演示产生；正式验收必须换已发布真实规格，并提供引用的Secret、节点标签、镜像授权和证书。不能直接把Mock digest作为生产镜像。


## PKG生成器发布门

PKG01纯评测无平台插件且控制器可用；PKG02原wheel/完整lock/镜像清单一致；PKG03错版/缺包/重名/多装拒绝；PKG04目标ABI与真实任务质量；PKG05升级/回滚保留历史；PKG06full lock不替换核心、启动无安装。CPU测试不替代这些真实镜像验收。
