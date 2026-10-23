# 从这里开始｜0.6.1

> 工程整理说明：本历史工程位于 `archive/embodied_platform_v0_6_1/`；协议已集中到项目根 `contracts/`（从本目录访问为 `../../contracts/`）。原兼容软链接已撤除，历史验收报告与 SHA256SUMS 保留原始记录。

先读 `docs/engineering_design.md`，按八份 `docs/work_packages/` 指派唯一接口负责人。

**本版强制独立评测策略运行时**：环境Job只负责仿真/评分/记录；策略Pod负责检查点、预处理、历史和动作序列；默认两个Pod，没有进程内fallback。每次合成/训练仍只用一个引擎，训练推理优化仍在训练平台。

已有0.5开发成果先读 `docs/migration_0_5_to_0_6.md`。具体新协议看 `docs/policy_separation_spec.md`、`contracts/policy.proto`、PolicyWorkerSpec/RunSpec Schema。

```bash
export PYTHONPATH=src
make generate
make test
make policy-demo
```

前端/管理/训练Mock另开终端 `make mock`，随后运行三个 `tools/demo_evaluation.py`、`demo_training_client.py`、`demo_portability.py`。不要把Mock冒充真实引擎或策略。

验证事实见 `validation/VALIDATION_REPORT.md`；真实发布要求 `docs/integration_gates.md` 的 G 门、可移植 P 门和策略分离 SP 门。`make proto-official` 及真实PostgreSQL/K8s/GPU/模型验收仍由工程团队完成。


## 0.6.1打包修订

先读docs/generator_packaging_spec.md和docs/migration_0_6_to_0_6_1.md；镜像按用途选装生成插件，配方固定release。旧0.6证据在validation/baseline_0_6/，本轮证据在validation/。新增校验器与Mock可运行，真实wheelhouse/镜像/机器人专家未提供。
