# WP-DATA｜数据导入、合成与发布

**责任边界：** 拥有 Generator/Recorder、轨迹格式、质量与来源；只发布已在目标后端执行验证的数据。

负责人：由工程负责人指派。接口审阅方：契约负责人＋相关调用方。

## 输入与输出

输入：主文档、机器契约、对应 Mock 与 fixtures。输出：生产实现、模块单测、契约测试记录、已锁版本与部署说明；不以本文的 Mock 代替生产实现。

## 可直接分配的开发任务

| 任务ID | 必须实现 | 依赖契约 | 完成条件 |
|---|---|---|---|
| DATA01 | 实现注册导入格式到 episode_shard 转换；检验 IO、单位、时间与完整 episode。 | dataset.py；EpisodeShardIndex；ArtifactJobSpec/Report | NPZ 禁止 object/pickle；终态 obs[T] 与新episode obs[0] 不串接。 |
| DATA02 | 脚本/规划生成器登记任务阶段、参考系、合法接触、失败回退与质量门。 | Generator Protocol；GenerationRecipe | 候选尝试预算与基础设施 attempt 独立；每条有效轨迹有执行记录。 |
| DATA03 | 扩增人工示范，检查源任务/IO/阶段/物体位姿；按参考系变换并重新规划、目标后端执行。 | source_required_fields、augmentation_ready_recipe_ids | 不满足输入资格拒绝；关节轨迹不能直接整体平移冒充可行示范。 |
| DATA04 | 按 T+1/T 写分片、校验 SHA、发布候选 manifest；BE 校验后事务发布数据版本。 | DatasetManifest；FinishRequest.dataset_manifest | 损坏/缺失分片不进入 READY；BUILDING/PARTIAL 与 READY 明确。 |
| DATA05 | 保持 source_family_id 与 split 约束，复用相同来源指纹；记录候选分布和拒绝原因。 | db family tables；第11章 | 同源原始/扩增/跨后端轨迹不会分到训练与测试两侧。 |
| DATA06 | 提供训练平台读取器与少量可下载示例，不把生成工作流只交付为一个 ZIP 文件。 | fixtures/episode_shard.zip；SDK读取协议 | 训练侧能够读进 batch；两类生成在 G07 各有证据。 |

## 独立开发和自测

tests/test_contracts.py 数据用例＋G07；当前生成/导入 Mock 只准入建对象，不执行机器人算法。

## 联调交接包

提交所实现的接口版本、endpoint/启动命令、成功与失败样例、测试命令与结果、日志/trace 示例、仍受限的能力及其错误码。调用方用同一批 golden 样例验收；不得通过私聊约定未入库的字段。

## 变更处理

需求超出冻结契约时：提 ADR → 双方确认 → 修改规范源 → 重新导出 → 更新 Mock/fixtures/test → 双方升级。禁止只改实现或只改文档。


## 0.5 可移植任务增量（必须与原任务一起交付）

| 任务ID | 新工作 | 通过条件 |
|---|---|---|
| DATA-P01 | 实现SemanticGenerator、受控retarget、v2记录器和训练reader；保存采样/实际初始化。 | 同一recipe每个声明后端通过真实质量gate；不拷贝原始动作、不伪造provenance。 |

输入：`docs/portability_spec.md`、`docs/migration_0_4_to_0_5.md`、`models.py`、`portability.py`、`runtime_interfaces.py`、`tests/test_portability.py`。本需求不包括多引擎联合运行或混合训练。共享任务逻辑、单次绑定和每后端证据三项均不能省略。


## 0.6 强制策略分离增量（取代旧的同容器策略假设）

| 任务ID | 必须实现 | 完成条件 |
|---|---|---|
| DATA-R01 | 保留生成器/控制器在环境的原职责；评测关联policy identity产物 | 模型不进入生成/训练环境；T+1/T与源家族规则不变 |

共同输入：`docs/policy_separation_spec.md`、`docs/migration_0_5_to_0_6.md`、`contracts/policy.proto`、双规格Schema、`tests/test_policy_separation.py`。先运行 `make policy-demo`；真实GPU/权限/协调器仍按验收门实现，不能把本机替身直接发布。


## 0.6.1打包规范增量

|任务|交付|验收|
|---|---|---|
| DATA-PKG01 | core与任务插件独立源包、精确release/入口/API | 公共逻辑不fork；各后端真实质量测试 |
| DATA-PKG02 | 配方固定release与输入/目标能力 | 缺失语义不伪造，包变更有影响清单 |

共同输入：generator_packaging_spec.md、generator_packages.py、两份新增Schema和tests/test_generator_packaging.py。
