# 单机镜像发布与退役

[部署清单](../design/scheduling-deployment-audit.md#镜像清单)定义 27 个职责。[构建目录](../../config/kubernetes/images/catalog.json)将 24 个项目角色逐一指向仓库内的 Dockerfile、目标阶段和已有依赖清单，另外 3 个角色使用上游发行镜像。评测的普通版、预热版、组合运行时等仍有真实调用方时，在同一职责下登记各自的用途。

## 查当前版本

```bash
state=config/kubernetes/images/workstation-release.json
python3 scripts/dev/manage_release_images.py catalog
python3 scripts/dev/manage_release_images.py show "$state"
# 工作站已驻留的正式镜像
docker image ls --filter 'reference=127.0.0.1:15444/sim-platform/*'
```

每行给出当前或回退、正式修订号、镜像名与标签、完整摘要和构建目标。已知使用应用发布层的镜像单列其 Dockerfile，其余列出对应职责的构建配方。[工作站登记](../../config/kubernetes/images/workstation-release.json)来自正式 Web、控制面、按需作业和输入准备配置。独立部署的数据库、对象存储和登录代理版本随各自服务登记。某个目标角色尚无正式构建时，仍可在 `catalog` 查看配方。

私库使用 `sim-platform/<职责>:r<首次登记的修订>[-<用途>]`。例如 `sim-platform/web:r35` 和 `sim-platform/bench-robotwin:r35-parallel-warm`。相同摘要在后续修订继续使用时沿用原标签。新标签固定指向其首次发布的完整 manifest 摘要。Kubernetes 执行配置继续以 `仓库/职责@sha256:完整摘要` 固定身份。已有模型资格或恢复点绑定了原仓库路径时，原路径在该绑定退役前继续可读。

## 构建来源

标准、原生和 Web 构建使用[能力镜像构建器](kubernetes-execution.md#固定能力镜像与-profile-v2)。本机构建标签如 `sim-platform-build/worker-data:build-20261201-g0123456789ab-abcdef012345`，日期来自源码提交，末段标识构建输入。缓存验证使用 `check-<名称>-...`。回执包含角色、Dockerfile、目标阶段、源提交、基础镜像以及产物摘要。构建独立导出镜像时给 `cpu-data` 指定 `--role worker-lerobot-export`。

需要在集群验收候选时，给回执中的本地标签加上私库地址并推送，使用相同的 `sim-platform-build/<角色>` 路径。验收输入登记该私库路径和实际推送摘要。正式标签可读后，`promote` 同时回收私库和本机上已无消费者的候选。仍在验证的其他候选按各自验收结果收尾。

原生策略和仿真器共用 Dockerfile 时用 `--target` 选择目录列出的阶段。RoboCasa、RoboTwin、RoboDojo、Simpler 和 ManiSkill 的材料布局来自相应单机验收使用的构建上下文。OFT 和 GR00T 使用各自锁定的解释器、环境和来源代码。构建者将验明的运行材料按 Dockerfile 的 `COPY` 路径放到独立上下文，`app/` 只放该版本的应用文件。传给 `BASE_IMAGE`、`GRAPHICS_IMAGE`、`POLICY_IMAGE` 或 `LOCKED_NATIVE_IMAGE` 的基础镜像按完整摘要固定。回放和数据作业可从同一构建目标分别发布。外部策略的供应方运行时及模型适配根据实际协议单独验证。

对已验证的运行时更新应用文件，使用同一个受 Git 管理的[发布层 Dockerfile](../../config/kubernetes/images/Dockerfile.release)。上下文的 `layer/` 放已核对的应用文件或已构建的 Web 资产，目标 `application` 复制到 `/app/`，目标 `web` 复制到 `/usr/share/nginx/html/`。

```bash
python3 scripts/dev/build_release_layer.py bench-robotwin --commit HEAD \
  --base "$VERIFIED_RUNTIME_REF" --context "$RELEASE_CONTEXT" --receipt "$BUILD_RECEIPT"
```

RoboTwin Easy / Hard 的仿真器另有 `--target robotwin-installation`。把官方安装目录中的 `runtime-assets.json` 和 `background_texture.zip.revision` 原样放入 `layer/`。此目标只复制两个文件，保留镜像内 Git 源码目录的所有者。使用原生解释器、正式只读素材挂载验收镜像时，给 `scripts/validation/verify_evaluation_scene_coverage.py` 同时传入布局、解包目录和 `--robotwin-simulator` 指定的仿真器源码目录。检查会逐项运行固定协议的原生身份预检。

构建配方和版本登记可以追溯到 Git。上架新构建时，沿用对应作业的身份、资格和数据读回验收。

## 发布与清理

1. 新版通过验收后，准备 JSON 文件，字段 `revision` 是已验 Helm 修订，`images` 是该版本完整的 `职责[/用途]` 到 `私库内仓库路径@sha256:摘要` 映射。需要记录具体发行层时，映射值使用包含 `source` 和 `recipe` 的对象，后者取构建回执的 Dockerfile 路径及 `#目标`。
2. 用 `collect_image_references.py` 核对共享该私库的各集群。它读取非终态 Pod/Job、已配置服务、定时作业和它们挂载的运行配置。用 `--also` 纳入仍要读回的独立恢复点、在途任务或复现输入。引用文件只保存私库相对仓库路径及完整摘要。回退槽只保留一个正式版本。这些独立消费者的保留理由随各自任务结束解除。
3. 验收发布统一运行 `promote`。它先在私库核对两版的 manifest、索引子项和层，成功后原子地登记现役和唯一回退版，随即退役两个槽以外、已无消费者或其他标签引用的镜像。某一步中断时用同一验收输入重跑。写操作使用单机锁，共享私库使用一个发布写端。
4. 同一次发布给宿主已有的现役镜像加上职责标签，删除过期的受管标签及已发布的本地候选。回退版本从私库按摘要拉取。为额外的离线引用提供 `--local-in-use`。完成或放弃的其他构建用 `--completed-build` 指定回执，可重复传入。主机容器、上游基础镜像和构建缓存按实际用途管理。

```bash
python3 scripts/dev/collect_image_references.py --registry "$REGISTRY_WRITER_URL" \
  --authority "$REGISTRY_PULL_HOST" --authority "$REGISTRY_PUSH_HOST" \
  --kubeconfig "$KUBECONFIG" --also "$RECOVERY_REFS" > "$IN_USE_REFS"
python3 scripts/dev/manage_release_images.py promote "$state" "$ACCEPTED_JSON" \
  --from "$CURRENT_REVISION" --registry "$REGISTRY_WRITER_URL" --authority "$REGISTRY_PUSH_HOST" \
  --in-use "$IN_USE_REFS" --legacy-inventory "$LEGACY_INVENTORY" --completed-build "$BUILD_RECEIPT" --apply
```

首次登记用 `--from none`，后续传入替换前的正式版本。省略 `--apply` 可预览。工作站旧仓库在已盘点的 `LEGACY_INVENTORY` 中逐项记录原路径、摘要及已有标签。将当前消费者、可恢复备份和构建材料的引用合并到 `IN_USE_REFS`。消费者退役后重新收集引用并运行 `sync` 就可回收。新部署可省略 `--legacy-inventory`。单独收尾本地候选使用 `host --completed-build`。发布后的登记按工程约定提交到 Git。

已有私库产物可跨仓库挂载镜像层并原样复制 manifest。写端需要允许 manifest 删除。要释放无引用层的磁盘空间，先停止所有上传，在只读窗口运行 Distribution 自带的垃圾回收并复核现役和回退摘要。[Distribution HTTP API](https://distribution.github.io/distribution/spec/api/) · [垃圾回收](https://distribution.github.io/distribution/about/garbage-collection/)

## 工作站首次退役记录（2026-12-02）

正式 r35 使用 21 个项目角色，共 41 份不同的镜像。按需 GPU 作业、预热作业、组合运行时和仍在使用的注册版本需要各自固定的摘要。唯一回退版 r33 使用 39 份，其中只有 Web 和控制面额外占用两个摘要。正式发布命名空间合计 43 个标签。[r33 与 r35 部署验收](../validation/single-node-formal-evaluation-startup-20261201.md)

| 本机观察项 | 清理前 | 清理后 |
| --- | ---: | ---: |
| `docker images` 显示行数 / 不同 ID | 360 / 308 | 76 / 74 |
| `docker images -a` 显示行数 / 不同 ID | 362 / 310 | 78 / 76 |
| Docker 镜像占用 | 739.9 GB | 600 GB |
| 容器总数 / 运行中 | 51 / 49 | 51 / 49 |

本机先加 41 个现役标签，再移除 325 个历史引用。仍驻留的其他镜像用于集群、存储和身份服务，或由离线构建及恢复环境引用。14 套恢复数据库和对象存储共占 28 个运行容器，51 个原有容器的名称和状态均已核对。

私库旧路径共盘点 352 个 manifest，删除无引用的 166 个（含 164 个标签），其中 15 个是已经退役的评测预热镜像。另 186 个由其他部署、恢复包、构建材料或索引子项引用。核对范围覆盖 16 个 Helm 发布、66 份数据库备份和 2,534 份恢复元数据。垃圾回收移除 589 个无引用 blob，文件系统可用空间增加 13,878,341,632 字节。集群 TLS 读端持续可用，43 个正式标签及 186 个旧路径均已读回，镜像配置及各层的摘要和大小均已复核。

BuildKit 解析了 12 份 Dockerfile 和 19 个具名目标，并在实际的控制面和 Web 基础镜像上构建发行层、读回容器内文件、按回执清理测试标签。独立私库连续发布三个测试版本后，私库只剩第二、三版，宿主只剩第三版，候选标签清空。三个版本各自再次执行时均无待处理动作。其余原生环境沿用既有验收摘要。

本机逐项清单保存在 `.local-data/maintenance/image-retirement-20261202/`。其中 `legacy-inventory.json` 可作为后续发布的 `--legacy-inventory`，`retention-reasons.json` 记录首次核对的各项保留原因。每次执行清理都应采用当时的引用清单。
