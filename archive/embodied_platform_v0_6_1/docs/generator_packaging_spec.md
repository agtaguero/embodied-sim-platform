# 生成器打包与镜像能力规范｜0.6.1

本规范细化代码组织、构建、版本和准入，不改变评测环境/策略分容器、单次单引擎和生成器在环境容器内闭环执行的决定。

## 1. 按用途选择安装

| 运行时用途 | 平台生成插件 | 其他组件 |
|---|---|---|
| 仅评测，或评测＋训练会话 | generator_ids 和 generator_installations 均为空 | 保留原生机器人控制、任务逻辑、PolicyClient、Recorder |
| 支持 GENERATION，可同时支持其他模式 | 只安装已声明且验证过的生成插件及依赖 | 保留所选后端控制/规划适配 |
| 独立策略运行时 | 不提供环境生成插件 | 模型、PolicyAdapter、PolicyIO 与推理服务 |

纯评测按运行时支持模式判断，不按某次作业模式判断。一个已经声明 GENERATION 的共用镜像可以用于评测，但该评测过程不得加载生成器。原生框架自带但未启用的 demo helper 不要求破坏性删除；禁止的是无差别安装全部平台生成插件。机器人控制器和引擎自身需要的张量库不能简单等同生成插件。

## 2. 一份源码，多运行时引用

```text
packages/
  generation_api/          轻量 Protocol 和数据类型
  generation_core/         公共采样、候选生命周期和质量框架
  generator_close_box/     任务专家或示范扩增逻辑
  generator_pick_place/    另一任务实现
  backend_mujoco/          原生资产、状态与控制适配
  backend_sapien/
  backend_isaacsim/
```

DATA 维护公共生成框架和任务插件，ENG 维护后端适配，接口由双方审阅。生成器公共逻辑不得直接取原生 qpos、USD prim 等对象。每个镜像只安装自己的能力需要的软件包，不在镜像目录复制脚本后独立修改。

同一 generator_release_id 固定 generator_id、包名/精确版本、source_commit、API和入口身份。不同Python/ABI可以对应不同wheel，但必须独立验证，不能宣称一个原生wheel跨所有引擎通用。公共core/规划库的版本在完整依赖锁中固定，不伪装为单独的可执行生成器。

## 3. 工厂和入口

内部插件入口组固定为 embodied_platform.generators。用户请求不得包含包名、import路径、安装URL或任意入口覆盖。

```toml
[project]
name = "embodied-generator-close-box"
version = "1.2.0"

[project.entry-points."embodied_platform.generators"]
close_box_script = "embodied_generator_close_box.plugin:create"
```

这是打包示例，不是已实现的机器人专家。factory签名为 create() -> Generator | SemanticGenerator，随后由Worker调用原有initialize(verified_recipe, source_paths)。构造器不得安装依赖、下载代码或另建仿真世界。API版本generation.v1沿用已有方法与唯一物理推进规则。

## 4. 机器字段

RuntimeBundleRelease新增generator_installations和dependency_lock_ref。generator_ids必须与安装清单中的ID集合完全一致且无重复。非GENERATION运行时两个列表都为空；GENERATION必须有非空安装清单和完整依赖锁。

GeneratorInstallation包含：generator_id、generator_release_id、distribution、version、source_commit、wheel_filename、wheel_ref（原始文件摘要/大小）、entry_point_group/name/value、api_version、methods、command_modes、validation_evidence_refs。一个Python环境不允许相同distribution安装冲突版本/二进制，也不允许同名入口由多个包提供。

GenerationRecipe新增必填generator_release_id，精确锁定实现，不使用latest。原有任务、profile、binding生成器白名单和语义状态检查继续执行；匹配ID但release/method/command_mode不匹配时同样拒绝。

GeneratorBuildManifest为镜像内构建清单：runtime_bundle_release_id、supported_modes、generator_ids、generator_installations、dependency_lock_ref。它不包含image_ref或构建后验证证据，避免镜像包含自身摘要的循环引用。先构建镜像，再将最终digest和测试证据关联到外部RuntimeBundleRelease。构建清单与发布对象比较时移除构建后证据字段。

HTTP路径和外部GenerationCreate不变。两份Protobuf字节内容/字段号/RPC集合不变；JSON合同版本为0.6.1，严格旧客户端需同步升级。数据v2不改，沿runtime_release/recipe/run_spec摘要追踪生成器版本；发布对象按数据保留期保存。

## 5. 三道校验

### 控制面准入

创建Job前解析已发布组合，检查GENERATION能力、唯一安装条目、精确release、方法/命令类型，以及既有任务/绑定能力。缺包、错版或不匹配返回HTTP409，不创建Job，不占GPU，不下载补装。内部发布检查同一release在多个镜像的源码/API身份一致。

### 构建时

固定源码和wheel；为目标Python/ABI解析完整依赖闭包，固定每项版本和SHA256。Docker分为稳定runtime-common层及按需生成层，提供evaluation-runtime和generation-runtime两个显式target。

完整生成lock必须保留核心lock已有包的版本和哈希。确需升级引擎依赖时发布新核心运行时并重测，不能让后一个pip命令静默覆盖核心。工具parse_locked_requirements只接受已解析的name==version和SHA256，不是通用pip语法解析器；markers/extras/平台条件需在CI先解析。

构建使用离线、binary-only、require-hashes，随后pip check、wheel元信息/入口检查、最终镜像安装库存和任务质量测试。原始wheel字节摘要在构建阶段核验；安装后的metadata不是原始wheel摘要证明。

### 启动与加载

先检查RunSpec摘要/权限，比较可信运行时与镜像构建清单，再核对实际安装包名、版本、入口名称及目标。metadata检查不导入插件。仅GENERATION调用所选factory；不在评测/训练会话启动时批量import生成器。

参考代码：generator_packages.py中的select_generator、verify_manifest_wheels、verify_runtime_manifest、verify_installed、load_generator_factory。tools/check_generator_image.py提供构建/启动CLI。旧引擎Python环境可移植轻量守卫并通过相同测试，不强装整个合同测试环境。

这是受控镜像一致性校验，不是恶意镜像检测器。可信构建、镜像digest、只读rootfs、无任意源码挂载、SBOM和证据发布仍由SRE/CI保证。模板不包含真实基础镜像、wheelhouse或生产sim-worker。

## 6. 错误码

| 错误 | 处理 |
|---|---|
| GENERATOR_UNAVAILABLE | 没有唯一安装或绑定不允许；准入409 |
| GENERATOR_VERSION_MISMATCH | 配方release或安装版本不一致；准入409/启动配置失败 |
| GENERATOR_CAPABILITY_MISMATCH | 方法或命令模式不匹配；准入409 |
| GENERATOR_RELEASE_CONFLICT | 相同release身份出现不同源码/API；拒绝发布 |
| GENERATOR_MANIFEST_MISMATCH | 规格与镜像内清单不同；启动失败 |
| GENERATOR_ARTIFACT_MISSING/MISMATCH | wheel缺失、字节或元信息错误；构建失败 |
| GENERATOR_INVENTORY_MISMATCH | 多装/少装或纯评测包含插件入口；构建/启动失败 |
| GENERATOR_ENTRY_POINT_MISSING/AMBIGUOUS/MISMATCH | 入口缺失、重名或目标不同；失败 |
| GENERATOR_LOCK_MISSING/INVALID、GENERATOR_CORE_LOCK_CHANGED | 未锁依赖或覆盖核心；构建失败 |
| GENERATOR_LOAD_FAILED | 受控入口导入失败或非callable；配置失败 |

打包/配置失败不计为机器人任务失败，不自动改用其他引擎。业务候选重试与基础设施重试继续分开。

## 7. 升级与回滚

改允许范围内的seed、数量、预算仅创建新RunSpec；改条件/质量阈值发布新配方或任务版本；改代码/依赖则发布新generator release和选定的新镜像版本。公共包复用减少重复维护，不消除重建和回归成本。

generator_impact.py只列直接引用某个release的镜像，不自动升级。公共core/规划器变化还需从完整lock/SBOM计算传递影响。回滚选择完整旧profile/recipe组合，不改运行中的规格，不用可变tag或临时pip安装替换实现。

## 8. 分工与验收

DATA交付源包、API、方法和配置Schema；ENG交付各运行时安装清单、锁文件及后端证据；BE实现精确版本准入和不可变发布；QA/SRE验证纯评测无插件、缺包/错版/冲突、wheel与核心依赖、最终镜像行为。

当前交付的是合同、校验器、Mock与CPU测试，不含真实close_box专家、真实wheelhouse或三后端生成质量证据。包模板明确抛出NotImplementedError。镜像构建、GPU、K8s、数据库和生产安全验证仍是各组任务。

## 参考机制

以下为官方打包机制参考，架构和字段为本方案设计：
- pip secure installs：https://pip.pypa.io/en/stable/topics/secure-installs/
- PyPA entry points：https://packaging.python.org/en/latest/specifications/entry-points/
- Docker cache：https://docs.docker.com/build/cache/optimize/
