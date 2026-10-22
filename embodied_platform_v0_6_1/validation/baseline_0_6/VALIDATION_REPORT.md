# 验证报告｜0.6.0

日期：2026-10-22。验证范围：本机 CPU 契约、Mock 和真实 loopback HTTP/gRPC；不是生产平台验收。

| 检查 | 本次实际结果 |
|---|---|
| pytest | **148 passed，0 failed/error/skipped**；见 junit.xml |
| HTTP | 35 个路径、37 个操作；OpenAPI 与生成源同步 |
| JSON Schema | 29 份；结构与相关请求/样例测试通过 |
| 训练 Protobuf | 29 messages / 9 enums / 4 RPC；字段及Mock回归 |
| 策略 Protobuf | 23 messages / 2 enums / 5 RPC；descriptor、序列化与真实gRPC |
| 模型权限与配对 | 环境不能取模型文件；策略不能取案例文件；身份不符不能提交成绩 |
| 推理时序 | 随机重放不消耗历史/RNG/chunk；序号/语言/缓存/epoch/错误分支通过 |
| 跨进程演示 | 环境主进程与独立策略子进程，3个toy控制步，4帧观测、3个动作；重放响应相同 |
| 原有网络回归 | HTTP评测claim/commit、训练Reset/Step、可移植任务两个MOCK绑定均退出0 |
| K8s结构 | 渲染两份ConfigMap、Policy Pod、Service、NetworkPolicy、环境Job；未调用API server |
| DOCX | 21页已渲染且逐页检查；不交付内部PNG |

## 证据文件

`junit.xml` 为全部测试结果；`network_demos.json`、`remote_policy_demo.json` 与 `demo_*.log` 为执行输出。测试依赖见 `requirements.tested.txt`。演示进程结束后已关闭本轮启动的服务，没有改动已有服务。示例令牌/图片/动作是Mock测试数据，不是用户真实模型或任务数据。

## 不能据此声称通过

未执行官方 protoc 编译或跨语言测试。当前使用受限离线 proto→descriptor 构造器及官方 Protobuf runtime；`make proto-official` 必须由SDK/QA在有工具的CI执行。

未构建真实环境/策略镜像，未部署K8s，未运行真实原生基准或模型，没有GPU性能和生产TLS/工作负载身份验证。SQL迁移未执行到PostgreSQL，双资源预留、ready检查、计算watchdog和孤立Pod回收只有规范与模板，尚无生产Controller实现。真实机器人规划/扩增生成器和训练平台参数更新仍是工程工作包。

PolicyCore是toy随机策略，异常分支用于协议测试；不能以其异常分类代替真实GPU/模型故障判断。HTTP评测演示手工提交合成成绩；独立策略演示运行真实本机RPC但只推进数值环境，两者都不能作为真实benchmark成绩。

## 复现

在独立合同工具环境按README安装依赖，执行 `make generate && make test`、`make policy-demo`。`make mock` 单独启动HTTP/训练gRPC，再执行原有三个demo。生产发布需完成G01..G10、可移植P01..P08、策略分离SP01..SP10。
