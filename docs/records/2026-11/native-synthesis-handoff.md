# 原生数据合成并行交接

用户于2026-11-10明确要求：原窗口维持评测工作继续推进，另开窗口并行修改数据合成。
这替代此前必须等第一阶段结束才开始第二阶段的开发顺序；评测完整验收仍继续，不缩减。

## 工作归属和基点

- 评测窗口：`/home/byd/Projects/sim-platform`，`codex/native-evaluation`。
- 合成窗口：`/home/byd/Projects/sim-platform-synthesis`，`codex/native-synthesis`。
- 合成分支从包含本交接说明的评测提交派生，依赖尚未合入main的G0环境迁移和G1代码。
  开始时用Git确认实际基点，记录到独立的`docs/native-synthesis-progress.md`。
- 两个窗口各自在自己的worktree修改、测试和按文件提交；禁止在对方目录切分支、
  暂存、提交、回滚或修改文件。合成窗口不维护`docs/native-modules-progress.md`，
  该文件由评测窗口汇总；共享后端/前端文件可在独立worktree修改，记录集成冲突风险。
- 评测窗口继续负责G0/G1及资源调度，合成窗口负责下列全部G2要求。不要重复开发G2。
  可只读查看对方进度文件，不把文档中的旧PID或排队状态当成当前事实。
- 遵循AGENTS.md、docs/version-control.md、docs/project-layout.md和docs/runtime-layout.md。
  功能单元验证后本地提交，不push、不创建PR。不仅凭合成局部测试合入整条依赖分支。
  G0/G1依赖未验收合入前，保留合成分支；之后在合成分支满足独占条件时更新到main，
  解决集成差异、重新验证，再ff-only合入并复核清理。不要改写被合成分支依赖的评测历史。

## 运行隔离

当前评测服务使用原目录端口8080，数据根为
`.local-data/maintenance/native-modules-20261108/robodojo-live`。
评测有长时间GPU队列；合成窗口不得停止服务、取消任务、重排队列或修改该数据库。

新worktree不包含忽略的环境、权重、资产、前端依赖、构建输出和数据库，这是正常情况。
禁止复制或链接整套旧`.local-data`来使它看起来可运行。新服务使用新目录内的数据根，
配置变量为`SIM_PLATFORM_DATA`；`scripts/run_local.sh`的端口变量为`SIM_PLATFORM_PORT`，
建议8081，实际启动前检查未被占用。明确设置独立runtime home、日志、输出和浏览器标签页。

不要整体软链接原目录的`.runtimes`、`.venv`、`.cache`、`apps/web/node_modules`作为可写环境。
可只读复用锁定的源码、权重和资产；修改依赖时在新worktree建立独立环境，优先用现有
安装包/下载缓存，确认缺失才联网。可重用工程内uv、Node和ffmpeg工具，不改原环境。
不要将原环境里的editable导入路径误当成新worktree代码。验证运行时的实际导入路径。
每个虚拟环境独立，OFT不能重新依赖IsaacLab环境。不得更换或降级驱动。

**两个数据根的调度租约不会自动互斥。** 合成窗口先完成代码、CPU单元/接口测试和前端构建。
原生GPU/仿真测试先列入独立进度文件的待执行清单，由评测窗口统一安排资源窗口；
不要仅因一张卡显示空闲就自行启动。测试进程、输出目录和端口也不能干扰原生长测。
未执行的GPU测试保持未验证，不用fixture或历史结果冒充通过。

## G2完整范围

1. 本版仅保留benchmark原生三类能力：专家脚本/专家策略、示范回放、示范扩增。
   删除工程自研合成能力及过时入口、配置、无用代码；先梳理共享依赖，避免误删评测、
   数据导入等仍使用的代码。不存在或未核实的原生能力明确标记，回放不是新的独立示范。
2. 核实六个benchmark锁定版本、原生方法和任务/机器人范围，分别登记“官方提供”、
   “平台已接入”、“当前环境已验证”。ManiSkill有官方专家/回放，RoboTwin有原生专家，
   RoboCasa有MimicGen/回放，LIBERO当前主要回放；SimplerEnv/RoboDojo需要进一步核实。
   历史RoboCasa43项MimicGen必须重验，不能沿用旧准入或旧身份。
3. 本版不实现跨引擎合成。分开任务定义、原生生成方法、引擎适配、统一作业/数据接口，
   为以后扩展保留清晰边界，不提前实现跨引擎移植或宣称等价。
4. 完成配置→预检→冻结→生成→质检→数据集发布。明确任务、机器人、引擎、源示范、
   候选预算、成功数、任务失败数和执行异常；原生执行异常不得计入任务自身失败。
   修复恢复误报成功、导入成功但资产关联失败无提示。
5. 质检覆盖轨迹读回、字段/T与T+1关系、图像/动作/状态/时间戳对齐、动作语义、
   原生成功判定及来源追溯。格式转换后同源轨迹不能跨训练/验证划分；实际资产内容改变
   必须使旧provider验收身份失效，不能只依赖mtime或旧manifest。
6. 合格成功数据保存到数据集，支持多种格式且至少LeRobot v3。使用锁定的官方版本
   写入并读回episode、帧数、任务、相机、维度和时序，保留动作语义与来源。
   支持数据集删除，清晰说明范围和关联影响。现有数据集均为旧产物，永久删除仍需
   具体范围确认；目前没有该范围授权，先保存清单并保留旧数据，继续独立开发。
7. 前端清晰显示三类原生方法、支持状态、参数错误、任务进度、质检和数据集入口。
   修复预检过期结果、离页后迟到响应强制跳转、重试结果不明确；删除过期文案。
   在真实浏览器检查不同尺寸/缩放、文字间距、重叠、长文本和各类运行/失败/完成状态。
8. 每个声明支持的原生能力需要实际生成或回放，产出有效成功数据、通过质检并写入和
   读取LeRobot v3。不额外增加成功率门槛，不要求不存在的能力覆盖全部三类。
   开发期必要单元/接口/小冒烟；全部代码完成后统一通过前端提交全量验证任务，
   不用直接写数据库或旧任务代替前端验收。保存真实结果和未覆盖范围。

## 开始和收尾

先读规范、Git状态、相关已有文档和实现，再做定向审计，避免反复全量扫描。
可能相关入口：`local_platform/generation/`、`generation_batches/`、`local_platform/generation_control/workbench.py`、
`local_platform/data_assets/published.py`，以及`apps/web/src/GenerationCenter.tsx`、`GenerationBatchWorkbench.tsx`、
`GenerationCapabilitiesPanel.tsx`、`GenerationTasksPanel.tsx`、`DatasetOperations.tsx`。
这些只是定位入口，不意味着全部需要删除或全部属于本次修改。

代码清晰可读，避免过度防御、重复校验、宽泛异常吞错和无依据抽象。优先复用有效实现。
相关后端pytest、前端build按规范执行；完整集成回归在代码完成及资源协调后统一执行。
测试产物按项目规则保留精简证据和逐文件清单，确认无运行引用后清理可重建fixture；
保留安装包、缓存、原始官方数据、权重和资产，不永久删除旧用户数据。

用户已授权持续执行、本地提交和满足条件后的线性合入；不重复请求这些授权。
此前用户要求休息期间不提问或索取新授权；遇到必须确认的不可恢复删除先记录范围，
继续其他工作。最终报告提交、验证/未执行范围、分支/集成状态和剩余修改归属。

## 可复用的浏览器缩放验证（2026-11-12）

评测窗口已确认宿主`/usr/bin/google-chrome`可用，独立临时profile的
`Preferences`中`partition.default_zoom_level`需为`{"x": log(factor)/log(1.2)}`；
标量写法被忽略。原生150%下1280窗口实际innerWidth=853、DPR=1.5，
visualViewport.scale=1，CSS zoom=1；不是设备模拟或CSS缩放。
已完成的G1范围见[缩放验收](../../validation/validation-native-browser-zoom-20261112.json)。
脚本在评测工作区`.local-data/maintenance/native-modules-20261108/browser-zoom-20261112/`。
合成窗口可只读参考CDP实现，为8081建立自己的临时profile和证据目录；不直接运行
这些固定指向8080的脚本，不复用评测输出，不将G1结果登记为G2通过。
