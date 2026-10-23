# 0.6 → 0.6.1 迁移｜生成器独立打包、按需安装

评测分容器、单次单引擎、生成器在环境容器内和原有网络API不变。修改的是代码组织、构建和版本准入。

| 模块 | 改动 |
|---|---|
| RuntimeBundleRelease | 新增精确generator_installations和完整dependency_lock_ref；非生成用途必须为空插件库存 |
| GenerationRecipe | 增加必填generator_release_id，任务/后端白名单继续保留 |
| 构建清单 | 新GeneratorBuildManifest，无自引用image digest和构建后证据 |
| 工具与Mock | wheel/lock/metadata检查、受控factory加载、HTTP精确准入、发布身份一致性、影响查询 |
| 镜像模板 | evaluation-runtime/generation-runtime两个target；禁止生成层静默替换核心依赖 |
| 工作包 | ENG/DATA/BE/QA增加打包任务，其余组只更新模型和回归 |

升级时保留旧release/数据/运行：从真实构建材料确定包版本与摘要，资料不足则DRAFT，不猜测回填。发布新的runtime/profile/recipe ID；已经运行的作业按原冻结版本完成或有界停止。不原地修改已发布payload。

两套proto不变，外部GenerationCreate和HTTP路径不变，但严格JSON模型和版本标记更新为0.6.1；客户端工具同步升级，不承诺0.6解析器可忽略未知字段。安装清单进入现有catalog JSONB，无新业务表；数据库级并发发布约束由BE实现，CPU helper不替代数据库事务。

回滚以完整旧profile/recipe组合切换新准入，不热改镜像或补装wheel。数据v2结构不变，沿不可变runtime/recipe/RunSpec追踪包版本。

本轮结果见validation/；原0.6证据独立归档在validation/baseline_0_6/。真实镜像、GPU、三后端生成、K8s与数据库仍待实施。
