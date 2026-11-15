# 生成器登记与执行身份

生成器在 `local_platform/generation/providers/<provider_id>.json` 登记，
HTTP 和计划只引用 ID，不接受模块、函数或源码路径。新增 provider 无需修改 worker 分派逻辑。

登记格式为 generation-provider.v1，只含 schema_version、id、module、sources 四个字段。
id 与文件名一致，id/module 使用 1–64 位小写 ASCII 标识符，以字母开头，其余为字母、数字或下划线。
模块必须位于本仓库 `local_platform.generation.<module>`，提供 `generate(spec, output_dir, emit)`。
未知 ID、导入到另一 checkout 或缺少入口均拒绝执行。

sources 最多 64 个不重复的仓库相对文件/目录，限 local_platform、config、contracts 范围。
模块自身自动纳入；目录递归覆盖源文件与非 Python 资源，排除字节码缓存。
绝对路径、越界、隐藏路径、链接和非规范分隔符均拒绝。新增真实依赖须进入对应 sources，
不依赖未登记的动态导入。完整校验以 [provider_registry.py](../../local_platform/generation/provider_registry.py) 为准。

## 两层身份

- 公共 worker 身份绑定 [identity.py](../../local_platform/generation/identity.py) 的 WORKER_SOURCES，
  覆盖执行入口、登记校验、数据写入等公共核心。
- 所选 provider 单独绑定登记 JSON 原字节、模块/包、显式依赖和固定公共文件，
  并自动纳入这些代码导入的 `local_platform.native` 公共代码及其依赖。
  worker 在导入 provider 前核对该身份。

无关 provider 的新增或修改不应使其他 provider 的能力或冻结 worker 失效；
共享依赖变化会使实际引用它的 provider 失效。展示、导出协调与未使用的生成模块不整体混入 worker 身份。
配方参数、解释器、包和资产由各自指纹冻结，任一当前依赖变化都不能复用旧证据。

新增 provider 同时提供配方、真实依赖清单、边界回归和[原生轨迹验收](native-synthesis-validation.md)。
登记不授予能力，也不自行解决资源调度；遵循统一租约、取消、回收与发布合同。
