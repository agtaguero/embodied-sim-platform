# RoboTwin

双臂任务目录与 clean/randomized 配置见[固定规格](../../config/runtime-specs/robotwin/)。
当前原生评测使用 `robotwin-serial-native.v3` 和 `/api/robotwin-serial-executions`。
旧 v2 平台候选执行及其历史读取已移除；模型前向验证使用 `/api/native-models/robotwin/validate`。

## 评测语义

平台加载固定的原始 `eval_remote_policy`，由其负责专家筛选、场景复用、语言、chunk、异常计数和录像。
完整默认范围为 50 任务、Easy/Hard 各 100 个有效回合；自定义数量必须进入冻结条件，
因为 test_num 同时影响语言生成，短调用不是完整调用前缀的等价替代。

策略使用头部及两腕三路真实相机、双臂 14 维绝对关节目标；
原生观测的关节字段是 drive target，不应称为实测 qpos。
Easy/Hard 语言、候选 seed 和有效回合归属遵循原始 evaluator。
平台记录实际原生返回，不用 slot 序号代替实际 seed，不另造候选补偿或恢复循环。
取消后整段调用重新尝试，旧尝试保留，只有当前完整结果参与统计。

## 数据

当前合成使用原生专家，任务、机器人、对象及背景资产全部匹配才可启动。
只在 setup_demo 阶段识别官方 UnStableError 为初始化拒绝；其他故障不能伪装为正常失败候选。
数据保留真实测量、逐物理子步的驱动目标/前馈力及有效掩码；密集命令不是单步动作向量。
旧自研扩增和跨引擎移植已退役，相关历史说明不作为现行能力。

新身份的原生流程、完整预算及媒体读取见[重测安排](../status.md)。
