# 具身仿真平台 · 本地开发

本项目是本地运行的具身仿真工作台：React 前端、FastAPI 服务、SQLite 持久化和独立仿真子进程。已完成的 `v0.9.0-local` 包含真实模型注册、CEM 训练、独立 gRPC 评测、多 benchmark、原生预览和逐回合录像。当前开发版本 `0.10.0-dev` 已接入并完成三种公开 VLA 的本机案例验收；安装和验收状态见[公开模型集成](docs/vla-models.md)。

## 启动

在项目根目录执行：

```bash
./scripts/setup_local.sh
./scripts/run_local.sh
```

打开 [本地工作台](http://127.0.0.1:8080)。工具环境使用根目录 `.venv`；SQLite、日志、模型和结果保存在 `.local-data/`，服务重启后保留。兼容的 CPU 任务使用根 Python 环境，存在依赖冲突的原生仿真器使用独立环境；控制面不导入原生引擎或加载模型权重。安装和运行说明见 [本地开发说明](docs/local-development.md)。

早期状态模式的真实执行和浏览器联调见 [历史本地验收记录](docs/validation-local.md)；后续原生 LIBERO、Isaac Lab 与模型链路见 [v0.9 验收](docs/validation-v0.9.json)，当前公开模型状态见 [VLA 集成说明](docs/vla-models.md)。

现支持真实画面预览、逐回合视频录制与回放，操作方法和新验收证据见 [可视化说明](docs/visualization.md)。

当前目录包括 Classic Control、MuJoCo Locomotion、robosuite、ManiSkill、Physics Lab、原生 LIBERO-10 和 Isaac Lab。LIBERO 提供 10 个任务、官方初始状态索引 `0–49`，可运行随机/零动作环境检查及真实相机录像；安装入口为 `./scripts/setup_libero.sh`。Isaac Lab 原生 Cartpole 已在独立 Sim 6.2 环境完成 PhysX / Newton 两后端与 RTX 录像验收；安装入口为 `./scripts/setup_isaaclab.sh`。工作台根据实际依赖与适配状态决定可运行项。

在“模型与训练”页面可以启动真实 MuJoCo `InvertedPendulum-v5` 训练、导入 `safetensors` 权重，随后执行固定 **10 回合 × 200 步、seeds 100000–100009** 的平台评测协议，并下载权重、manifest 和验证报告。训练回报与正式评测成绩分别展示，详见 [模型训练与评测](docs/model-training.md)。这是线性连续控制基线，不代表 VLA 能力，也不代表所有 benchmark 都支持模型评分。

GR00T N1.7、π0.5 和 OpenVLA-OFT **三个公开 VLA 均已通过真实 GPU 前向并可在前端评测**。同一 LIBERO-10 任务、初态和种子下，三者分别在 294、256、255 步达到原生成功条件，录像全部解码并在浏览器播放通过，实际动作可下载；这是一组固定案例的功能验收，不是完整套件成绩或模型排名。π0.5 另有任务切换和实时预览实测，累计七个指定案例六成功、一失败。详见[三个模型同案例证据](docs/validation-vla-same-case.json)。

独立官方 π0.5 对照已确认首帧输入和预处理逐位一致，同一固定输入的两次前向也与平台一致；完整独立运行的预测动作仍有数值差异，成功步数为 278 / 268，平台为 256。逐步一致性尚未通过，具体推理运行原因仍待定位，原始差异完整保留在[独立 QA 记录](scripts/QA/README.md)。

## 运行边界

- 原生 benchmark 使用固定原生绑定：LIBERO→MuJoCo、ManiSkill→SAPIEN、Isaac Lab→登记的 Isaac Sim 组合；选择 benchmark 不代表可以任意改换引擎。
- 正式可移植任务只发布已验证的绑定，每次运行固定一个组合；Physics Lab用于分别验证物理后端，不宣称已通过机器人任务基准。未安装、版本不匹配或尚无适配器的组合显示原因，不返回虚构成功结果。
- Isaac Sim 固定 **6.2.0**，PhysX 与 Newton 是分别登记的物理后端；本机 Physics Lab 已保存真实执行与画面证据。发现旧版本不表示 6.2 可用，也不覆盖已有运行环境。
- 随机/脚本策略用于环境检查；正式模型评分需要独立策略运行时、真实检查点和固定评测协议，两类结果必须分开。
- 当前是单机、单控制面部署，环境、训练器和策略通过独立子进程运行。完整集群 V1、机器人可移植任务、合成数据流水线尚未完成。

## 设计和历史材料

[主设计](embodied_platform_v0_6_1/docs/engineering_design.md) 的“00.1 本地开发阶段决定”定义当前实现范围。`embodied_platform_v0_6_1/` 保留机器契约、历史 CPU Mock、数据库参考和集群发布门；本地开发不要求先部署 Kubernetes 或 PostgreSQL。

本地服务版本为 `0.10.0-dev`，接口前缀 `/api`，可查看[本地 API 文档](http://127.0.0.1:8080/docs)。本地注册与训练使用持久化控制面、真实四 RPC 训练环境和独立策略 RPC；这不等于完整实现 0.6.1 的项目管理、发布资源和集群协议。

控制基线实测摘要见 [validation-models.json](docs/validation-models.json)，对应原生参考对照见 [validation-model-reference.json](docs/validation-model-reference.json)。最新宿主回归 `.venv/bin/python -m pytest tests_local -q` 为 **297 passed，27.37 秒**，详见 [VLA 集成验证](docs/validation-vla-integration.json)。实际模型闭环、前端录像和实时画面的证据见 [π0.5 验收](docs/validation-vla-pi05.json)、[任务切换及实时预览](docs/validation-vla-pi05-live.json)、[OFT 验收](docs/validation-vla-oft.json) 和 [GR00T 验收](docs/validation-vla-groot.json)。原始 HTTP 证据与后续修复测试分别记录，不把历史结果改写为新运行。

原始 `validation/` 和 `SHA256SUMS.txt` 是 0.6.1 交付时的历史证据。源码/文档已经继续修订，因此原校验和不再描述当前工作树；旧报告中的 198 项通过不能代替本次改动验证。该目录的 `make mock` 是另一套合同联调替身，默认也使用8080端口，不能和本地工作台同时占用该端口。
