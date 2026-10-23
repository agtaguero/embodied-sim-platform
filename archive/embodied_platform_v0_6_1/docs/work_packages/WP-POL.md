# WP-POL｜模型与共享策略接口

**责任边界：** 只接注册算法的权重；共享 PolicyIO 是训练/评测一致性边界，策略不能读评测真值。

负责人：由工程负责人指派。接口审阅方：契约负责人＋相关调用方。

## 输入与输出

输入：主文档、机器契约、对应 Mock 与 fixtures。输出：生产实现、模块单测、契约测试记录、已锁版本与部署说明；不以本文的 Mock 代替生产实现。

## 可直接分配的开发任务

| 任务ID | 必须实现 | 依赖契约 | 完成条件 |
|---|---|---|---|
| POL01 | 登记 PolicyAdapterRelease 与网络配置 Schema，确定 checkpoint 格式、历史和 chunk 参数。 | PolicyAdapterRelease；ModelCreate | 配置均有版本；不能加载任意 import path 或 remote code。 |
| POL02 | 实现受限加载与隔离 forward 检查，提供验证报告；失败原因定位到参数/维度/归一化。 | PolicyAdapter.load；ArtifactJobSpec / ArtifactJobReport | 权重摘要校验先于加载；生产无 pickle 自动回退。 |
| POL03 | 实现 reset_history/prepare_inputs/consume_chunk/next_environment_actions；reset 清空对应槽位状态。 | PolicyIO Protocol；IOProfile | 逐环境历史互不污染；一次反归一化；env 动作缩放另登记。 |
| POL04 | 提供固定输入→预处理→预测→逐步动作的 golden 包，包含随机种子和数值容差。 | G06；第10章 | 训练与评测执行同一版本处理代码；跨设备容差明确而非位级保证。 |
| POL05 | PolicyServer 返回可诊断模型异常与推理状态；评分与视频由ENG负责。 | policy.proto；PolicyResultIdentity | 不读取隐藏目标、不提交成绩；错误分类经QA验证。 |

## 独立开发和自测

提供真正检查点和 golden 样例后跑 G06；当前 MOCK_JSON 只验证调用契约。

## 联调交接包

提交所实现的接口版本、endpoint/启动命令、成功与失败样例、测试命令与结果、日志/trace 示例、仍受限的能力及其错误码。调用方用同一批 golden 样例验收；不得通过私聊约定未入库的字段。

## 变更处理

需求超出冻结契约时：提 ADR → 双方确认 → 修改规范源 → 重新导出 → 更新 Mock/fixtures/test → 双方升级。禁止只改实现或只改文档。


## 0.5 可移植任务增量（必须与原任务一起交付）

| 任务ID | 新工作 | 通过条件 |
|---|---|---|
| POL-P01 | 定义GoalController输出与PolicyIO环境动作的交界，核对同一模型跨profile的IO兼容性。 | 没有双重归一化/重复推进；策略端未知绑定或IO差异提前失败。 |

输入：`docs/portability_spec.md`、`docs/migration_0_4_to_0_5.md`、`models.py`、`portability.py`、`runtime_interfaces.py`、`tests/test_portability.py`。本需求不包括多引擎联合运行或混合训练。共享任务逻辑、单次绑定和每后端证据三项均不能省略。


## 0.6 强制策略分离增量（取代旧的同容器策略假设）

| 任务ID | 必须实现 | 完成条件 |
|---|---|---|
| POL-R01 | 交付独立PolicyRuntime、五RPC服务、受限模型加载与健康/预热 | 策略镜像不装基准执行环境；epoch内模型固定 |
| POL-R02 | 历史、语言、RNG、隐藏状态、chunk、命令指纹与响应缓存 | 每步接收观测；重试不二次推理或消费队列 |
| POL-R03 | 实现真实计算watchdog、TLS与lease检查、错误分类、受限文件读取 | transport deadline不直接计模型失败；服务不提交成绩 |

共同输入：`docs/policy_separation_spec.md`、`docs/migration_0_5_to_0_6.md`、`contracts/policy.proto`、双规格Schema、`tests/test_policy_separation.py`。先运行 `make policy-demo`；真实GPU/权限/协调器仍按验收门实现，不能把本机替身直接发布。


## 0.6.1打包规范增量

业务API/RPC拓扑不变，同步严格模型并回归；不得从用户请求覆盖包/版本/镜像。

共同输入：generator_packaging_spec.md、generator_packages.py、两份新增Schema和tests/test_generator_packaging.py。
