# 工程结构改进计划（2026-11-15）

本文是 2026-11-15 工程结构评审所列 10 项改进的**现行进度与剩余事项清单**，基点 `main@212b09a`。
已完成部分的经过、命令和验收数据见[结构评审与整理记录](structure-review-20261115.md)及其两份验收 JSON；
本文只描述当前状态和后续安排。完成一项后更新本页状态，实施经过另写带日期的阶段记录。

## 进度总览

| # | 问题 | 状态 | 已完成 | 剩余 |
|---|---|---|---|---|
| 1 | 执行身份按“路径 + 内容”哈希，目录结构难以调整 | 未开始 | — | [B1](#b1-生成-worker-摘要与公共身份文件) |
| 2 | 生成模块按任务复制扩张 | 未开始 | — | [C1](#c1-生成-provider-去重) |
| 3 | 跨基准耦合与循环导入 | 未开始 | — | [B2](#b2-抽取共享原生层并解除循环导入) |
| 4 | 后端顶层命名空间过平 | 未开始 | — | [C2](#c2-后端顶层模块按领域归组) |
| 5 | `docs/` 平铺、多类文档混放 | 部分完成 | 导航补全（43 篇）、放置与命名约定、链接/锚点/导航检查 | [A5](#a5-文档分目录与单一现行布局说明) |
| 6 | 验收证据命名混乱、体积大、分散 | 部分完成 | 新增文件命名与 200 KB 约定 | [A6](#a6-验收资料索引与新增文件检查) |
| 7 | `config/` 说明过时、混入代码 | 完成 | README 覆盖全部子目录；新增程序放 `scripts/setup/` 的规则 | 存量脚本按身份约束保留，不作为待办 |
| 8 | 缺少基础工程配置 | 部分完成 | 裸 `pytest` 可用、致命错误类 lint、`static_checks.sh` | [A1](#a1-ci)、[A7](#a7-扩大-lint-范围)、[A8](#a8-可安装包与-pyprojecttoml) |
| 9 | 测试平铺 | 主体完成 | 8 个领域包、每测恢复 `os.environ`、布局检查 | [A2](#a2-按任务复制的测试改为参数化)、[A3](#a3-测试标记) |
| 10 | 前端平铺 | 主体完成 | 测试加载器与路径解耦、`shared/` 与 `features/` 分目录 | [A4](#a4-拆分-apptsx) |

合计：完成 1 项（7），主体完成 2 项（9、10），部分完成 3 项（5、6、8），未开始 4 项（1–4）。
未开始的 4 项都受执行身份约束，需要用户决定并安排正式重验。

## 先读：执行身份如何约束整理

- **生成 provider 身份**：`local_platform/generation/provider_registry.py` 的 `code_identity` 对注册 JSON、模块、
  `sources` 清单与 `COMMON_SOURCES` 计算 `{相对路径: SHA-256}`。`COMMON_SOURCES` 包括
  `local_platform/__init__.py`、`local_platform/runtime_paths.py`、`generation/__init__.py`、`provider_registry.py`、
  `generation/worker.py`、`generation/dataset.py`。
- **生成准入**：`generation/catalog.py` 用“配方 + 执行条件（含 provider 身份）”的指纹与
  `config/generation/capability-gate.json` 中 238 个配方的证据比对。改动或移动 `COMMON_SOURCES` 任一文件，
  78 个 provider 的身份全部变化，238 个配方的准入同时失效。
- **生成 worker 摘要**：`generation/worker.py` 的 `code_identity` 覆盖 `generation/` 下全部 `*.py` 与 `providers/*.json`；
  冻结计划保存该摘要，不一致即拒绝。它不进入准入指纹，变化只要求重新冻结计划，不撤销准入。
- **模型与评测侧**：例如 `robocasa_execution/model_registry.py` 把 `robocasa_execution/*.py`、`robotwin_execution` 的
  `model_registry.py`/`policy.py`/`io.py`、`model_control.py`、`native_processes.py`、`runtime_identity.py`、
  `vla/control.py`、`runners/robocasa.py`、`runtime_paths.py` 及 `evaluation_protocols` 的 3 个文件纳入模型运行身份；
  ManiSkill、Simpler、RoboDojo 的 preflight 列出 `native_processes.py`、`native_input_identity.py`、
  `native_execution_service.py` 与 `scripts/lib/runtime_paths.sh` 等；`composed_tasks/service.py` 哈希自身。
- **每批整理前**按 [2026-11-13 影响清单](validation/generation-layout-baseline-20261113.json)的结构
  （provider、worker、采集后端、runner、外部消费者身份及受影响证据）生成基线，整理后逐项比对，只为实际变化的身份安排重验。

## 阶段 A：不改受身份约束的文件，可直接实施

### A1 CI

- **现状**：没有 CI。云端 4 核容器全量回归约 7.5 分钟，前端构建与测试约 20 秒。
- **做法**：GitHub Actions 在推送 `main` 与 `claude/*` 时运行 `static_checks.sh`、全量 pytest、前端构建与测试；
  纯文档提交只跑静态检查。依赖用 `config/requirements/local.lock.txt` 与 `npm ci`。
- **已知环境限制**：云端现有 2 项失败。`test_share_frozen_arrays` 的只读目录检查在 root 下不触发，非 root 的托管 runner 应能通过；
  `test_resource_execution` 的 worker 固定使用 EGL，需要在 runner 安装 Mesa EGL，或在 CI 中按 A3 的标记显式排除并写明原因。
- **需要决定**：是否启用、运行频率、Actions 额度。推送 `.github/workflows/` 可能需要令牌的 workflow 权限；
  若推送被拒，会连带阻塞同一 `main` 的推送，建议由用户在 GitHub 页面添加工作流或先确认权限。

### A2 按任务复制的测试改为参数化

- **现状**：`tests/generation/` 中 12 个 `test_generation_source_replay_*_*` 共 5,667 行（两两相似度约 0.86），
  10 个 `test_generation_ppo_*` 共 3,391 行，12 个 `test_robocasa_mimicgen_*_source` 共 2,058 行。
- **做法**：把共同流程提取为同包辅助模块，每个任务的差异写成参数表，用 `pytest.mark.parametrize` 生成用例。
  测试不在身份清单内，不触发重验。被测的生成代码仍是复制的，见 C1。
- **验收**：迁移前后逐项列出断言覆盖（每个旧用例对应哪个新参数化用例），全量结果逐项一致；不得因合并而减少断言。

### A3 测试标记

- **现状**：没有自定义标记；86 项跳过依靠文件内的 `skipif`/`skip`，无法一次选出“需要原生环境/GPU/EGL”的测试。
- **做法**：在 `pytest.ini` 注册 `native`、`gpu`、`egl` 等标记并启用 `--strict-markers`，只用于**选择**（如 CI 用 `-m "not egl"`），
  不自动跳过：环境缺失时在本机仍应明确失败，符合现有“不以目录存在代替执行通过”的原则。

### A4 拆分 App.tsx

- **现状**：`apps/web/src/App.tsx` 554 行，共定义 13 个组件：除 `App` 的路由与布局外，还有运行历史、删除确认、创建运行、批次、运行表、运行详情、结果、轨迹、系统面板及若干小组件。
- **做法**：运行相关组件移入 `features/runs/`，`App.tsx` 只保留路由、布局与总览。新文件名在 `src/` 下必须唯一（`source-files.test.cjs` 检查）。
- **注意**：`polling.test.cjs`、`evaluation-navigation.test.cjs`、`run-media.test.cjs` 直接渲染 `App.tsx`，测试加载器会把未映射的相对导入替换为空组件；
  拆出的组件必须加入这些测试的加载映射，否则测试会静默少测。这一步会改变构建产物，除构建与全部前端测试外，还需做一次真实页面检查。
- **可选**：构建时 `index` 包 815 KB、`AssetPreview` 包 684 KB（three.js）超过 500 KB 警告线，可另行评估按路由拆包。

### A5 文档分目录与单一现行布局说明

- **现状**：`docs/` 顶层 99 篇 Markdown 平铺（含 README）。“当前布局”分散在根 README、`project-layout.md`、`runtime-layout.md`、
  `data-retention.md`、`storage-layout-20261113.md`，其中 `project-layout.md` 317 行中约 170 行是迁移历史。
  `native-synthesis-progress.md`（3,700 行）、`native-modules-progress.md`（3,641 行）、`data-generation-benchmark-plan.md`（1,500 行）过长。
- **做法**：按用途建子目录（如 `guides/`、`design/`、`benchmarks/`、`records/YYYY-MM/`、`progress/`），迁移时同步更新全部相对链接，
  在 `project-layout.md` 迁移表登记旧路径；把 `project-layout.md` 中的迁移经过移入阶段记录，只保留现行布局；超长进度文档按阶段拆分。
- **约束**：`docs/lerobot-export.md` 的路径写在 `local_platform/generation/exports.py` 的错误提示中，改该文件会改变生成 worker 摘要，
  因此该文档保持原位；历史验收 JSON 中的文档路径不回写。`tests/tooling/test_doc_links.py` 的导航检查目前只覆盖 `docs/*.md`，
  分目录后需扩展到子目录。

### A6 验收资料索引与新增文件检查

- **现状**：`docs/validation/` 486 个 JSON、约 9.1 MB；75 个无 `validation-` 前缀，183 个文件名无日期，最大 472 KB。
  另有证据位于 `scripts/QA/evidence/`（8 个）和 `config/runtime-specs/*/`（9 个验收或对照文件）。
- **约束**：已有文件被 `generation/capture_catalog.py`、`generation_control/display.py`、`capability-gate.json`、测试基线和
  多个脚本按路径引用，不改名、不移动。
- **做法**：提供只读索引脚本（按领域、日期、类型、体积列出）；新增一项测试，要求不在“既有文件清单”中的 JSON 满足
  [命名与 200 KB 约定](README.md#放置与命名约定)，既有清单一次生成后只减不增。

### A7 扩大 lint 范围

- **现状**：`ruff.toml` 只启用致命错误类规则。pyflakes 全部规则共 272 处：`tests/` 226、`local_platform/` 40、`scripts/` 5、`config/` 1。
  此前记录写的“多在受身份约束的源码中”不准确，大部分在测试中。
- **做法**：对 `tests/` 先把共享 fixture 移入各包的 `conftest.py`，再启用 F401/F811。现有 92 处 F811 是“导入 fixture 后以同名参数使用”的
  pytest 写法，并非重复的测试函数；这些导入不能直接用 `--fix` 删除，否则测试会找不到 fixture。
  `local_platform/` 与被身份清单引用的脚本继续只用致命错误类规则（`per-file-ignores`），不对已有文件执行 `ruff format`。
  `runners/maniskill.py:259` 的无效 `noqa` 写法受身份约束，暂不修改。

### A8 可安装包与 pyproject.toml

- **现状**：`scripts/` 中 59 处、`tests/` 中 2 处 `sys.path.insert`；`run_local.sh` 导出 `PYTHONPATH`；版本号只在 README 与 `package.json`。
- **约束**：版本号不能写入 `local_platform/__init__.py`（在 `COMMON_SOURCES` 中）。根目录 `pyproject.toml` 会被 `uv` 识别为项目：
  与其 `requires-python` 不一致的环境（如 Python 3.8 的作者入口回归环境）执行 `uv venv` 会出现警告，`uv run`/`uv sync` 会尝试同步该项目。
  `scripts/validation/` 中被 `generation/libero_registry_validation.py` 引用的 4 个脚本和 `scripts/lib/runtime_paths.sh` 受身份约束，不应修改。
- **需要决定**：是否需要把控制面做成可安装包。收益主要是去掉脚本中的路径修补，属于可选项。

## 阶段 B：需要决定，并安排一次集中重验

### B1 生成 worker 摘要与公共身份文件

- **问题**：worker 摘要覆盖整个 `generation/`，任何文件改动都会使全部冻结计划需要重新冻结；provider 身份以相对路径为键，纯移动也会改变身份。
- **代价**：`generation/worker.py` 本身在 `COMMON_SOURCES` 中，收窄摘要必须修改它，因而 78 个 provider 的身份全部变化、238 个配方准入全部失效，
  需要逐配方重新做原生验收。
- **建议**：不单独实施。worker 摘要变化只要求重新冻结计划，日常代价较低。若将来因环境升级等原因本来就要全量重验生成配方，
  再一并完成：把身份计算移出 `worker.py`；把 worker 摘要收窄为 worker 实际执行的公共代码；重新审视 `COMMON_SOURCES` 的范围。

### B2 抽取共享原生层并解除循环导入

- **现状**：`robocasa_execution/model_registry.py` 继承 `RoboTwinModelRegistry` 并导入 `_http`、`_runtime_identity`、`_snapshot`、`_sha`；
  `robocasa_execution/process.py` 导入 `robotwin_execution` 的 `_sha`、`_validate_rng`、`process_identity` 等；
  `robocasa_serial/service.py` 导入 `robotwin_execution.model_registry.process_environment`；`simpler_execution/preflight.py` 导入
  `robodojo` 的 `safe_target`、`verify_file`。顶层存在 7 组双向导入：`model_control` 与 `robotwin_execution`、`robocasa_execution`、`vla`
  之间（执行租约与回收函数），以及 `generation`↔`generation_control`、`data_assets`↔`generation`、`integration`↔`vla`、`runners`↔`vla`。
- **做法**：新建共享原生层（如 `local_platform/native/`）承载进程环境、摘要计算、执行租约与回收，各基准包只依赖该层；
  执行租约移出 `model_control.py`，消除与模型注册表的循环。
- **代价**：上述文件在 RoboCasa、RoboTwin 模型运行身份和多个 preflight 清单中，变化后需要对相关模型做正式“重新验证”，并检查评测 preflight。
- **建议**：与下一次计划内的模型重新验证合并安排，按基准分批实施。

## 阶段 C：按批次重验推进

### C1 生成 provider 去重

- **现状**：12 个 `source_replay_*` 子包（每个约 550–600 行）与 11 个 `native_ppo_*` 子包两两相似度 83–92%；
  `generation/` 内跨模块导入 `_` 前缀名称 123 处。准入证据中 ManiSkill PPO 配方 24 个、ManiSkill 源示范重放配方 18 个，合并时这些配方需要逐个重验。
- **做法**：新 provider 立即采用“共享实现 + `config/generation/` 参数表”，不增加重验负担。存量按家族分批合并：
  每批只改变选中 provider 的身份，受影响配方按 [独立 provider 整理](native-provider-layout.md) 的方式做 NATIVE_VALIDATION
  （1 条完整成功轨迹及 LeRobot 导出读回，固定预算），其余 provider 身份必须不变。共享辅助函数改为公开名称。
- **建议顺序**：先 ManiSkill PPO 家族，再 ManiSkill 源示范重放家族。

### C2 后端顶层模块按领域归组

- **现状**：`local_platform/` 顶层 36 个子包加 28 个模块，同一领域分散，如 `benchmarks/` 与 `benchmark_*.py`、`evaluation/` 与
  `evaluation_*.py`、9 个 `native_*.py`、模型相关 5 处、资源相关 4 个包。
- **受身份清单显式引用的顶层模块**：`__init__.py`、`runtime_paths.py`（二者在 `COMMON_SOURCES` 中）、`worker.py`、
  `benchmark_catalog.py`、`benchmark_context.py`、`runtime_identity.py`、`native_processes.py`、`native_input_identity.py`、
  `native_execution_service.py`、`model_control.py`。其余模块未发现字符串引用，但仍可能经目录通配或 `__file__` 进入身份，迁移前须按上文做影响清单。
- **做法**：第一批只迁移影响清单确认不进入任何身份的模块（参照 2026-11-13 第 3 阶段的控制面归组）；受身份约束的模块与 B2 或计划内重验合并。

## 其他发现

- **测试间环境泄漏**：RoboCasa MimicGen 运行时、软件 EGL 选择器等在进程内调用 `os.environ.setdefault('MUJOCO_GL', 'egl')`，
  `robocasa_serial/worker.py` 写入 `IMAGEIO_FFMPEG_EXE`。测试侧已由 `tests/conftest.py` 隔离；这些写入在生产环境中发生于 worker 子进程，
  如有控制面进程内调用的路径，需单独评估。
- **前端源码文件名必须唯一**：测试加载器按文件名定位源码，重名会使 `source-files.test.cjs` 失败。

## 建议顺序与待决定事项

1. 用户决定 A1（CI）后先实施，为后续改动提供自动回归。
2. A3、A2：先加标记，再做测试参数化。
3. A4、A5、A6、A7 按需推进，均不触发重验。
4. A8 视是否需要打包再定。
5. B1、B2、C1、C2 只在用户确认、并有计划内重验窗口时实施。

需要用户决定：

- A1 是否启用 CI 及运行频率；
- A8 是否需要可安装包；
- B1、B2、C1、C2 的重验窗口与先后顺序。
