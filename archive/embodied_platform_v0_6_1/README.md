# 具身仿真平台｜工程开发包 0.6.1

> 工程整理说明：本历史工程位于 `archive/embodied_platform_v0_6_1/`；协议已集中到项目根 `contracts/`（从本目录访问为 `../../contracts/`）。原兼容软链接已撤除，历史验收报告与 SHA256SUMS 保留原始记录。

**先读 `docs/engineering_design.md` 或随包 Word，然后给每个工作包指派负责人。**
这是工程设计、冻结合同和可运行 Mock 的组合，不是完整生产平台。所有真实运行时/模型/集群验收项见 `docs/integration_gates.md`。

## 本地启动路径

在专门的合同工具环境中执行。优先使用本包测试环境的 Python 3.13；不要把这些依赖覆盖安装进现有 Isaac/LIBERO 环境。

```bash
python3.13 -m venv .venv
. .venv/bin/activate
pip install -r requirements.tested.txt
export PYTHONPATH=src
make generate
make test
make mock
```

端口已被占用时，在两个终端均设置 `export MOCK_HTTP_PORT=18080 MOCK_GRPC_PORT=50061` 后启动；不改机器契约。

新终端激活同一环境，再执行：

```bash
export PYTHONPATH=src
python tools/demo_evaluation.py
python tools/demo_training_client.py
```

HTTP：`http://127.0.0.1:8080/docs`；gRPC：`127.0.0.1:50051`。公共开发令牌为 `Bearer dev:project_a:developer`；内部为 `Bearer dev-worker`；数据通路为 `Bearer dev-data`。**仅本机 Mock，禁止作为生产鉴权使用或暴露公网。**

## 按组开始

| 组 | 开始文件 | 首个自验 |
|---|---|---|
| 前端 | `docs/work_packages/WP-FE.md`＋OpenAPI | 目录、注册模型、创建运行与完整性展示 |
| 控制面 | `WP-BE.md`＋`models.py`＋`db/` | 幂等、跨项目、事务、状态机 |
| 调度 | `WP-SCH.md`＋RunSpec Schema＋deploy/ | 重复 claim、fencing、取消/回收 |
| 引擎 | `WP-ENG.md`＋proto＋runtime_interfaces.py | reset/step、原生调用唯一、终态保持 |
| 策略 | `WP-POL.md` | 模型格式、共享 PolicyIO 和 golden 输出 |
| 数据 | `WP-DATA.md`＋Dataset/Episode Schema | T+1/T、归档安全、源家族 split |
| 训练 SDK | `WP-SDK.md`＋simulation.proto | 超时查询、同序号重放、新epoch reset |
| QA/SRE | `WP-QA.md`＋tests/＋integration_gates.md | CPU门禁与真实系统证据分别记录 |

## 合同的唯一来源

HTTP/manifest 字段源：`src/embodied_contracts/models.py`；导出的 OpenAPI/JSON Schema 用 `tools/export_contracts.py` 更新。RPC 字段号源：`contracts/simulation.proto` 与 `contracts/policy.proto`。不直接编辑导出文件。

本环境无官方 protoc。`build_proto.py` 只支持本 proto 使用的受限语法，并使用官方 Protobuf runtime 生成可用 descriptor/消息类，供离线 Mock。发布前必须在工程 CI 安装 grpcio-tools 后执行 `make proto-official`，并做目标语言互通。

## 什么可以运行

真实本机 HTTP 与 gRPC Mock；评测请求拆分、Worker claim/commit、覆盖率报告；toy 环境 Reset/Step、重试/缓存/poison 行为；标准分片 writer/validator；基于模型生成接口和 Schema；契约测试。

## 什么尚未实现或验证

生产 OIDC/TLS/持久化/资源隔离；真实 Kubernetes 调度与资源回收；模型真实 forward；规划/示范扩增算法；三个原生仿真器集成与 GPU 镜像。Mock 的生成/导入接口只验证准入并创建 BUILDING 数据对象，不异步生成机器人数据。没有后台任务“稍后补齐”。

DDL 与 Dockerfile/K8s 文件是工程实现输入，未在真实数据库/集群执行。`deploy/Dockerfile.runtime` 需要 ENG/SRE 提供受验证的 base image、完整 wheelhouse、requirements lock、runtime-release 和生产 sim-worker 实现；当前包不假装包含这些镜像。

## 版本和保留

本包新增 0.6.1 开发基线，未覆盖原始 v0.1–v0.6 附件。旧接口与当前变更对照在主文档第 15 章。测试事实见 validation/report.json；包内容摘要见 SHA256SUMS.txt。

## 保留0.5：同任务、多后端可选，单次运行仅一个引擎

先看 `docs/migration_0_4_to_0_5.md` 的变更，再看 `docs/portability_spec.md` 的字段/时序。原生评测不变；生成和训练仍提交一个 `compatibility_profile_id`。新增目录 `task-backend-bindings`，无Campaign、无热迁移、无自动跨引擎fallback。

`examples/portability/` 含两个MOCK绑定与三个真实后端DRAFT模板。DRAFT不含可用镜像/资产，不可部署。`make generate` 同步生成合同和示例；服务器运行时可执行 `python tools/demo_portability.py` 验证单选绑定与会话Describe，但它不运行真实机器人或生成示范。

新生成数据用v2元数据记录backend/binding与初始化，旧v1仍可读取；不要把旧数据来源不明的字段补成默认引擎。


## 0.6：首版强制独立策略服务

先看 `docs/migration_0_5_to_0_6.md`，再看 `docs/policy_separation_spec.md`。原生评测不改任务语义，但运行拓扑改成环境Job＋独立策略Pod；引擎镜像不包含被评测算法、不加载其权重，没有本地推理fallback。数据生成专家与训练平台职责不变。

无需先启动 `make mock` 即可运行以下独立进程演示；子进程自动选择空闲端口并退出：

```bash
export PYTHONPATH=src
make policy-demo
```

策略分离测试：`python -m pytest tests/test_policy_separation.py -q`。演示使用toy随机策略与数值环境，不是LIBERO或真实模型。`make mock` 本身不启动策略进程；不要据HTTP配对创建就认为生产模型已就绪。

生成双工作负载参考YAML：

```bash
python deploy/render_worker.py --spec examples/runspec.mock.json \
  --policy-spec examples/policy_worker.mock.json --allow-mock > /tmp/pair.yaml
```

仅演示结构；镜像为MOCK，引用的Secret/证书需SRE配置，禁止直接部署为真实作业。生成/训练继续使用原单引擎renderer。策略服务生产入口是 `policy-worker serve --work-spec ...`；本机替身入口是 `python -m embodied_mock.policy --spec ...`，二者不要混淆。

Mock新增角色 `dev-policy-worker` 只读策略工作规格及模型文件，`dev-policy` 只用于loopback策略RPC，原 `dev-worker` 无权下载权重。这些静态令牌不提供生产身份安全。固定模型/IO配对在catalog中注册，外部用户不能自填推理端点。


## 0.6.1打包修订

先读docs/generator_packaging_spec.md和docs/migration_0_6_to_0_6_1.md；镜像按用途选装生成插件，配方固定release。旧0.6证据在validation/baseline_0_6/，本轮证据在validation/。新增校验器与Mock可运行，真实wheelhouse/镜像/机器人专家未提供。
