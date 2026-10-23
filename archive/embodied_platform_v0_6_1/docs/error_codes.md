# 错误合同与恢复表

版本0.6.1。HTTP错误使用 Problem；RPC业务错误使用 BusinessError。transport status 与业务错误不得混为一谈。

## HTTP

Problem 必有 type/title/status/detail/instance/code/request_id，另有 retryable 和 violations。422为类型/Schema错误；缺失必须的 Idempotency-Key header 由请求校验返回422，空键或过长键返回400。401身份缺失，403权限不足；跨项目资源按404隐藏。429/503可按退避恢复，其余必须结合 code 修正请求/状态。

| code | HTTP | 含义／定位提示 |
|---|---|---|
| `ARTIFACT_IMMUTABLE` | 409 | cannot replace completed artifact |
| `ARTIFACT_NOT_READY` | 409 | artifact state or fingerprint mismatch |
| `ATTEMPT_FINISHED` | 409 | terminal finish result is immutable |
| `CANCELLED` | 409 | commit barrier closed |
| `CASE_NOT_ASSIGNED` | 409 | result is outside attempt assignment |
| `EVIDENCE_REQUIRED` | 409 | mock cannot certify a real runtime release |
| `FORBIDDEN` | 403 | not a worker output |
| `GENERATOR_UNAVAILABLE` | 409 | 按 detail 定位，客户端分支只看 code |
| `IDEMPOTENCY_CONFLICT` | 409 | key was used for another request |
| `IDEMPOTENCY_KEY_REQUIRED` | 400 | 1..128 character Idempotency-Key required |
| `IMMUTABLE_RELEASE` | 409 | new release_id required |
| `INCOMPATIBLE_MODEL` | 409 | IO/format mismatch |
| `INCOMPATIBLE_PROFILE` | 409 | recipe/profile |
| `INVALID_ARGUMENT` | 422 | SCRIPT_PLANNER must not supply a source dataset |
| `JOB_NOT_RUNNABLE` | 409 | 按 detail 定位，客户端分支只看 code |
| `LEASE_HELD` | 409 | another instance owns this attempt |
| `MODEL_NOT_READY` | 409 | 按 detail 定位，客户端分支只看 code |
| `MODE_UNSUPPORTED` | 409 | profile is not a session profile |
| `NOT_FOUND` | 404 | attempt |
| `PAYLOAD_TOO_LARGE` | 413 | mock upload limit 16 MiB |
| `PRESET_NOT_AUTHORIZED` | 409 | unknown or incompatible training preset |
| `QUOTA_EXCEEDED` | 429 | mock active-env quota = 32 |
| `REAL_MODEL_VALIDATION_REQUIRED` | 409 | no real model inference in this mock |
| `REFERENCE_KIND_MISMATCH` | 409 | 按 detail 定位，客户端分支只看 code |
| `RELEASE_NOT_PUBLISHED` | 409 | 按 detail 定位，客户端分支只看 code |
| `RESULTS_INCOMPLETE` | 409 | missing assigned results |
| `RESULT_CONFLICT` | 409 | logical key already has a different accepted result |
| `RESULT_NOT_COMMITTED` | 404 | no accepted result |
| `RUN_SPEC_MISMATCH` | 409 | commit fingerprint |
| `SESSION_EXPIRED` | 409 | cannot resurrect expired session |
| `SESSION_NOT_READY` | 409 | session is not active |
| `SOURCE_DATA_INCOMPATIBLE` | 409 | dataset is unavailable, wrong task, or TEST split |
| `SOURCE_DATA_REQUIRED` | 409 | augmentation requires source dataset |
| `SOURCE_FIELDS_MISSING` | 409 | source is not qualified for this recipe |
| `STALE_FENCE` | 409 | lease expired or superseded |
| `UNAUTHENTICATED` | 401 | development worker credential required |
| `WRONG_JOB_KIND` | 409 | evaluation report only |

生产网络/存储暂不可用可返回503；未处理错误对外500且日志记录request_id，不暴露堆栈/凭据。Mock并不覆盖所有生产故障注入。

## gRPC 恢复不变量

`command_accepted` 是 optional：缺省表示未知，不等于 false。`physics_effect` 是判断能否继续数据的依据之一。

| 情况 | accepted / effect | 客户端动作 |
|---|---|---|
| Schema/动作/episode不匹配，尚未接受 | false / NOT_STARTED | 修正请求后使用 next_command_seq；不要新增一次虚构转移 |
| RPC deadline / transport UNAVAILABLE | 未知 | 保留原命令，查询同epoch GetCommandResult；不要立即更换序号 |
| IN_PROGRESS | 已接受 | 等待或查询同seq，不提交下一变更 |
| COMPLETED | 已接受 | 消费缓存结果；仅成功有效转移进入训练buffer |
| NOT_SEEN，同一存活epoch | 未接受 | 重发完全相同业务请求 |
| RESULT_EXPIRED | true / MAY_HAVE_OCCURRED | 不重做旧动作；放弃缺失转移并reset或重建 |
| STALE_WORKER_EPOCH / LEASE_EXPIRED / SESSION_CLOSED | accepted未知 / MAY_HAVE_OCCURRED | 重新查询控制面；新epoch必须reset，旧命令不跨epoch重放 |
| EXECUTION_INTERRUPTED / SHARD_POISONED | 可能有副作用 | 标记轨迹中断，重建shard/session并reset，不使用半批结果 |

## RPC 枚举值（字段号源为 simulation.proto）

### BusinessErrorCode

| 名称 | 数值 |
|---|---|
| `BUSINESS_ERROR_CODE_UNSPECIFIED` | 0 |
| `BUSINESS_ERROR_CODE_INVALID_REQUEST` | 1 |
| `BUSINESS_ERROR_CODE_PROFILE_MISMATCH` | 2 |
| `BUSINESS_ERROR_CODE_INVALID_TENSOR` | 3 |
| `BUSINESS_ERROR_CODE_INVALID_ACTION_MASK` | 4 |
| `BUSINESS_ERROR_CODE_ACTION_OUT_OF_BOUNDS` | 5 |
| `BUSINESS_ERROR_CODE_EPISODE_MISMATCH` | 6 |
| `BUSINESS_ERROR_CODE_NO_ACTIVE_ENVIRONMENTS` | 7 |
| `BUSINESS_ERROR_CODE_SUBSET_RESET_UNSUPPORTED` | 8 |
| `BUSINESS_ERROR_CODE_SEQUENCE_CONFLICT` | 9 |
| `BUSINESS_ERROR_CODE_OUT_OF_ORDER` | 10 |
| `BUSINESS_ERROR_CODE_SHARD_BUSY` | 11 |
| `BUSINESS_ERROR_CODE_RESULT_EXPIRED` | 12 |
| `BUSINESS_ERROR_CODE_STALE_WORKER_EPOCH` | 13 |
| `BUSINESS_ERROR_CODE_SHARD_NOT_READY` | 14 |
| `BUSINESS_ERROR_CODE_SHARD_DRAINING` | 15 |
| `BUSINESS_ERROR_CODE_SHARD_POISONED` | 16 |
| `BUSINESS_ERROR_CODE_SESSION_CLOSED` | 17 |
| `BUSINESS_ERROR_CODE_LEASE_EXPIRED` | 18 |
| `BUSINESS_ERROR_CODE_SESSION_BUDGET_EXHAUSTED` | 19 |
| `BUSINESS_ERROR_CODE_LIMIT_EXCEEDED` | 20 |
| `BUSINESS_ERROR_CODE_EXECUTION_INTERRUPTED` | 21 |

### RecoveryAction

| 名称 | 数值 |
|---|---|
| `RECOVERY_ACTION_UNSPECIFIED` | 0 |
| `RECOVERY_ACTION_FIX_REQUEST` | 1 |
| `RECOVERY_ACTION_QUERY_OR_REPLAY_SAME_COMMAND` | 2 |
| `RECOVERY_ACTION_RECONNECT_SAME_EPOCH` | 3 |
| `RECOVERY_ACTION_RESET_SHARD_OR_RECREATE_SESSION` | 4 |
| `RECOVERY_ACTION_RECREATE_SESSION_AND_RESET` | 5 |
| `RECOVERY_ACTION_RENEW_VIA_CONTROL_PLANE` | 6 |
| `RECOVERY_ACTION_NONE` | 7 |

### PhysicsEffect

| 名称 | 数值 |
|---|---|
| `PHYSICS_EFFECT_UNSPECIFIED` | 0 |
| `PHYSICS_EFFECT_NOT_STARTED` | 1 |
| `PHYSICS_EFFECT_MAY_HAVE_OCCURRED` | 2 |

### ResultCacheStatus

| 名称 | 数值 |
|---|---|
| `RESULT_CACHE_STATUS_UNSPECIFIED` | 0 |
| `RESULT_CACHE_STATUS_IN_PROGRESS` | 1 |
| `RESULT_CACHE_STATUS_COMPLETED` | 2 |
| `RESULT_CACHE_STATUS_NOT_SEEN` | 3 |
| `RESULT_CACHE_STATUS_EXPIRED` | 4 |


## 0.5准入错误（HTTP 409，除特别注明）

| code | 消费者处理 |
|---|---|
| BINDING_MISMATCH | 任务/运行时/IO/机器人/控制器/后端不匹配，重新选择已发布profile |
| MODE_NOT_VALIDATED | 该后端没有当前用途的验证证据，不启动Job |
| SEMANTIC_STATE_MISMATCH / SEMANTIC_STATE_MISSING | 必需语义字段/Schema缺失，交ENG适配 |
| GOAL_SCHEMA_MISMATCH / GOAL_UNSUPPORTED | 生成器目标与控制器不兼容 |
| SOURCE_BINDING_MISMATCH | 默认禁止跨绑定动作回放，选择显式retarget配方 |
| RETARGET_NOT_VALIDATED | 缺少已注册转换器/源数据资格 |
| NATIVE_EVALUATION_REQUIRED | 原生评测路径不接受可移植移植任务 |
| REAL_GENERATION_REQUIRED | Mock没有真实生成与数据发布实现，不当作生产失败或成功 |

额外backend数组、镜像、热切换参数因extra=forbid返回422；同幂等键改profile返回409 IDEMPOTENCY_CONFLICT。


## 0.6 远程策略错误

| code / 状态 | 来源 | 必须处理 |
|---|---|---|
| POLICY_EXECUTION_NOT_REGISTERED | HTTP 409 | 缺少已发布配对，不创建工作负载 |
| POLICY_EXECUTION_AMBIGUOUS | HTTP 409 | 同环境+适配器配对不唯一，内部修正目录 |
| POLICY_IDENTITY_MISMATCH | HTTP 409 | 成绩的模型/manifest/runtime/adapter/profile/epoch不符，拒绝提交 |
| FORBIDDEN | HTTP 403 | 请求模型或案例产物不属于当前角色授权范围 |
| STALE_POLICY_EPOCH / SCOPE_MISMATCH | Policy RPC业务错误 | 拒绝旧上下文，重新查询控制面；不可当作NOT_SEEN |
| OPEN_CONFLICT / EPISODE_CLOSED | Policy RPC业务错误 | 不用重复Open清历史，不复活已关闭episode |
| INFERENCE_SEQUENCE_CONFLICT / OUT_OF_ORDER | Policy RPC业务错误 | 同序号内容不一致或跳号；停止并查本地账本 |
| BUSY | Policy RPC业务错误 | 已有在途Act，查询原请求，不排队第二个 |
| INVALID_OBSERVATION / CONTEXT_MISMATCH | Policy RPC业务错误 | 修复白名单、张量或语言版本；未接受不得消费seq |
| POLICY_ERROR / CONTEXT_POISONED | Policy RPC业务错误 | 已接受错误不重新推理；按冻结分类结束episode |
| EXPIRED | 查询缓存状态 | 动作无法可靠恢复，中断未完成episode，禁止补算旧帧 |
| DEADLINE_EXCEEDED / UNAVAILABLE | gRPC transport | 先查询同scope/seq；不可直接计模型失败或推进环境 |

精确error字符串及command_accepted以proto与Mock返回为准；部分生产故障码需在实现PR中加入合同测试。生产工作负载认证、计算watchdog与资源故障分类不是静态Mock token能够证明的。


## 0.6.1打包错误

详见generator_packaging_spec.md第6节。版本/能力不匹配为准入409；wheel、lock、库存或入口错误为构建/配置失败，不计为策略/任务失败。
