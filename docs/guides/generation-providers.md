# 生成器登记与执行身份

生成器在 `local_platform/generation/providers/<provider_id>.json` 登记，
HTTP 和计划只引用 ID，不接受模块、函数或源码路径。新增 provider 无需修改 worker 分派逻辑。

登记格式为 generation-provider.v1，必含 schema_version、id、module、sources、resource_mode
（`gpu` 或 `cpu_shared`），可选 catalog。
id 与文件名一致，id/module 使用 1–64 位小写 ASCII 标识符，以字母开头，其余为字母、数字或下划线。
模块必须位于本仓库 `local_platform.generation.<module>`，提供 `generate(spec, output_dir, emit)`。
未知 ID、导入到另一 checkout 或缺少入口均拒绝执行。

## 目录身份读取

catalog 声明目录为该 provider 的配方读取哪些官方源、资产和运行输入，并写入执行条件；
[catalog.py](../../local_platform/generation/catalog.py) 不按 provider 名称分支，新增 provider 只改自己的登记。
`groups` 按序执行，每组的 `steps` 遇到首个失败即停止，失败原因加上组的 `error` 前缀成为配方的
不可用原因，后续失败组覆盖前面的原因；`requires_runtime` 的组或步骤只在运行环境就绪时执行。
步骤以 `read` 指定 `generation.*` 或 `runners.*` 模块中的函数，写入 `field`（或以 `merge` 合并结果），
参数只取 `runtime_root`、`recipe.<字段>`、`execution.<字段>` 或 `callable:<函数>`；
`fresh` 传入 `fresh=True`，`shared` 在同一次目录请求内按参数和运行绑定复用结果（含失败）。
`require_versions` 检查运行环境已报告的包版本。可选 `robots` 读取需核对资产的机器人列表，
`evidence: official_mimicgen` 采用官方 MimicGen 证据门槛。格式与语义以
[catalog_reads.py](../../local_platform/generation/catalog_reads.py) 为准。
登记 JSON 原字节属于 provider 身份，修改声明会使该 provider 的配方指纹变化。

sources 最多 64 个不重复的仓库相对文件/目录，限 local_platform、config、contracts 范围。
模块自身自动纳入；目录递归覆盖源文件与非 Python 资源，排除字节码缓存。
绝对路径、越界、隐藏路径、链接和非规范分隔符均拒绝。新增真实依赖须进入对应 sources，
不依赖未登记的动态导入。完整校验以 [provider_registry.py](../../local_platform/generation/provider_registry.py) 为准。

## 两层身份

- 公共 worker 身份绑定 [identity.py](../../local_platform/generation/identity.py) 的 WORKER_SOURCES 入口及完整导入闭包，
  覆盖执行入口、登记校验、数据写入等公共核心。
- 所选 provider 单独绑定登记 JSON 原字节、模块/包、显式依赖和固定公共文件，
  并自动纳入全部 `local_platform` 导入依赖和执行的包入口文件。
  worker 在导入 provider 前核对该身份。

无关 provider 的新增或修改不应使其他 provider 的能力或冻结 worker 失效；
共享依赖变化会使实际引用它的 provider 失效。展示、导出协调与未使用的生成模块不整体混入 worker 身份。
配方参数、解释器、包和资产由各自指纹冻结，任一当前依赖变化都不能复用旧证据。
准入指纹（`catalog.recipe_identity`）把执行条件中运行根下的路径替换为 `<runtime-root>/…`，
不随检出或挂载位置变化；冻结计划仍保存并逐项比对绝对路径。新证据的报告位置记为工程相对路径。

共享实现放在 `generation/{maniskill,robocasa,robotwin,libero}_shared/`，
登记逐文件列出实际使用的帮助模块及包入口；provider 不导入或绑定另一个登记入口。
多个任务使用同一个通用 adapter 时可以共用该入口，但各自的任务参数独立登记。
ManiSkill 的 12 个 PPO 与 12 个回放 provider 分别读取
`config/generation/maniskill-{ppo,replay}-profiles/<module>.json`，不再绑定家族总表。
控制器、资产、录制与执行流程共用实现，任务参数、PushT 固定目标和 RollBall 历史状态合同
由各 provider 的配置与专属钩子提供。

[隔离回归](../../tests/generation/test_provider_dependency_isolation.py)遍历全部登记，
禁止跨 provider 入口依赖并检查共享代码登记；真实清单的修改实验验证专属代码、登记和参数
只更新所选身份，共享代码更新实际依赖者，公共 worker 身份保持独立。
清单以文件为边界，函数内导入也参与递归。动态选择的 provider 由固定登记明确加入清单，
不通过扫描全部候选入口补闭包；参数 JSON 等非 Python 输入仍显式登记，第三方环境和资产
使用各自指纹。采集同样只绑定选定后端，其身份计算与展示目录、HTTP 控制代码分开。

新增 provider 同时提供配方、真实依赖清单、边界回归和[原生轨迹验收](native-synthesis-validation.md)。
登记不授予能力，也不自行解决资源调度；遵循统一租约、取消、回收与发布合同。
