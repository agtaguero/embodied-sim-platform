# 数据生成器登记与执行身份

生成器通过仓库中的 `local_platform/generation/providers/<provider_id>.json`
登记。HTTP 请求和冻结计划只引用 provider ID，不能指定 Python 模块、函数或源码路径。
登记文件必须经过同源码一样的审查与提交。新增 provider 不再修改公共 `worker.py`。

每个文件严格包含以下四个字段，不接受额外字段、重复 JSON 字段或其他 schema 版本：

```json
{
  "schema_version": "generation-provider.v1",
  "id": "robotwin_expert",
  "module": "native_robotwin",
  "sources": [
    "local_platform/generation/native.py",
    "local_platform/runners/robotwin.py",
    "local_platform/runners/robocasa.py",
    "config/runtime-specs/robotwin/tasks.json"
  ]
}
```

`id` 必须与文件名一致。`id` 与 `module` 都是长度 1–64 的小写 ASCII 标识符，
以字母开头，其余仅允许字母、数字和下划线。模块仅允许
`local_platform.generation.<module>`；它必须是本地 `.py` 文件或含 `__init__.py`
的源码包，并提供固定的 `generate(spec, output_dir, emit)` 入口。未知 provider、
导入到另一 checkout 或缺少入口均拒绝执行。四个已有 provider 的执行入口保持不变。

`sources` 为最多 64 个不重复的额外依赖文件或源码目录。路径相对仓库根目录，
仅允许 `local_platform/`、`config/`、`contracts/` 下的现存源文件；绝对路径、
`..`、非规范分隔符、隐藏路径和符号链接均拒绝。登记的模块本身自动覆盖，无需再列。
Python 包和显式目录递归纳入所有文件，包括机器人描述等非 Python 文件；忽略
`__pycache__` 和 `.pyc`/`.pyo` 缓存。新增运行时依赖必须补入其所属 provider 的
`sources`，不能依赖未登记的动态导入或隐式公共帮助模块。

能力证据摘要覆盖所选登记 JSON 的原始字节、所选模块/包、显式依赖，以及固定的
`provider_registry.py`、`worker.py`、`dataset.py` 和两个包初始化文件。修改这些
内容会使该 provider 原能力证据失效。新增或修改无关 provider 的登记与模块不会
改变已有 provider 的能力摘要；共享依赖变更会使所有引用它的 provider 失效。
配方、运行环境和资产仍由既有 catalog 指纹单独绑定。

冻结计划另保存整个 generation 包的 Python 文件与 providers 目录全部 JSON
摘要。新增无关 provider 也会使此前创建的计划拒绝执行，需要重新创建计划；这与
已有能力证据仍匹配并不矛盾。登记机制首次集成会使所有旧能力摘要失效，必须用新代码
执行正式生成流水线验证后更新当前门禁，历史报告及其身份保持原样。

接入新 provider 时添加模块、独立登记 JSON 和 catalog 配方，补充上述身份边界与
实际轨迹验收。登记本身不开放能力门禁，也不提供全局 GPU 锁；GPU 验收仍须按
离线矩阵说明串行协调，使用独立运行数据目录。
