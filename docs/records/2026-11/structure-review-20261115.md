# 工程结构评审与低风险整理（2026-11-15）

基点 `main@a95aaa3`，云端会话分支 `claude/nice-faraday-t9rsgs`。用户先要求只读评审工程组织结构，
再要求实施评审中“零或低风险、不碰执行身份”的第一档改进。本轮不改变 `local_platform/`、
provider 注册、运行规格、协议、模型、数据格式或任何受身份约束的文件。

## 评审结论

顶层分工（`local_platform/`、`apps/web/`、`config/`、`contracts/`、`tests/`、`scripts/`、`docs/`）与
忽略目录边界合理。主要问题及其约束：

| 问题 | 现状 | 处理档位 |
|---|---|---|
| 执行身份按文件路径与内容哈希 | `generation/provider_registry.py` 以相对路径为键；`generation/worker.py` 的摘要覆盖整个 `generation/` 的 `*.py` | 需用户决定：收窄 worker 摘要范围需一次正式重验 |
| 生成模块复制式扩张 | 12 个 `source_replay_*`、11 个 `native_ppo_*` 子包两两相似度 83–92%；子包间 123 处导入 `_` 前缀名称 | 按批次重验推进；新 provider 优先参数化 |
| 跨基准耦合与循环导入 | `robocasa_execution` 继承 `RoboTwinModelRegistry` 并导入其私有函数；`simpler_execution` 依赖 `robodojo`；`model_control` 与两个模型注册表互相导入 | 需用户决定：抽取共享原生层并重验 |
| 后端顶层过平 | 36 个子包加 28 个模块 | 先迁不受身份约束的模块 |
| 文档导航缺口 | 100 篇 `docs/*.md` 中 43 篇未从 `docs/README.md` 列出，8 篇无任何入链；1 处坏锚点 | **本轮已处理** |
| 验收资料命名与体积 | `docs/validation/` 484 个 JSON、约 9 MB；75 个无 `validation-` 前缀，183 个文件名无日期 | **本轮定约定**；已有文件被代码按路径引用，不改名 |
| `config/` 说明过时 | README 未覆盖 `generation/`、`evaluation-protocols/`、`generation-workbench/` | **本轮已处理** |
| 基础工程配置 | 裸 `pytest` 无法导入 `local_platform`；无 lint 配置；无 CI | **本轮处理 pytest 与 lint**；CI 待定 |
| 测试平铺 | 326 个文件；测试模块之间按裸模块名互相导入 | 暂缓，见下文 |
| 前端平铺 | `apps/web/src/` 83 个文件 | 暂缓，见下文 |

## 本轮实施

1. `docs/README.md` 补全 43 篇文档的分组索引；修复 `local-development.md` 指向已改名标题的锚点。
2. `pytest.ini` 增加 `pythonpath = .`，裸 `pytest` 与 `python -m pytest` 行为一致。
3. 根目录 `ruff.toml` 只启用致命错误类规则（E9、F63、F7、F82），当前代码零违规；`ruff==0.14.3`
   固定在控制面依赖锁中。更宽的 pyflakes 规则现有 272 处（多为未使用导入），修复或格式化会改写
   受身份约束的源码，因此不启用，并在配置中禁止对已有文件执行 `ruff format`/`--fix`。
4. `scripts/dev/check_doc_links.py` 检查全部已跟踪 Markdown 的相对链接与 GitHub 风格标题锚点；
   `tests/test_doc_links.py` 另要求每篇 `docs/*.md` 都从 `docs/README.md` 列出。
   `scripts/dev/static_checks.sh` 合并运行 lint 与链接检查，只读、不运行测试或原生环境。
5. `docs/README.md` 新增[放置与命名约定](../../README.md#放置与命名约定)；`config/README.md` 覆盖全部配置
   子目录并说明 `runtime-specs/` 中的辅助程序和历史证据为何保持原位；`project-layout.md` 同步当前
   目录树与常用命令。

## 验证

云端容器使用 `uv` 创建 Python 3.10.20 的 `.venv` 并安装 `config/requirements/local.lock.txt`；没有
`.runtimes/`、`.models/`、`.local-data/`，也没有 EGL 图形库。

- 基点全量回归：8085 通过、86 跳过、4 失败。失败全部来自环境：3 项需要 EGL（MuJoCo 渲染报
  `eglQueryString`），1 项因以 root 运行而不能触发只读目录拒绝。
- 本轮最终代码树（`2a16eeb`）全量回归：8089 通过、86 跳过、4 失败，用时约 7 分钟。与基点逐项比较，
  新增的只有 4 项链接检查测试，没有测试消失或结果变化；4 项失败与基点相同。详见[验收记录](../../validation/validation-structure-tooling-20261115.json)。
- 78 个 provider 的 `code_identity` 与生成 worker 的 `code_identity` 在基点与本轮代码树上逐项一致。
- `ruff check .` 通过；链接检查覆盖 120 个已跟踪 Markdown 文件（含本记录），0 处断链。
- 前端未修改；基点上 `npm --prefix apps/web run build` 通过（既有 chunk 体积警告），全部 329 项前端测试通过。

未覆盖：本机 GPU/EGL 环境、原生仿真与模型资格（本轮不涉及其输入）。

## 暂缓事项与原因

- **测试分目录**：测试文件之间有 90 处按裸模块名导入其他测试或辅助模块（如 `from test_robocasa_model_registry import service`），
  73 处用 `parents[1]` 定位工程根目录。迁移需要改为包导入（`tests/__init__.py`）并逐项修正路径。
  按实际导入关系试分组时，相当一部分测试横跨多个领域（例如 `test_libero_native_contract.py` 主要导入
  `evaluation_protocols`），分组方式需要用户确认后再实施。
- **前端分目录**：`apps/web/tests/polling.test.cjs` 等用自制的内存模块加载器运行 TSX，18 个测试文件依赖它；
  14 个测试文件中有 53 处按平铺路径写死的 `'./名称'` 依赖映射。应先把加载器改为按真实路径解析并保持全部测试结果不变，
  再移动源码。
- **CI**：基点全量回归在 4 核云端容器约 7 分 20 秒，只有上述 4 项环境失败，具备在 CI 运行的条件。
  启用会消耗仓库的 Actions 额度，且推送工作流文件可能需要额外的令牌权限，需用户确认。
- **根目录 `pyproject.toml`**：`uv` 会把它识别为项目；在工程内为与其 `requires-python` 不一致的
  环境（如 Python 3.8 的作者入口回归环境）执行 `uv venv` 时会出现不兼容警告，`uv run`/`uv sync` 会尝试同步该项目。版本号若放入
  `local_platform/__init__.py`，会改变全部 provider 身份（该文件在 `COMMON_SOURCES` 中）。
  本轮改用 `pytest.ini` 与 `ruff.toml`，打包需求明确后再评估。

## 第二轮：测试与前端分目录

用户随后确认测试按后端领域分 8 个包，前端一并整理。基点 `main@0fec466`。上文“暂缓事项”中
的测试分目录、前端分目录两项已在本轮完成；CI 与根目录 `pyproject.toml` 仍暂缓，原因不变。

### 后端测试

- `tests/` 改为 Python 包。326 个文件按被测的主要后端包移入 `control_plane`（24）、`native_execution`（91）、
  `evaluation`（17）、`models`（30）、`generation`（118）、`data_assets`（12）、`resources`（20）、`tooling`（14）。
  263 个按导入关系自动归类，63 个（7 个辅助模块与 56 个测试）按文件名或被测脚本显式指定；辅助模块随主要使用方放置。
  归类规则见[工程目录](../../project-layout.md#后续文件放置)。
- 89 处测试之间的导入改为包路径；5 处字符串中的模块名或脚本路径（外部策略 adapter factory、monkeypatch 目标、
  两个子进程程序、传输夹具脚本）同步修改；4 处子进程 `PYTHONPATH` 去掉 `tests/` 目录；73 处 `parents[1]`
  改为 `parents[2]`，2 处夹具目录改为 `parents[1]`。`tests/tooling/test_project_layout.py` 新增布局检查。
- 当前说明中的 12 处测试路径已更新；进度与交接记录保留当时执行的原命令。

### 测试间环境泄漏

第一次在新布局下全量运行时，多出 4 项失败；单独运行这些测试则全部通过。原因是部分被测代码在 pytest
进程内写入环境变量且不恢复：

- RoboCasa MimicGen 运行时、软件 EGL 选择器及部分 RoboCasa 原生测试调用 `os.environ.setdefault('MUJOCO_GL', 'egl')`
  等，使之后启动的原生子进程改用 EGL；
- `robocasa_serial/worker.py` 写入 `IMAGEIO_FFMPEG_EXE`，使之后的 `imageio_ffmpeg.get_ffmpeg_exe()` 返回测试中的假路径。

原平铺顺序恰好让受影响的测试先运行。新增 `tests/conftest.py`，在每个测试后恢复 `os.environ`（只改测试，
不改被测代码）。修正后，基点记为“需要 EGL”的 3 项中有 2 项（`test_scene_composition_api`、
`test_scene_composition_worker`）实际是泄漏所致，现在通过；仍失败的 `test_resource_execution`
在其 worker 子进程内固定使用 EGL，单独运行同样失败。

### 前端

- 先改测试加载器（`apps/web/tests/source-files.cjs`）：按文件名定位源码，相对导入先校验能从导入方解析，
  再规范为测试替身使用的 `'./名称'`；原 329 项测试逐项一致，新增 2 项守护测试。
- 再把 80 个文件移入 `src/shared/`（6）与 `src/features/` 下的 `runs`（6）、`models`（10）、`evaluation`（14）、
  `generation`（12）、`data`（9）、`resources`（23）；入口 `main.tsx`、`App.tsx`、`styles.css` 不动；改写 99 处相对导入。

### 验证

| 运行 | 通过 | 跳过 | 失败 |
|---|---:|---:|---:|
| 基点平铺布局（`0fec466`） | 8089 | 86 | 4 |
| 平铺布局 + 环境恢复 | 8091 | 86 | 2 |
| 新布局，未恢复环境 | 8086 | 86 | 8 |
| 新布局 + 环境恢复 | 8092 | 86 | 2 |
| 新布局 + 环境恢复，8 个包倒序运行 | 8092 | 86 | 2 |

逐项比较：新布局 + 环境恢复相对基点只多出 1 项布局检查，2 项由失败变为通过，没有测试消失或由通过变为失败；
正序与倒序结果逐项一致。78 个 provider 与生成 worker 的代码身份不变。前端构建通过，8 个产物与基点构建
逐字节一致（SHA-256 相同），331 项前端测试全部通过。静态检查与链接检查通过。详见
[验收记录](../../validation/validation-structure-test-web-layout-20261115.json)。

剩余 2 项失败均为环境限制：`test_resource_execution` 需要 EGL；`test_share_frozen_arrays` 的只读目录检查在 root 下不触发。

## 更正（2026-11-15，整理后续计划时核对）

- 评审结论中“100 篇 `docs/*.md`”应为基点 `a95aaa3` 的 97 篇（含 README）；43 篇未列入导航、8 篇无入链的统计不变。
- 第一轮“更宽的 pyflakes 规则 272 处……修复会改写受身份约束的源码”不准确：其中 226 处在 `tests/`，`local_platform/` 只有 40 处。
- 剩余事项与后续安排见[工程结构改进计划](../../design/structure-improvement-plan.md)。
