# 具身仿真平台 · 本地开发

本项目先实现本地运行的仿真工作台：React 前端、FastAPI 服务、SQLite 持久化和独立仿真子进程。目录可以容纳多个 benchmark；有实际适配器且依赖满足的组合可执行环境检查，检查结果再用于记录真实可用性。

## 启动

在项目根目录执行：

```bash
./scripts/setup_local.sh
./scripts/run_local.sh
```

打开 [本地工作台](http://127.0.0.1:8080)。平台工具环境使用根目录 `.venv`；SQLite、日志和结果保存在 `.local-data/`，服务重启后保留。安装和运行说明见 [本地开发说明](docs/local-development.md)。原生仿真器使用独立环境，不把其依赖混装进控制面环境。

本次真实执行和浏览器联调证据见 [本地验收记录](docs/validation-local.md)。

现支持真实画面预览、逐回合视频录制与回放，操作方法和新验收证据见 [可视化说明](docs/visualization.md)。

当前本地目录包括 Classic Control、MuJoCo Locomotion、robosuite、ManiSkill 和 Physics Lab；LIBERO保留明确标识的待接入入口。ManiSkill的PickCube/PushCube已在独立环境完成真实SAPIEN CPU物理及GPU图像检查。工作台根据实际依赖与适配状态决定可运行项。当前执行用途是环境检查，正式模型评分属于后续L4验收。

## 运行边界

- 原生 benchmark 使用固定原生绑定：LIBERO→MuJoCo、ManiSkill→SAPIEN、Isaac Lab→登记的 Isaac Sim 组合；选择 benchmark 不代表可以任意改换引擎。
- 正式可移植任务只发布已验证的绑定，每次运行固定一个组合；Physics Lab用于分别验证物理后端，不宣称已通过机器人任务基准。未安装、版本不匹配或尚无适配器的组合显示原因，不返回虚构成功结果。
- Isaac Sim 新接入目标固定 **6.2.0**，PhysX 与 Newton 是分别登记的物理后端。发现旧版本不表示 6.2 可用，也不覆盖已有运行环境。
- 随机/脚本策略用于环境检查；正式模型评分需要独立策略运行时、真实检查点和固定评测协议，两类结果必须分开。

## 设计和历史材料

[主设计](embodied_platform_v0_6_1/docs/engineering_design.md) 的“00.1 本地开发阶段决定”定义当前实现范围。`embodied_platform_v0_6_1/` 保留机器契约、历史 CPU Mock、数据库参考和集群发布门；本地开发不要求先部署 Kubernetes 或 PostgreSQL。

本地服务版本为 `0.8.0-local`，接口前缀 `/api`，可查看[本地API文档](http://127.0.0.1:8080/docs)。它暂不实现完整的0.6.1项目管理、模型注册与训练RPC协议。

原始 `validation/` 和 `SHA256SUMS.txt` 是 0.6.1 交付时的历史证据。源码/文档已经继续修订，因此原校验和不再描述当前工作树；旧报告中的 198 项通过不能代替本次改动验证。该目录的 `make mock` 是另一套合同联调替身，默认也使用8080端口，不能和本地工作台同时占用该端口。
