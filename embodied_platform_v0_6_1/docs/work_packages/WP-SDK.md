# WP-SDK｜训练平台与客户端

**责任边界：** 策略和优化器属于训练平台；客户端负责命令顺序、episode归属、重试恢复和历史清理。

负责人：由工程负责人指派。接口审阅方：契约负责人＋相关调用方。

## 输入与输出

输入：主文档、机器契约、对应 Mock 与 fixtures。输出：生产实现、模块单测、契约测试记录、已锁版本与部署说明；不以本文的 Mock 代替生产实现。

## 可直接分配的开发任务

| 任务ID | 必须实现 | 依赖契约 | 完成条件 |
|---|---|---|---|
| SDK01 | 由 protobuf 生成目标语言 client；Describe 后核对 release/shape/时钟/限额，拒绝不一致服务。 | simulation.proto；embodied_sdk/client.py | 官方 protoc 与跨语言 G02；不自行重编号或替换 worker_epoch 类型。 |
| SDK02 | 创建/续租/关闭会话，取得短期 TLS端点与token；每 shard 独立流水，一个在途变更命令。 | SessionCreate；ConnectionGrant | 训练请求无 model_id；token 不写轨迹和日志。 |
| SDK03 | 全batch Reset/Step，action_mask 精确覆盖 ACTIVE；按 episode_id 组织经验缓冲。 | StateBatch；valid_transition | DONE终态不再产生 transition；subset reset 切换历史并保留旧终态。 |
| SDK04 | RPC超时保留原请求与seq，先查 GetCommandResult；NOT_SEEN 同epoch重放；不盲增序号。 | 缓存状态表；第09章 | 接受后deadline丢响应仅推进一次；EXPIRED/POISONED 不能猜测状态继续训练。 |
| SDK05 | 新 epoch 标记数据中断并reset；模型更新仅改变后续action，定期评测另注册检查点。 | 业务错误恢复表 | 旧epoch的未决命令不在新epoch重放。 |
| SDK06 | 先用HTTP→gRPC demo 接入，再接真实环境完成一次采样及参数更新。 | tools/demo_training_client.py；G08 | 独立训练平台更新参数，sim容器没有策略推理。 |

## 独立开发和自测

tests/test_data.py＋network demo＋G02/G08；演示策略是 toy 常量动作，不是训练算法。

## 联调交接包

提交所实现的接口版本、endpoint/启动命令、成功与失败样例、测试命令与结果、日志/trace 示例、仍受限的能力及其错误码。调用方用同一批 golden 样例验收；不得通过私聊约定未入库的字段。

## 变更处理

需求超出冻结契约时：提 ADR → 双方确认 → 修改规范源 → 重新导出 → 更新 Mock/fixtures/test → 双方升级。禁止只改实现或只改文档。


## 0.5 可移植任务增量（必须与原任务一起交付）

| 任务ID | 新工作 | 通过条件 |
|---|---|---|
| SDK-P01 | Describe验证新字段10/11与申请时profile/binding；保持4RPC和序列恢复逻辑。 | 会话恢复保持binding，仅epoch变化；换引擎新建会话并清空策略历史。 |

输入：`docs/portability_spec.md`、`docs/migration_0_4_to_0_5.md`、`models.py`、`portability.py`、`runtime_interfaces.py`、`tests/test_portability.py`。本需求不包括多引擎联合运行或混合训练。共享任务逻辑、单次绑定和每后端证据三项均不能省略。


## 0.6 强制策略分离增量（取代旧的同容器策略假设）

| 任务ID | 必须实现 | 完成条件 |
|---|---|---|
| SDK-R01 | 与ENG共用轻量PolicyClient；训练simulation四RPC不变 | 策略客户端不依赖模型框架；token/epoch检查与请求保留 |
| SDK-R02 | 验证训练侧PolicyIO与评测策略服务的golden一致性 | 训练仍自行推理优化，不调用评测PolicyPod训练 |

共同输入：`docs/policy_separation_spec.md`、`docs/migration_0_5_to_0_6.md`、`contracts/policy.proto`、双规格Schema、`tests/test_policy_separation.py`。先运行 `make policy-demo`；真实GPU/权限/协调器仍按验收门实现，不能把本机替身直接发布。


## 0.6.1打包规范增量

业务API/RPC拓扑不变，同步严格模型并回归；不得从用户请求覆盖包/版本/镜像。

共同输入：generator_packaging_spec.md、generator_packages.py、两份新增Schema和tests/test_generator_packaging.py。
