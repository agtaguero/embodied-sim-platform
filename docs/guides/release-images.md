# 镜像构建、发布与回退

原双卡工作站记录的 r45 现役和 r44 回退各启用 **26 个角色**。正式库共 **26 个仓库、27 个标签**，只有 Web 在两个发布槽使用不同的镜像。23 个角色可追溯到项目 Dockerfile，包括复用原归档内容的 `oidc-recovery`。PostgreSQL、SeaweedFS 和 OAuth2 Proxy 使用固定的厂商版本和 manifest 摘要。每个角色在一个发布槽内只用一个摘要，普通、预热和组合执行方式分别通过原生验收。目录还登记了 `policy-external-host` 和 `replay-robocasa`，当时未启用。逐角色的构建来源和两槽实际摘要分别见[职责目录](../../config/kubernetes/images/catalog.json)和[工作站发布清单](../../config/kubernetes/images/workstation-release.json)。

以下地址、回执和命令示例绑定原站，不能套用到新集群。新站需独立确认站点配置、镜像和回退槽，见[交付计划](../design/local-workstation-k3s.md)。

## 工作站地址

| 用途 | 镜像拉取地址 | 写端与访问范围 |
| --- | --- | --- |
| 正式发布和上一套可回退版本 | `registry.sim-platform.internal:15449/sim-platform/<角色>` | `127.0.0.1:15448`，发布账号 |
| 候选构建及上线前验收 | `registry.sim-platform.internal:15447/sim-platform-build/<角色>` | `127.0.0.1:15446`，构建账号 |
| 历史恢复点 | data1 备份盘的 `sim-platform-backups/oci-archive` | 离线索引、镜像字节及独立恢复工具位于同一备份盘 |

正式库位于 `/mnt/data2/sim-platform/registry-formal`，候选库位于 `/mnt/data2/sim-platform/registry-candidate`，各有独立凭据和 TLS 读端。正式标签形如 `sim-platform/web:r35`，修订号记录该内容首次验收的版本。部署固定完整的 `repository@sha256:…`。Kubernetes 调度 Pod 到节点后，kubelet 按拉取策略检查镜像，containerd 下载缺失的内容并在该节点启动容器。工作站的 `docker images` 显示宿主 Docker 缓存。宿主 Docker 与 BuildKit 从只读回环地址 `127.0.0.1:15450/sim-platform/<角色>@sha256:…` 拉取正式镜像。回退清单保存上一套完整组合，两套共用的内容只保留一份。

```bash
state=config/kubernetes/images/workstation-release.json
release=scripts/dev/manage_release_images.py
site=/mnt/data2/sim-platform/site/conf/image-release.json
python3 "$release" catalog
python3 "$release" show "$state"
docker image ls --filter 'reference=127.0.0.1:15450/sim-platform/*:*' --format '{{.Repository}}:{{.Tag}}'
```

`show` 逐行列出两个发布槽的角色、标签、完整摘要和构建来源。最后一条命令只列宿主已经缓存的正式标签。调度到 k3d 节点的镜像可在该节点用 `crictl images --digests` 查看。

## OIDC 灾备接收器

所有者的恢复客户端校验接收器的完整镜像摘要。`oidc-recovery` 从 data1 的 OCI 归档恢复 `workstation/control`，原构建使用 `config/kubernetes/images/Dockerfile.platform` 的 `control` 阶段。原始镜像提交、主线中可追溯的 Dockerfile 版本及其 SHA-256 均登记在角色目录中。

使用本文的离线恢复命令将该摘要恢复到独立的回环 Registry。构建回执包含 `role`、`archive`（原仓库名和完整摘要）及 `manifest_digest`。执行 `stage --site "$site" --archive-registry "$archive_url" receipt.json`，发布器核对镜像配置的构建提交，并将原 manifest 和镜像层原样放入候选库。候选标签使用 `archive-<摘要前12位>`。接下来按同一套 `qualify`、`promote` 和回收流程发布。所有者通过现有私有恢复客户端完成授权并实际登录，作为恢复链路的业务验收。

工作站切换原接收器镜像时，发布器先核对新 Pod 的身份、镜像摘要、无交换内存卷和已登记签发方的发现端点。收到接收器就绪通知后，所有者从工作站的前台终端启动恢复工具。

```bash
systemd-run --user --scope -p MemorySwapMax=0 /usr/bin/python3 -I -B /mnt/data2/sim-platform/projects/sim-owner-invite/ops/workbench-launch-20261126/identity/oidc-secret.py restore
```

所有者在该终端输入备份口令，随后用原账号完成 OIDC 登录回调并打开成员工作台。验收记录关联本次接收器和代理的容器 ID、Pod UID、代理启动时间及启动后工作台返回 HTTP 200 的成员审计事件。原节点重启会清空接收器内存，即使 StatefulSet 保留原 Pod UID，也要核对新容器并重新完成交接。[工作站成员入口](https://sim.agtaguero.win/)

恢复接收器前，从所选发布槽的身份服务归档取出原接收器的 7 个 Kubernetes 资源，从原项目的公开配置读取登记的 issuer。接收器独立于主 Helm 服务。工具接受 Kubernetes List JSON 或含接收器 StatefulSet 与配套 NetworkPolicy 的多文档 YAML。它逐个验证候选地址的 TLS 证书和 OIDC 发现文档，核对授权、令牌交换及签名密钥端点，再从同一地址读取公开签名密钥。验证通过后，它把该地址写入 Pod 的 `hostAliases` 和网络策略的 TCP 443 单地址规则，并原子替换输出文件。演练站点可以用 `--address` 验证通往原提供方的专用地址。

```bash
python3 scripts/dev/resolve_recovery_oidc.py "$slot_manifest" --issuer "$registered_issuer" --output "$rendered_manifest"
```

工作站恢复盘 data1 也封存了该工具和原接收器清单。恢复已发布版本时，从该组合的 `bootstrap-index.json` 选择 `slots.current` 或 `slots.rollback`，将 `oauth` 指向的 JSON 与同一项的 `oauthSha256` 核对后，设为 `slot_manifest`。复验最初登记的 7 个资源时，选用下列目录的 `original-receiver.json`。JSON 恢复只需 Python 标准库。

```bash
(
  set -e
  route=/mnt/data1/sim-platform-backups/sim-registry-auxiliary-20261202/release-bootstrap/infrastructure/oidc-route-8b936654
  (cd "$route" && sha256sum -c SHA256SUMS)
  issuer=$(python3 -I -S -c 'import json, sys; print(json.load(open(sys.argv[1]))["issuer"])' "$route/route-index.json")
  python3 -I -S -B "$route/resolve_recovery_oidc.py" "$slot_manifest" --issuer "$issuer" --output "$rendered_manifest"
)
```

## 比较已提交的构建输入

在工程根目录用本地 Git 对象生成 JSON 计划。首次部署可多次传 `--role`。未指定角色时，`--initial` 和 `--base` 取仓库中原站发布清单的 22 个自研角色，`--state` 取本站已验收的角色。厂商镜像与归档恢复镜像单独核对。指定的 `$SITE` 是本站私有目录。

```bash
python3 scripts/dev/plan_image_updates.py --initial --role web --role control --role worker-data
python3 scripts/dev/plan_image_updates.py --base HEAD^ --commit HEAD
python3 scripts/dev/plan_image_updates.py --state "$SITE/releases.json" --values "$SITE/values.json"
```

`--base` 仅比较两个提交。部分发布、失败重试或回退后，按 `--state` 中每个角色实际通过验收的 `source_commit` 分别计算。新完整构建由发布器核对回执中的角色、摘要与配方，随现役和回退记录保存该提交。旧账、外部覆盖层或本地没有对应 Git 对象时按首次构建处理。保留旧账原样，不凭标签推断。仅传已确认的站点记录，待发布计划不能作为基线。

- `build` 表示应按所列目标进行材料检查，再用选定提交完整构建，交给 BuildKit 复用相同的依赖层。删除和改名也按完整目标处理，避免覆盖层遗留旧文件。
- `hold` 表示仍缺独立构建配方或存在多份现役摘要。解决后重算。构建计划不会复制主机环境、下载、构建、运行任务或更改集群。
  [离线材料预检](kubernetes-execution.md#从已封存的构件离线构建)和自动发布计划对 `--state` 使用相同检查。
  现役来源缺失、提交不可读、现役提交不在目标历史上、角色与原提交配方不符或待替换角色有未合并的变体时暂停。
  预览中的全量重建建议不能直接生成增量发布。旧站首次完整构建显式选择角色，保留旧账和回退入口。
- `unchanged` 仅表示比较范围内的代码和锁没有相关变化。更换外部基础镜像、构建参数或非 Git 输入要显式选中相应角色执行 `--initial`。部署配置另行核对，`deployment_paths` 是比较区间内的提示，不能证明线上配置一致。
- `config/kubernetes/` 下仅有三个 JSON 模板从通用镜像构建上下文排除。分别为 `cluster.example.json`、
  `workstation-cpu.example.json` 和 `workstation-storage.example.json`。
  第一个用于填写站点参数，后两个用于生成空站草案和规划容量。只改这三份不触发已有站点的镜像重建或配置复核。
  初次生成草案仍核对模板和实际参数。正式更新单独核对已接受的 values、站点和读回摘要。
  Chart、PVC、数据服务清单、其他示例和未知配置仍按各自规则复核。
- [主机专用的六份锁输入](../../scripts/dev/build_capability_image.py)按路径从公共构建上下文排除。
  只改 Octo 的 `requirements.in` 时复核该角色的直接版本与 JAX CUDA 扩展。其余五份要在对应的解析结果
  变化后才触发镜像更新。保留运行时读取的版本锁、源码声明和 GR00T 安装入口直接使用的 `requirements.in`。
  未登记的新文件沿用保守的影响范围。
- 独立构建从指定提交归档选中的目录，不读取根目录的 `.dockerignore`。单改它时，独立角色不重建。
  仍使用工作目录的旧配方保留复核。`.gitattributes` 能改变归档内容，仍按所有角色检查。
- 控制面的原生检查协调、对象 API 和回收程序只影响 `control`。任务容器的对象读写入口
  `artifact_store/worker_io.py` 仍属共享依赖。调整边界时核对注册处理器、输入容器、配对及预热入口。
- 宿主机上的 HTTP 媒体检查、基准检查以及验收脚本的 README 不参与 Python 镜像更新。构建归档按提交排除
  这三项和 `docs/validation` 内的 Markdown，保留采集及生成验收所用 JSON、执行脚本和其他未分类的验收程序。
  `scripts/dev` 仅打包 [IMAGE_TOOLS](../../scripts/dev/build_capability_image.py) 中的离线 wheel 工具、
  容器自检与已有脚本调用的辅助程序。新增调用要同步核对清单。构建器和锁仍在宿主机按提交验证，其改动按影响范围重建。
- RoboTwin 和 RoboCasa 串行评测的两个 HTTP 入口及[模型选项查询](../../local_platform/models/serial_catalog.py)仅由控制面使用。
  这些文件单独变更只重建 `control`。共享模型登记、资格核验和执行服务仍触发全部 Python 角色，按各角色实际源码基线计算。
- 旧根冻结与归属检查 `local_platform/persistence/freeze.py` 由 API、编排器和迁移命令使用，单独变更只重建 `control`。
  持久层其余共享模块（如 `domain.py`）继续触发工作镜像。新增工作入口时复核其完整执行依赖和动态登记。
- 可用 `--values` 检查当前站点的 JSON 镜像绑定。主发布保留原键，附属 Helm 发布使用 `helm/<集群>/<命名空间>/<发布名>/…`，独立容器使用 `workload/<登记键>`。命中配对 profile 的任一容器时，整个组合需重新冻结并验收。没有 values 时 `review_bindings` 为 `null`。
- 追加 `--site "$site"` 可离线核对当前修订记录的消费者、正式仓库地址及角色。只给 values 时只能根据其中列出的角色和摘要规划，无法证明工作负载与站点登记一致。计划不授予发布或执行资格。
- 主发布仍保留已登记的旧镜像地址时，配合 `--state`、`--values`、`--site` 使用 `--observed`，传入站点先前确认的 `observed-<修订>.json`。计算命中范围前核对当前修订、完整镜像绑定摘要、消费者位置、原始来源与正式地址。不能从现有 values 临时生成例外，也不能将主发布的例外用于附属服务。

### 无显示器节点的渲染

[原生镜像](../../config/kubernetes/images/Dockerfile.native)按锁定环境写入[驱动发现清单](../../config/kubernetes/images/native_graphics.py)。
MuJoCo 采集使用 EGL，ManiSkill 和 Simpler 所用的 SAPIEN 同时需要 EGL 与 Vulkan。
保留 Mesa，遇到同名但内容不同的 NVIDIA 清单则中止构建。节点仍须向渲染容器提供驱动库和分配的设备。
清单不指定物理卡号，也不改变推理容器的资源请求。验收时分别核对实际设备 UUID、图像解码和轨迹读回。
只检测到 CUDA 设备无法证明无显示器渲染可用。

### 限制本机候选镜像

在同一台构建机上先用 `python3 -B scripts/dev/local_build_inventory.py` 只读检查项目的构建标签、
不同配置 ID、各角色占用、全部本机容器和其他标签的引用。逻辑大小按每个 ID 计一次，跨 ID 的共享层仍计入，
不能直接视为磁盘用量或删除收益。用 `docker system df` 核实宿主总量、`docker system df -v` 检查独占层。

工作站按暂存回执从[受限构建入口](../../scripts/dev/build_staged_image.py)处理单个目标。
预检和发布共用暂存字段清单。普通构建及冷热对照将完整暂存对象按键排序后计算 SHA-256，
构建器从固定源码和原件重建同一对象，装入镜像前须匹配该摘要。文件本身另按原始字节固定。
默认只做判定。单次和批量入口先用同一个 Linux 抽象 Unix 套接字互斥，再对所选暂存根加目录锁。
同一网络命名空间内即使选择不同暂存根，也只有一个入口可以继续。构建子进程继承本机互斥锁。
不同网络命名空间、旧工具和其他 Docker 写入者仍须单独协调。站点提供绝对路径和独立摘要。
原件目录有追加批次时，按预检顺序传入相同的 `--extend-catalog FILE SHA256`，或传入一份
[目录链清单](kubernetes-execution.md#从已封存的构件离线构建)及其独立摘要 `--catalog-chain FILE SHA256`。
单个和整批构建、主线交接与事件处理、首批 CPU 评审及站点更新计划都支持这两种互斥写法。

```bash
python3 -B scripts/dev/build_staged_image.py \
  --staged "$STAGED" "$STAGED_SHA256" --inputs "$INPUTS" "$INPUTS_SHA256" \
  --limits "$LIMITS" "$LIMITS_SHA256" --peak-bytes "$PEAK" --scratch-directory "$SCRATCH"
```

站点预算文件是仅含六个非负整数的 JSON 对象。全局项目上限为 `max_tags`、`max_ids`、`max_logical_bytes`，
每个角色的正常与测试标签上限分别为 `max_role_builds`、`max_role_checks`，Docker 文件系统保留 `reserve_bytes`。
单次 `PEAK` 以字节数覆盖完整目标逻辑大小和实测构建峰值中较大的一项，另留并发活动余量。
普通构建和整批结束时都比对全机配置 ID 集合，包含无标签镜像。只允许本轮预期的配置增量。
额外新增、原有 ID 消失或 Docker 所在盘可用量净减少超过本轮预算时，结果暂停复核，保留镜像和回执。
未归属项目的 ID 不计入项目配额。净变化包含同盘其他活动，无法测出两次采样间的峰值。
容量保护和站点发布前检查独立生效。

- 同一目标已有标签时，追加 `--existing "$LOCAL_RECEIPT" "$LOCAL_SHA256"` 复核原始本机构建回执。
  只有标签、角色、配置、提交、暂存内容、基座及本机读回均相符才返回 `reuse`。缓存对照另传原有
  `--cache-check` 名称，冷构建追加 `--cold`。普通和测试回执不可互换。
  直接构建与受限入口均按 `check-<名称>-cold` 和 `check-<名称>-warm` 分开标记。
  目标标签已存在时拒绝重新加载。带 `build_check` 或 `check-*` 标签的回执不可进入候选、
  验收或新发布。历史测试标签仍可盘点及按原规则退役。
- 允许构建时返回 `build`。仅在已获构建许可后追加 `--build "$NEW_RECEIPT" --scratch-free-bytes "$SCRATCH_RESERVE"`，
  由入口在同一把锁内重新判断并调用现有断网构建器。新目标按最坏情况各占一个标签和 ID。
  构建后再核对配置、标签变化和空间。受限入口要求本机读回的 ID 与构建配置摘要相同。
  BuildKit 另报的清单摘要只进诊断日志，复用仍核对原始本地配置回执。
  发布用清单摘要在封存时按导出内容重新计算，仍须另行验收。
- 退出 1 为暂停，退出 2 为检查错误。超过预算、重复标签缺回执或并发变更均不能继续发布。
  直接运行底层构建器不会自动套用本站限额。本工具不删除对象。退役须另核对所有集群、离线引用、备份和回退版本。

### 只验证构建，不增加本机镜像

普通与冷热镜像已达数量预算、仍需验证新代码能否构建时，在上面的单目标命令中追加
`--cache-only "$TOTAL_CACHE_BYTES" --scratch-free-bytes "$SCRATCH_RESERVE"`。该选项立即执行构建。
使用已核验的本地基础镜像、暂存回执和同一套离线配方，Buildx 导出器固定为 `type=cacheonly`。
不与 `--build`、`--existing`、`--cache-check` 或 `--cold` 同用。

普通和只写缓存的构建都在最终镜像用户下执行断网检查。控制面检查入口、PG 和对象客户端，
并排除仿真依赖。数据镜像读回临时样本，拒绝序列错位和校验和错误。
Web 镜像检查 Nginx 配置与入口实际引用的静态文件。这三个角色复用[试点检查](../../scripts/dev/pilot_image_checks.py)。
[专用导出检查](../../scripts/dev/check_export_image.py)分别走平台能力探测和 CLI 入口，核对 LeRobot 与格式版本、
缓存回收。临时输出仅写入构建时挂载的 `/tmp`。命中缓存的步骤不会重新执行。
以上检查不启动站点，镜像启动、真实导出读回与集群资格分别验收。

- 单独设置本机 BuildKit **总**缓存字节上限，包含与镜像共享的部分。`buildx du` 的十进制读数各保留一个末位显示单位的误差，整数原始字节按精确值处理。
  若同次读数同时提供 `Shared` 和 `Private`，取分项之和与 `Total` 两个区间交集的上界。缺任一分项沿用总量上界。
  不扣除可回收字节。读数重复、矛盾或格式不明时停止。缓存预算仍预留一次目标峰值，Docker 与暂存目录同盘时磁盘再多留一份峰值。
- 核对当前全局项目数量与逻辑大小。没有要新增的角色标签，旧测试标签超额另由保留试算报告。
  构建后核对所有镜像行（含无标签 ID）、缓存总量、增长估算与磁盘余量。超限或绑定变化时停止后续批次，保留现场。
- `sim-platform-cache-only.v1` 只记录这次构建检查，不能复用为普通镜像、封存、运行或发布凭证。
  构建缓存会占空间，失败也可能留下缓存。预算是前后检查，无法替代文件系统配额或控制其他进程。
- `Dockerfile.platform` 和 `Dockerfile.native` 在各最终目标完成构建和检查后声明
  `SOURCE_COMMIT` 并写入 `org.opencontainers.image.revision`。原生目标从不带该参数的
  `native-runtime` 继续构建，保持各自的入口和非特权用户。Web 先核验基础镜像、复制静态资源并
  运行 Nginx 检查，最后校验 40 位小写十六进制提交号并写标签。
- 提交号变化时，相同的构建输入可以复用之前的检查层。需要判断某次是否执行检查时，
  区分 BuildKit 的 `CACHED` 和 `DONE`，同时对照构建参数、Dockerfile 及实际复制的文件。
  仅改文档时可在隔离环境显式选择相同目标对照，日常发布仍按真实变更计划决定构建范围。
  正式发布须从已加载的候选镜像独立读回提交标签、镜像配置和内容摘要。

### 先核对整批构建

新回执在私有目录内先核验，末个目标还要等全批读回。通过后原子发布到新路径。
出现并发标签变化、峰值超限、读回未完成等情况，保留能取得的原始内容、摘要和原因。
实际调用构建器前，先在私有暂存目录写入 `request.json`，记录预期标签、提交、暂存与限额摘要。
若进程返回失败且无可读的构建回执，尽量在输出路径留下 `missing-build-receipt`。即使 Docker 中已有同名标签，
也不能确认由本次构建产生。进程被强行终止时，检查未完成目录中的请求和本机库存。对账后保留在用映射，
缺少原回执的标签须独立处理，不改名重试或自动删除。
`sim-platform-held-image.v1` 或 `.build-pending-*` 内的文件不可复用、封存或发布。
旧版回执缺少当时的暂停记录，须按原有构建证据复核，不可从现有标签补签。

同一源码提交有多个目标时，通过[批量入口](../../scripts/dev/build_image_batch.py)共用上述限额和互斥锁。
每个目标追加一次 `--staged FILE SHA256 PEAK_BYTES`，要复用的已有普通构建另传 `--existing FILE SHA256`。
首次可显式选取角色。以下例子只对首批三个角色做试算，所有文件均传绝对路径及独立保管的摘要。

```bash
python3 -B scripts/dev/build_image_batch.py --initial --commit "$COMMIT" \
  --inputs "$INPUTS" "$INPUTS_SHA256" --limits "$LIMITS" "$LIMITS_SHA256" \
  --scratch-directory "$SCRATCH" --scratch-free-bytes "$SCRATCH_RESERVE" \
  --staged "$CONTROL" "$CONTROL_SHA256" "$CONTROL_PEAK_BYTES" \
  --staged "$WEB" "$WEB_SHA256" "$WEB_PEAK_BYTES" \
  --staged "$DATA" "$DATA_SHA256" "$DATA_PEAK_BYTES"
```

- 若只验证这一批 Dockerfile，在上面的命令末尾加 `--cache-only "$TOTAL_CACHE_BYTES"` 即执行。
  使用与[单项目标](#只验证构建不增加本机镜像)相同的容量检查。所有暂存回执和各自申报的峰值先通过预检，
  再在同一把本机锁下逐个执行。每次按最新空间和缓存总量核算当前角色，核对构建器及整个引擎的镜像清单。
  共享盘上同时为构件展开和构建留空间。中途超限或镜像清单变化即停。任何异常或缺少完整报告时均不得判为成功。
  `sim-platform-cache-batch.v1` 的 `checked` 记录实际通过的角色，整批通过需要 `decision=cache-only`。
  不生成候选镜像，不能接 `--existing`、`--build-directory`、`--record-progress` 或 `--resume`。
- 已有发布账本的更新用 `--handoff "$HANDOFF" "$HANDOFF_SHA256" --state "$SITE/releases.json"` 取代 `--initial`。
  传入与[主线交接](#核对本地主线事件)一致的基础镜像和构件库追加批次。只有 `build` 事件可以接续。
  角色、基础镜像或构件批次不一致，账本或主线变化时均停止。无变化、暂停或待复核配置的事件留在交接阶段。
- 使用同一库存快照检查全部目标。已核实的复用不新增用量，新增镜像逐个预留一个标签和一个配置 ID。
  Docker 盘按新增目标的申报峰值之和试算，串行暂存盘按其中最大值试算。共盘时两项相加，
  再加上两处保留量中的较大值。单目标共盘也要同时留出材料展开和加载镜像的空间。
  预留是计算结果，无法阻止其他进程写盘。
- 退出 1 时检查 `blockers` 和各角色的决定。退出 2 表示校验或命令失败。预检通过且允许本地构建时才追加
  `--build-directory "$EMPTY_OUTPUT"`，输出目录须预先存在且为空。工具锁内逐项复核并构建，末尾再核对所有标签和回执。
  实施中失败可能留下部分镜像或回执。先盘点并复核，再用新目录续做。不得删除旧材料、伪造缺失回执或直接发布。

#### 中断后复用已完成的角色

1. 需要续做时，在上述实际构建命令上附加 `--record-progress`。每个新镜像通过普通回执核对后，
   在专属输出目录独占创建 `.batch-progress-NNNN`，标准错误给出文件名和 SHA-256。独立保存该对值，
   标准输出仍单独保存批次报告。全为 `--existing` 且复用通过时不创建检查点。
2. 中断后保留原目录。把 `--record-progress` 替换为 `--resume "$LAST_PROGRESS" "$LAST_PROGRESS_SHA256"`，
   将 `--build-directory` 换成另一个空目录。提交、交接、构件来源、基础镜像、限额、暂存盘、
   各角色顺序、暂存摘要、峰值及既有 `--existing` 参数保持一致。工具重新核对标签、输入、可用容量
   和当前交接，只构建余项。新检查点包括此前验证的角色。用最后一次成功的整批报告进入后续封存核对。
3. 续建实际启动前，在同一暂存盘的 `.batch-resume-<摘要>/` 追加本次输出目录的位置。
   保留该索引和所有尝试目录。即使切换到另一个空输出目录或标签后来消失，也要核对同一检查点的历史尝试。
   旧版未写索引，续用它留下的检查点前须人工核对该批次的其他目录。
4. 首个检查点写出前中断、目录失联、有额外输出、标签缺少回执、超出预算等情况须先人工核对。
   若同一前缀已有更新的检查点，改用最新检查点。仅剩匹配的下一角色构建意图且没有对应标签时可重试。
   暂停记录本身不能充当回执。
   检查点不许可部署，不能据此覆盖旧文件或跳过验收。

### ManiSkill 仿真镜像的 PhysX 库

`gen-maniskill` 与 `bench-maniskill` 从构件库复用同一份单文件归档。若缺件，指定已核验的
`libPhysXGpu_64.so` 原件与新的空目录，在当前构建提交执行以下命令。

```bash
python scripts/dev/maniskill_physics.py --library "$PHYSX_FILE" --output-directory "$INCOMING"
```

工具按 `config/runtime-specs/maniskill/ppo-checkpoints.json` 核对文件大小和摘要，
输出的文件名、字节数和 SHA-256 必须与同目录 `generation-image-build.json`
和 `image-build.json` 的 `build_inputs` 一致。已有归档可直接复用，缺件时按
下文的构件追加流程用 `--role gen-maniskill` 入库一次。评测两侧共用材料清单
和解释器，只有仿真侧与生成镜像复制经过核验的库层，`policy-maniskill-torch`
不带这份动态库。构建、装配发布计划时分别核对原始库与归档的绑定。

通用环境运行可直接使用镜像内的 CUDA 物理库。配对评测仍按已登记的模型修订
核验专属输入。回放包只提供轨迹和元数据，禁止从中加载动态库。设备上的实际
运行、渲染和任务成功判定需要分开验证。

### RoboCasa 原始示范回放材料

本机发布清单未启用 `replay-robocasa`。需要替代 `generation-robocasa` 时，先复核
[独立回放清单](../../config/runtime-specs/robocasa/image-inputs/replay-linux-amd64-cp311.wheels.lock.txt)。
从已核对的材料目录和空临时目录运行以下命令。使用工程开发解释器，工作区输入须与 HEAD 相符。

```bash
python -B -m scripts.dev.check_robocasa_replay_inputs \
  --material-catalog "$CATALOG" --catalog-sha256 "$CATALOG_SHA256" \
  --scratch-root "$SCRATCH" --min-free-bytes "$RESERVE_BYTES"
```

[工具](../../scripts/dev/check_robocasa_replay_inputs.py)按评测端的同一组选取规则还原两份 Git 源码，
不展开单独挂载的资产，也不运行上游安装脚本。核对回放身份、直接依赖、发行文件摘要及 Linux amd64
CPython 3.11 的 wheel 标签。上游的通用安装要求和本机回放所需导入范围分开记录。
缺件、声明冲突和未验证的可选依赖返回 1，材料错误或空间不足返回 2。返回 0 也仅说明此轮材料检查通过。
还须有专用配方、目标系统层和图形库、只读资产与示范来源，并在目标镜像中实跑。
评测镜像的 `robocasa` 环境和 MimicGen 的验收均不能替代此项。

### 不使用工程虚拟环境的候选检查

在核对过的提交上，使用系统 CPython 3.10 及以上版本、Git 和构件库，可运行以下[候选工具入口](../../scripts/dev/run_candidate_tool.py)。
先独立核对工具批次目录与摘要。命令中 `--tools` 指向工具依赖批次，后面的材料目录按原命令传递，
两者可以使用不同的已核对批次。例子用同一批次合并待取件。

```bash
python3 -I -S -B scripts/dev/run_candidate_tool.py --tools "$CATALOG" "$CATALOG_SHA256" \
  plan_candidate_materials --commit "$COMMIT" --material-catalog "$CATALOG" \
  --catalog-sha256 "$CATALOG_SHA256" --fork-repack-sha256 "$REPACK_SHA256"
```

入口只接受 `--help` 列出的工具。把后文的 `"$PYTHON" -B -m scripts.dev.TOOL`
替换为 `python3 -I -S -B scripts/dev/run_candidate_tool.py --tools "$CATALOG" "$CATALOG_SHA256" TOOL`。
标准错误第一行记录选中的清单、锁和工具摘要，标准输出和退出状态保留所选工具的语义。
候选构建工具从[平台锁](../../config/requirements/local.lock.txt)选择通用的 `packaging` wheel，Python 3.10 另取 `tomli`。
`plan_cpu_checks`、`plan_workstation_storage`、`check_workstation_pilot`、`seed_recovery`、
`manage_release_images`、[设备插件规划工具](../design/local-workstation-k3s.md#离线复核设备插件) `plan_gpu_plugin`
只用控制镜像锁定的 CPython 3.10 Linux 版 PyYAML wheel。工具批次应包含这份原件。
入口核对版本、摘要、文件名及平台标签，从临时 ZIP 导入纯 Python 模块，不加载 wheel 内的编译扩展。

`check_workstation_disk` 和 `configure_cluster_pools` 另用[数据库锁](../../config/requirements/postgres.lock.txt)
内的 `psycopg` 与 `typing-extensions` 两个通用 wheel。宿主需可加载系统 `libpq`，启动记录带
`libpq_version`。该路径指定 Python 驱动，不展开二进制 wheel 或复用宿主虚拟环境。
缺少客户端库时停止，不能凭之前的心跳接单。无数据库的磁盘检查仍可通过
`python3 -B -S -m scripts.dev.check_workstation_disk` 运行，所需的 `findmnt` 和 `lsblk` 由宿主提供。
资源池离线试算用 `--node-inventory`，现场更新另需核验目标和写入权限。

先用只读的 `manage_release_images catalog` 核对角色。涉及现场的子命令仍需对应的站点配置、授权和外部工具。
退出时清理临时副本，不安装、不从用户环境或网络补件。子命令的独立校验、构建前置条件和授权边界保持不变。
此入口不替代测试框架、编译工具链、Docker、原生运行环境或切换与退役验收。

### 从构件库批量复建原生候选

当前 22 个在用角色已有独立配方，全部走[普通批量构建](#先核对整批构建)。
[候选批次入口](../../scripts/dev/build_native_batch.py)仅用于重现尚有角色缺独立配方的历史提交。对当前提交会报告没有待构建的候选。
它按提交变化选择角色，先核对全部选中角色的原件和构建输入，再串行使用本机 BuildKit。
只需要核对材料时用 `--review-only`。以下首轮示例还执行有总量上限的缓存构建。

先在站点私有位置准备 `sim-platform-native-inputs.v1` JSON。所有摘要均为已独立核对的小写 SHA-256。

| 字段 | 来源 |
| --- | --- |
| `schema` | `sim-platform-native-inputs.v1` |
| `catalog`、`libero_catalog`、`base_inputs` | 各含 `batch` 和 `sha256`。前两份指向构件库 `manifests/<批次>/catalog.json`，LIBERO 使用双次构建时的原始批次。第三份指向 `manifests/<批次>/inputs.json` |
| `products_sha256` | [构建成品归档](../../scripts/dev/store_candidate_products.py)的 `manifests/products-<摘要>/index.json` 摘要。按角色还原源码包构建产物、工具链输入和原始回执 |
| `fork_repack_sha256` | 已存档的 RoboCasa 专用 OpenPI 源码重打包件摘要 |
| `torch_cuda_arch_list` | 与目标 GPU 兼容的 cuRobo 编译架构字符串，按站点配置 |
| `peak_bytes` | 按工具支持的全部角色提供每次构建峰值字节预算，各为正整数。选择子集时仍保留完整预算 |

在干净工作树中指定当前完整提交。构件库、暂存和证据使用绝对路径，暂存目录与输出父目录已存在且位于工作树和构件库外，输出目录必须全新。
`LIMITS` 采用[本机候选限额](#限制本机候选镜像)。`RESERVE`、`TAR_LIMIT`、`CACHE_LIMIT` 分别是暂存保留量、单个基础镜像归档上限和构建缓存总上限，单位均为字节。

```bash
python3 -I -S -B scripts/dev/run_candidate_tool.py --tools "$CATALOG" "$CATALOG_SHA256" \
  build_native_batch --commit "$COMMIT" --profile "$PROFILE" "$PROFILE_SHA256" \
  --limits "$LIMITS" "$LIMITS_SHA256" --library "$LIBRARY" --scratch-directory "$SCRATCH" \
  --scratch-free-bytes "$RESERVE" --max-base-tar-bytes "$TAR_LIMIT" \
  --output "$NEW_RECEIPTS" --initial --cache-only "$CACHE_LIMIT"
```

- 省略 `--role` 按当前提交的角色目录选择尚缺独立配方的候选，或重复指定不同候选。已登记的角色走[普通构建](#先核对整批构建)，不再加入这个批次。切换配方后保留原配置内九个预算，集合收缩时用 `--initial` 建立新基线。构建期间保持提交和镜像库存不变。
- 下一轮换新输出目录，将 `--initial` 换为 `--since "$PREVIOUS/summary.json" "$SUMMARY_SHA256"`。
  仅复用同一输入配置与角色集合、可追溯到祖先提交的完整缓存批次。保留相邻的每个角色的 `<角色>.review.json` 和 `<角色>.cache.json` 回执及原提交。
  `reuse` 表示沿用已核过的构建记录，不能保证缓存层仍驻留。检验冷恢复时另做实际构建。
- 失败或中断保留现场。只有 `request.json`、部分回执或仅材料预检的批次不能用作增量基线。修复后从最近完整缓存批次重试。
  输入配置、角色集改变或没有可信基线时使用 `--initial`。
- 缓存批次不加载标签、发布或部署。需要运行容器时单独校验加载回执和本机引用。候选的 `release_eligible` 保持为假。

### LIBERO 评测原件

评测和历史回放使用独立环境。[评测原件锁](../../config/runtime-specs/libero/evaluation-inputs.lock.json)按 Linux amd64、CPython 3.10.12 固定两份需求的并集。核对原件时使用已记下的目录摘要，不执行归档代码。以下命令默认只对索引，首次复核构件或有损坏迹象时追加 `--verify-payloads` 核验内容和 wheel 标签。

```bash
python3 scripts/dev/check_libero_materials.py --commit "$COMMIT" \
  --material-catalog "$CATALOG" --catalog-sha256 "$CATALOG_SHA256"
```

检查同时核对回放环境已登记的相同源码包和成品、独立的构建后端锁和 CMake。运行环境使用的 setuptools 单独固定。退出 1 时查看 `missing` 和 `unlocked_products`，分别表示缺少原件或已登记文件、缺少可复现的源码包成品锁。退出 2 表示输入不匹配或检查出错。返回 0 也只证明此处的包清单完整。还需核实工具链、源码、依赖解析、系统层、资产和原生执行，不能据此替换 `bench-libero` 正式镜像。

用[候选工具入口](#不使用工程虚拟环境的候选检查)或包含 packaging 的现有验证解释器运行[源码成品复核](../../scripts/dev/check_libero_products.py)。默认校验三个原始归档的摘要、文件和构建声明，
读取 setup.py 的字面量，不执行其中代码。另核对[评测镜像输入](../../config/runtime-specs/libero/image-inputs/evaluation.json)、
Git 和系统包索引以及独立录像 wheel 和可执行文件摘要。基础镜像、源码还原与系统包内容有各自的检查。

```bash
python3 -B -m scripts.dev.check_libero_products --commit "$COMMIT" \
  --material-catalog "$CATALOG" --catalog-sha256 "$CATALOG_SHA256"
```

需要核实完整离线材料时，单独运行下列命令。若使用增量构件库，按父子顺序逐次追加
`--extend-catalog FILE SHA256`。在现有的绝对路径 `$SCRATCH` 下临时还原稀疏 Git 包，
结束时释放，保留指定的可用空间。`$MAX_TAR_BYTES` 是每个基础镜像所有层展开后的字节上限。

```bash
python3 -B -m scripts.dev.check_libero_products --commit "$COMMIT" \
  --inputs "$INPUTS" --inputs-sha256 "$INPUTS_SHA256" \
  --scratch-root "$SCRATCH" --min-free-bytes "$RESERVE" --verify-diff-ids "$MAX_TAR_BYTES"
```

该模式逐件核对评测环境、平台 Python 的 runtime 与 resource 两组依赖、Debian 包、协议源码
以及两份基础镜像的配置、压缩层和解压摘要。平台层按原生 Dockerfile 的规则独立选取 wheel，
通过 `image_inputs.platform_groups` 查看各组锁和匹配文件，通过 `platform_payloads_checked` 确认
内容复核。只有在同一次核验中已读过且文件名与摘要均一致的文件才复用其核验结果。
结果分开标记 `payloads_checked` 和 `image_inputs` 下的各项核验，保留材料批次链。
它不会执行第三方安装脚本、接触 Docker、生成成品锁或授予验收资格。

用于 EGL 编译的 [GCC 11.4 和 Make 4.3 输入锁](../../config/runtime-specs/libero/image-inputs/egl-toolchain.lock.json)
独立于 Python 依赖。只在具有匹配系统包的构建机上运行一次 `--capture`。它按组核对程序、头文件、编译和链接库，
在写入前比对完整归档摘要。已有归档时直接从第二条命令开始，无需原主机、原 Python 环境或 dpkg。
归档和解开目录都使用独立的绝对路径，写入时须为新路径。验证脚本仅依赖 Python 3.10 以上的标准库。

```bash
python3 -B -m scripts.dev.libero_toolchain --capture "$NEW_KIT" --min-free-bytes "$RESERVE"
python3 -B -m scripts.dev.libero_toolchain --archive "$NEW_KIT"
python3 -B -m scripts.dev.libero_toolchain --archive "$NEW_KIT" --stage "$NEW_ROOT" --min-free-bytes "$RESERVE"
```

归档约 98 MiB，解开另预留 120 MiB。仅在构建时只读挂载解开的目录。以下约定适用于已验证的 amd64
构建环境。以挂载点为 `SYSROOT`，编译工具取自其 `usr/bin`，编译器运行库取自 `support`，
对 C、C++ 编译及链接统一传 `--sysroot`。不将这些库加入仿真镜像或宿主全局路径。
该归档不含 Python、CMake、Python 后端或上游软件包。三份源码仍需单独的离线构建授权。
成品复核输出的 `compiler_archive` 只给出应使用的摘要和字节数，不能证明某个 wheel 的编译来源。

获得构建许可、使用固定工具链和不同干净目录完成两次离线构建后，可在首条源码成品复核命令中追加
`--first "$FIRST" --repeat "$REPEAT" --output "$NEW" --min-free-bytes "$RESERVE"`。
两个绝对路径各只放三个原始 wheel。复核全部原件和既有成品，再比对 RECORD、目标依赖、源码、脚本、许可和两个 EGL 可执行文件。
对两个程序静态读取 ELF64 的加载器、入口、依赖库和版本需求。复核报告中每个程序的
`required_versions` 按库列出要求。拒绝自带搜索路径、缺失的库或版本以及无法解析的版本表。
更换基础镜像或 Debian 锁时，须从目标 amd64 根文件系统中重新核对链接器及四个库的实际版本定义
（`readelf -WV` 的 Version definition section），同步[允许的版本集合](../../scripts/dev/libero_abi.py)与输入摘要。
此步骤只检查加载约束，不能证明每个符号、驱动或真实设备可用。后续仍须在候选镜像内执行原生测试。
仅剔除已识别的 CMake 中间文件，使用固定时间、顺序和模式重打包，任何保留内容不一致均拒绝。
新目录包含三个派生件、`proposed.lock` 和 `candidate-image-build.json`。最后写出 `review.json`，缺该文件即为未完成。原始成品和正式锁不变。
草案按 `config/runtime-specs/libero/` 的相对目录引用同级 ManiSkill 系统包锁。仿真环境保留 imageio-ffmpeg 0.5.1。
[配对目标](../../config/kubernetes/images/Dockerfile.native) `libero-bench` 使用平台的 imageio-ffmpeg 0.6.0，
[核对归属及摘要](../../config/kubernetes/images/native_libero.py)后将 FFmpeg 7.0.2 硬链接至固定工具路径。
由运行账户再核对同一文件、仿真源码、环境和入口。跨层写入可能导致底层文件复制，容量以实际镜像层为准。
已登记的 `bench-libero` 使用[独立配方](../../config/runtime-specs/libero/evaluation-image-build.json)与[99 项运行锁](../../config/runtime-specs/libero/evaluation-linux-amd64-cp310-cpu.lock.txt)。
其中 92 个上游 wheel、4 个回放共用成品和 3 个双次构建成品逐项与评测原件对应。后续构建要从构件目录直接读取这些 wheel。
草案或原始双构建回执不能替代新提交的普通构建、封存和运行验收。
独立文件无法证明构建过程。仍需两份来源和工具链回执、目标镜像读回、动态链接及实际执行检查。

### 合并候选角色缺件

[离线汇总工具](../../scripts/dev/plan_candidate_materials.py)从指定提交和本地目录重算六个评测角色与两个 OpenPI 角色的
缺件。按 SHA-256 去重，分别给出单独取件和仅该角色使用的体积。重复 `--role` 可选择子集。
OpenPI 的 RoboCasa 分支使用平台参考锁，比较上游分支的额外候选需另跑 OpenPI 预检。

```bash
"$PYTHON" -B -m scripts.dev.plan_candidate_materials --commit "$COMMIT" \
  --material-catalog "$CATALOG" --catalog-sha256 "$CATALOG_SHA256" \
  --fork-repack-sha256 "$REPACK_SHA256"
```

无发行清单时体积为 `null`。要估算传输量，同时传入 `--release-inventory` 和独立核对的
`--inventory-sha256`。本地 JSON 的 `schema` 为 `sim-platform-release-inventory.v1`，`files` 数组逐项记录
`filename`、`sha256`、`url`、正整数 `bytes`、发布记录摘要 `index_sha256`、`requires_python`
（缺失用 `null`）和布尔值 `yanked`、`indexed_size`。只有目录给出且核对过大小才把后者设为真。
输入须先对照官方记录，工具离线核对所选锁、目标标签、Python 约束、来源范围和撤回状态。
不能以本地清单替代上游原始记录。已入库的文件自动退出缺件统计。结果不含系统包、工具链及
源码构建产物。Git 缺件和未决包另列。命令成功只表示算出了清单，下载授权、实物校验与构建验收须分别记录。

### 核验获准的 PyPI wheel 清单

[取件工具](../../scripts/dev/fetch_candidate_wheels.py)只处理上一步有官方大小记录的 PyPI wheel。
提供已复核的计划 JSON 和另行批准的 CSV，两者各用独立的 SHA-256 固定。
CSV 表头为 `filename,sha256,bytes,url,roles`，每行一个文件，角色用空格分隔。
使用同一用户独占、没有软链接的临时目录。下面的命令仅读清单和已有文件，不发请求。

```bash
"$PYTHON" -B -m scripts.dev.fetch_candidate_wheels \
  --plan "$PLAN" "$PLAN_SHA256" --approval "$CSV" "$CSV_SHA256" --stage "$ABSOLUTE_STAGE"
```

获得下载授权后，才可追加 `--fetch-bytes "$PENDING_BYTES"`，字节数必须等于复核的剩余总量。
默认中断即停。若另行允许断流后继续，可用 `--continuations N` 指定每个文件最多续取几次。
只向原地址请求尚未收到的字节。已接收部分留在本次临时文件中，拒绝重定向、忽略范围的响应、
错误偏移、编码、长度或完整哈希。每份原件通过校验后才写入同名 wheel 和独立收据。

发生错误时保留已完成项及 `stopped.json`。新请求先核实原因和获准范围，在新的私有目录
复用原来已核对的完整文件和配套收据。默认遇到不完整文件对、陌生文件或中止记录均拒绝联网。
这一步不执行 wheel、不写正式索引。归档结构、RECORD、平台标签、入库和构建资格分别检查。

如果一部分文件已入构件库，在新的私有暂存目录只放入这些文件对应的原始 `.whl.json` 收据。
在取件检查命令后加 `--reuse-catalog "$LATEST_CATALOG" "$LATEST_SHA256"`。逐件核对同一批准表中的
原地址、摘要、大小和收据，直接从指定批次读回包体，`from_catalog` 记录复用数。库中有对应项但缺收据、
对象缺失、暂存副本损坏或摘要不符均会中止。不会将这些情况当成缺件重新下载。不得把中断记录移走后原地续传。

### 校验候选 wheel 并追加构件

[入库工具](../../scripts/dev/ingest_candidate_wheels.py)默认只读，不联网。用原取件计划、发行清单、计划生成时的构件目录
和批准的 CSV 重算对应提交的锁、目标平台及来源。已有后续批次时，按顺序追加
`--extension "$NEXT_CATALOG" "$NEXT_SHA256"`，每次只接受同一构件库内的直接增量，不接受替换。

```bash
"$PYTHON" -B -m scripts.dev.ingest_candidate_wheels \
  --plan "$PLAN" "$PLAN_SHA256" --approval "$CSV" "$CSV_SHA256" \
  --material-catalog "$ORIGINAL_CATALOG" --release-inventory "$RELEASE_INVENTORY" \
  --stage "$ABSOLUTE_STAGE"
```

使用上述收据复用模式时，将同一批次作为增量链末端，在入库命令后加 `--reuse-archived`。
仍需传入完整链上的 `--extension`，库中原件照常做标签与包内复核，无需把包体再复制回暂存目录。
每份原件须有相符的传输回执。逐份核对整包摘要、分发名、版本、标签和路径，流式验证
`RECORD` 中每个普通文件的长度和摘要。对元数据和展开量设上限，不执行包内容。
缺文件返回 1，保留缺件字节数和已核文件结果。来源、锁、包内记录、父批次或空间有误时返回 2。
通过时返回 0。只读结果中的 `append_bytes` 是当前批次链尚未收录的输入字节数。

获准入库且所有原件齐备后，同一命令追加 `--append-bytes "$APPEND_BYTES" --min-free-bytes "$RESERVE_BYTES"`。
暂存时复核字节，再写入独立批次，读回新增对象并对照父目录。全部命中时不再写新批次。
保留原计划、批准摘要、传输回执和本次输出，新批次不会切换活动索引、安装依赖或赋予构建及发布资格。
若写入期间中断，原目录仍可用。恢复前核对已写入的对象和回执，重跑时只复用内容一致的对象。

### 离线还原评测源码

在已核对的工程提交中，用已有平台验证解释器从仓库根运行下面的检查。选择普通私有临时目录，
按所在磁盘的空余下限传入字节数。检查读取构件目录及其独立摘要，在临时目录还原 Git 提交、
子模块和所选文件，核对角色实际需要的输入，不启动上游代码。原工作区可不带 `.runtimes`。

```bash
for role in bench-libero bench-robotwin bench-robodojo policy-octo policy-pi05-robodojo; do
  "$PYTHON" -B -m scripts.dev.check_candidate_sources --role "$role" \
    --material-catalog "$CATALOG" --catalog-sha256 "$CATALOG_SHA256" \
    --scratch-root "$SCRATCH" --min-free-bytes "$RESERVE" || exit 1
done
"$PYTHON" -B -m scripts.dev.check_candidate_sources --role bench-robocasa \
  --material-catalog "$CATALOG" --catalog-sha256 "$CATALOG_SHA256" \
  --robocasa-repack-sha256 "$REPACK_SHA256" --scratch-root "$SCRATCH" --min-free-bytes "$RESERVE"
```

`bench-robocasa` 走[普通构建](#先核对整批构建)，使用[仿真配方](../../config/runtime-specs/robocasa/evaluation-image-build.json)
和 `robocasa-bench` 目标。离机恢复时，连同基础镜像、平台包、Debian 包、仿真 wheel 和两个稀疏 Git 包，
携带[两项共用原件](../../config/runtime-specs/policy-pi05-robocasa/image-fork.lock.json)及包含它们的构件目录追加链。
仿真端需要载入评测入口和客户端，与 `policy-openpi-robocasa` 共同使用本地 OpenPI 分支重打包件
及原始固定源码安装回执。两端均核对分支全部文件、评测协议和回执。保留回执原始字节，
不能根据重打包件重签官方归档收据。场景资产和模型另按运行时约定只读提供。

共享 GPU 的两个容器也要各自核对源码。Octo 只核对策略所用的协议文件，模拟器文件由 `bench-simpler` 核对。

要核对 RoboCasa 仿真端，需同时给出重打包件和**原始**固定源码安装回执。下面的检查在临时目录还原源码，
读取已锁定 wheel 的元数据，不执行下载包或安装脚本。

```bash
python -B -m scripts.dev.check_robocasa_inputs \
  --material-catalog "$CATALOG" --catalog-sha256 "$CATALOG_SHA256" \
  --fork-repack-sha256 "$REPACK_SHA256" --source-receipt "$RECEIPT" "$RECEIPT_SHA256" \
  --scratch-root "$SCRATCH" --min-free-bytes "$RESERVE"
```

默认检查保留上游完整要求，未满足时返回 1，差异见 `editable_conflicts`。
`simulation_profile` 另用[现有仿真配置](../../config/runtime-specs/dependency-profiles.json)核对五个固定版本、
两个源码项目和锁内全部发行包的基础声明。只接受 RoboCasa 自身登记的两项精确例外。缺少已核验元数据、
声明变化或额外冲突都会阻止相应检查通过。可选依赖、求解器、真实安装和原生任务另验。
此配置不覆盖数据转换、回放、训练和独立策略容器。

仿真端不安装上游声明的 `lerobot==0.3.3` 和 `tianshou==0.4.10`。两者的依赖约束分别与本版 Gymnasium 和 Protobuf 锁冲突。
镜像内的 `pip check` 必须恰好报告上述两项缺失，同时单独核验控制器所需的 `qpsolvers[quadprog]`。任何新的缺项或版本偏差均会中止构建。

要单独检查[仿真镜像材料](../../config/runtime-specs/robocasa/image-inputs/evaluation.json)，
在上面的命令末尾增加 `--check-simulation-context "$INPUTS" "$INPUTS_SHA256" --max-base-tar-bytes "$LIMIT"`。
两个基础镜像的索引和包清单可来自同一构件库的不同固定批次。每个基础镜像各自受解压字节上限约束。
该模式要求完整核验 wheel、求解器扩展、两个源码项目和分支回执，且上游缺项恰为已登记的两项。
随后复核基础镜像压缩层和解压摘要，按正式分组暂存平台包、仿真包和 Debian 包，
只放入选定源码，不带场景资产。临时目录随检查结束清理。成功时返回 0，报告保留上游冲突和
`simulation_context`。此模式未执行安装、镜像构建或仿真，不改变发布目录。

仅在复核旧候选时，把本次上下文检查的 JSON 与独立 SHA-256 一起交给[原生候选构建器](../../scripts/dev/build_native_candidate.py)。
它需要干净的同一提交、同库基础镜像索引、构件目录、原始回执和可用的本地 Docker 基础镜像。
构件库中已验证的原始回执副本也可以作为输入。构建前再次装配并逐项比对，不接收现成上下文。

```bash
python -B -m scripts.dev.build_native_candidate --role bench-robocasa \
  --review "$CHECK" "$CHECK_SHA256" --material-catalog "$CATALOG" \
  --base-inputs "$INPUTS" --source-receipt "$RECEIPT" --max-base-tar-bytes "$LIMIT" \
  --limits "$LIMITS" "$LIMITS_SHA256" --peak-bytes "$PEAK" --max-cache-bytes "$CACHE_LIMIT" \
  --scratch-directory "$SCRATCH" --scratch-free-bytes "$RESERVE" --cache-only
```

`--cache-only` 只使用本地基础镜像和有上限的构建缓存，不产生标签。经确认需要容器验证时，
将该选项替换为 `--load-candidate "$NEW_RECEIPT_DIR"`，使用全新绝对目录。
候选按角色分别限制为一份，已有同角色本地构建标签时停止载入。
`request.json` 记录意向，核对镜像用户、父层、库存、提交和容量后才写 `verified.json`。
中断后先按请求核对本地标签，不能仅凭标签认定通过。两个模式均不发布。
构建期间导入官方评测入口，核对 50 项 Gym 注册和步数上限，保留完整依赖冲突。
挂载只读资产后的实际执行、策略容器联调和集群资格另验。

单独验证 GPU 仿真时，用已经过本地构建回执核对的配置 ID。由调用方独占本次分配的 GPU，设置超时并检查退出后的进程与容器。
启动断网、只读根、禁拉取的临时容器，用镜像账户 `1000:1000`，工作目录 `/app`，提供独立的可写 `/tmp`。
按[资产绑定](../../local_platform/robocasa_assets.py)只读挂载 `MANIFEST` 文件和 `TREES` 两棵目录，保持在镜像中相对工程根的位置。
给定实际分配的 CPU 槽位与同值线程预算，设置 `SIM_PLATFORM_CONTAINER_GPU_COUNT=1`，
`SIM_PLATFORM_ASSIGNED_GPU` 和 `CUDA_VISIBLE_DEVICES` 都使用分配的完整 GPU UUID。需要 NVIDIA 计算、管理和图形能力。
不手填物理卡号或 EGL 序号。检查使用执行器相同的 CUDA、EGL 设备核对逻辑。

在工程根将[短场景探针](../../scripts/dev/probe_robocasa_candidate.py)按原始字节经标准输入交给容器内
`/app/.runtimes/envs/robocasa/bin/python -B -u -`，保留脚本摘要、容器配置摘要、日志和退出码。
首次核验或资产变化后在末尾追加 `--verify-assets`。日常复测只读固定清单和实际涉及的场景，
`assets_verified=false` 不证明全部资产字节一致。未将探针装入生产镜像。

仅当进程退出码为 0、三条 `RESULT` 完成记录依次包含 `CloseBlenderLid`、`OpenDrawer`、`ArrangeBreadBasket`，
且有最后的 `terminal` 记录和清理证据时，认定本次仿真冒烟通过。记录原始基座坐标超出单位区间和逐相机重绘差异，
不裁剪坐标。重绘改变物理状态或随机数状态、清理出错、提前退出都不能通过。此结果不授予原生评分或发布资格。

**OpenVLA-OFT** 使用[固定配方](../../config/runtime-specs/policy-oft/candidate-image-build.json)和同一构建器。
先用[离线检查](../../scripts/dev/check_oft_inputs.py)在临时目录内装配上下文。两个源码项目只从同一构件库
指定的 Git 包还原，检查 103 个 wheel、Transformers 源码版本、工作目录、系统库及两个基础镜像。
检查命令不运行包内代码。用新的输出路径保存标准输出，在本地留存摘要和审核通过的材料清单。

```bash
python -B -m scripts.dev.check_oft_inputs \
  --material-catalog "$CATALOG" --catalog-sha256 "$CATALOG_SHA256" \
  --base-inputs "$INPUTS" "$INPUTS_SHA256" --max-base-tar-bytes "$LIMIT" \
  --scratch-directory "$SCRATCH" --scratch-free-bytes "$RESERVE"
```

获准构建后，设置 `CHECK` 和 `CHECK_SHA256` 指向此次 OFT 检查结果，按 OFT 峰值调整 `PEAK`。
复用上面构建命令时，传 `--role policy-openvla-oft`，去掉 `--source-receipt` 及其参数。
[独立目标](../../config/kubernetes/images/Dockerfile.native)直接从原生运行时构建 `oft-candidate`，
在断网环境中以镜像账户检查指定分支、Prismatic、RPC、离线缓存和 CUDA 初始化状态。
可先用 `--cache-only` 验证完整流程。只有 `--load-candidate` 会额外写本机镜像。
该目标和文件名沿用已验证的输入路径。`policy-openvla-oft` 已接入普通构建，候选命令仅用于复核历史输入。不得用候选回执代替发布验收。

`bench-robodojo` 和 `policy-pi05-robodojo` 使用普通离线构建。
[仿真配方](../../config/runtime-specs/robodojo/evaluation-image-build.json)固定 295 个 wheel 和 6 个可编辑项目，
[策略配方](../../config/runtime-specs/policy-robodojo-pi05/image-build.json)固定 184 个 wheel 和 2 个可编辑项目。
策略构建另挂载 6 个 Hatchling 工具。两边分别核对候选审查过的 wheel 文件名与摘要、Git 提交、
可编辑安装顺序和依赖配置。更新材料后须重新运行 `robodojo_candidate` 并通过
[`review_lock`](../../scripts/dev/robodojo_recipe.py) 提取对应的 `image-inputs/*-review.lock.json`。
镜像内仍核对实际安装版本及 `pip check` 的唯一冲突。仿真侧 IsaacSim kernel 要求 FastAPI 0.115.7，
实际固定 0.121.3。策略侧 LeRobot 要求 rerun-sdk 0.24 至 0.27（不含），实际固定 0.22.1。
仿真镜像在 `.runtimes/sources/robodojo-source/Assets` 建立到固定版本资产目录的相对链接。
构建只写链接，拒绝覆盖已有同名路径。执行时将对应版本只读挂入 `.runtimes/assets/robodojo/<revision>`，
预检仍须确认链接目标、安装清单、机器人配置和布局。策略镜像不创建这个链接。
[Kit 两个扩展的六份原件](../../config/runtime-specs/robodojo/image-inputs/kit-extensions.lock.json)由站点在镜像外管理。
用[运行时材料工具](../../scripts/dev/robodojo_kit_store.py)在库内保留独立批次。第一条命令只收原件，
复用已核对的同摘要对象，全部就绪后才发布目录。第二条从库读回，对照已有目录，不需要原下载位置。

```bash
"$SITE_PY" -B -m scripts.dev.robodojo_kit_store --store "$MATERIALS" \
  --inputs "$KIT_DOWNLOADS" --min-free-bytes "$FREE_MIN"
"$SITE_PY" -B -m scripts.dev.robodojo_kit_store --store "$MATERIALS" --verify "$KIT_EXTS_3"
```

省略 `--verify` 可只检查库中原件。仅在具备复制权时，改用 `--output` 和库外全新的 `exts/3` 目录还原，
拒绝合并到已有安装。目录名在库中按锁摘要确定，保留回执的 `batch` 和 `catalog_sha256`。
这是外置运行时输入，不加入构建目录链，也不更改正在使用的环境或挂载。软件构建和材料核对都
不启动 Kit，不接受许可，也不证明资产加载、策略前向或集群评测已通过。

相机支架还需要[锁定的三份 MDL 和六份纹理](../../config/runtime-specs/robodojo/image-inputs/camera-materials.lock.json)。
用同一个入库工具，给上述两条命令分别追加 `--camera-materials`，将原件根与读回目录换为对应的相机目录。
保留锁中的相对路径。两批分别恢复到发布输入卷的 `robodojo-kit/<扩展锁摘要>/3` 和
`robodojo-kit/<相机锁摘要>/camera`。[任务挂载](../../local_platform/cluster_execution/executor.py)只给仿真侧提供只读目录。
只核对扩展无法证明相机可用，还要在获准的原生环境中检查材质加载、各路图像和策略输入。

`bench-robodojo` 同时按[源码清单](../../config/runtime-specs/robodojo/image-inputs/sources.lock.json)内的
`editable_sources` 顺序检查五个 IsaacLab 项目和 cuRobo。报告的 `workspace.projects` 分开列出构建依赖
和运行依赖与外部锁的冲突。源码检查成功只说明选定的文件可以还原。核对这两类冲突后，还要在目标解释器
内验证实际分发版本与安装位置。特别是 `nvidia-curobo` 的版本由 setuptools-scm 计算，
须保留同样的浅克隆边界和工具版本。RoboTwin 另有一份不同提交的 cuRobo，不可互换。

**缺件恢复。** 仅在需补录已登记的源码时，使用容量守卫在构件库盘预留空间，
将 `--scratch-root` 换成 `--recover-from` 并传入已有本地 Git 检出目录的父目录。
仅支持 `bench-robodojo`、`bench-robocasa`、`bench-robotwin` 三个角色。
工具复核原包及固定提交树，从 Git 对象补录独立包，跳过工作区内容，不访问远端。
成功新增会返回 `extension`。下一角色使用这个新批次的目录和独立摘要，逐级检查父摘要及原有条目不变。
若遇原包损坏、仓库或子模块不符，先停止这批入库。最后在无本机检出目录的工作区重跑默认检查。
成功仅说明源码可还原。[本站核验范围](../validation/local-workstation-audit-20261220.md#六个角色的源码还原)另列缺失的运行条件。

### 生成本地软件回归回执

没有工程虚拟环境时，优先在准备好本地 Docker 基础镜像的 Linux 构建机运行[断网回归](../../scripts/dev/offline_regression.py)。
用系统 Python 3.10+ 从干净的目标提交启动。构件目录链需覆盖本地、PostgreSQL 和对象存储三份开发锁及测试系统包。
Panda 使用 Menagerie 固定提交的 `franka_emika_panda` 子树，ManiSkill 只从锁定 wheel 提取任务校验所需的源码。
有原始 Git 对象的机器可将 Panda 一次性封入测试构件库。先确认对应提交、目录树和子树文件在本地齐全。
只取已锁定的对象。不要把整个工作目录或 Git 配置装入镜像。使用当前测试链的末端目录和摘要作为父批次。

```bash
python3 -B -S -m scripts.dev.ingest_image_materials --commit "$MAIN_COMMIT" \
  --role software-regression --material-catalog "$TEST_PARENT" --catalog-sha256 "$TEST_PARENT_SHA256" \
  --panda-repository "$MENAGERIE_GIT" --min-free-bytes "$STORE_RESERVE"
```

只追加一次，保存返回的批次和目录摘要，更新测试目录链。使用[构件转存](kubernetes-execution.md#从已封存的构件离线构建)时
在 `--include-regression` 后加 `--panda-from-catalog`。在本节和下文主线回归命令中，
用 `--panda-from-catalog` 替换 `--panda-repository "$MENAGERIE_GIT"`。
两种来源互斥。选用构件模式后，回执绑定包摘要、提交、根树和子树，缺件或读回不一致就停止。
平台源码由选定的 Git 提交提供。镜像仓库补测另用一份历史 Dockerfile，可在转存时随测试构件携带。
断网全量回归还需要同一构件目录里的 RoboCasa 分支重包、原始来源回执和 RoboTwin 评测源码包。
构建前分别核对协议与源码摘要，将两个参考程序和必需的 OpenPI 客户端文件只读挂给测试容器。
缺件或协议冲突会中止回归。用例以模拟环境检查参考程序的控制流程，原生仿真和模型前向仍需另验。
测试工具缺包时，在已核对的构建目录链末端单独追加一批。输入目录只放官方发行文件。
`software-regression` 是测试工具材料的选择器，不增加业务镜像或常驻服务。命令只接受该提交的 CPython 3.10
锁及 Bookworm 锁中的文件。多个锁涉及同一包时取共同允许的摘要。禁止和业务角色混用或替换旧包。
按返回的批次和目录摘要更新本机测试用目录链，保留原有构建目录链。

```bash
python3 -B -S -m scripts.dev.ingest_image_materials --commit "$MAIN_COMMIT" \
  --role software-regression --material-catalog "$PARENT_CATALOG" --catalog-sha256 "$PARENT_SHA256" \
  --incoming "$TEST_RELEASES" --min-free-bytes "$STORE_RESERVE"
```

为本轮指定新的私有输出目录，按站点预算设置各字节上限。

```bash
python3 -B -S -m scripts.dev.offline_regression \
  --commit "$MAIN_COMMIT" --inputs "$INPUTS" "$INPUTS_SHA256" \
  --catalog-chain "$CHAIN" "$CHAIN_SHA256" \
  --panda-repository "$MENAGERIE_GIT" --maniskill-wheel "$MANISKILL_WHEEL" \
  --output "$RUN_DIR" --reserve-bytes "$FREE_MIN" --peak-bytes "$TEST_PEAK" \
  --cache-limit-bytes "$CACHE_MAX"
```

建议软件回归追加 `--include-tools`，按[工具锁](../../scripts/dev/regression-tools-amd64.lock.json)从本地
Helm 归档和已登记的 Node、Nginx 基础镜像选取固定文件。归档取自构件库 `blobs/sha256`，基础镜像取自
`inputs.json` 的 `known_bases`。校验所用层、解压摘要及成员后，只读挂载到测试容器，额外预留 1 GiB 暂存。
Helm 使用隔离配置离线渲染，Nginx 仅监听测试套接字，Node 检查离线安装脚本。缺件时停止，不回退到宿主命令。
该选项和 `--services-only` 分开执行。基础测试镜像的 Bookworm 包锁已包含 xz 和 zstd，按上述流程补入目录链。

测试镜像只含工具链，构建步骤禁网，基础镜像从已核对的本地别名解析。
容器用调用者的非特权身份，挂载只读的[单提交检出](../../scripts/dev/regression_source.py)和[固定测试素材](../../scripts/dev/regression_fixtures.py)，
使用独立临时文件系统与回环网络，不挂载 Docker 套接字、原仓库或实例目录。默认 8 核、16 GiB、5400 秒。
仅在镜像标识和本轮标签仍匹配、无其他标签和容器使用时回收。失败时先看私有日志，若遗留标签按
`build.json` 和本机镜像身份核对，不批量清理。
仅在命令成功、生成 `runner.json` 且测试前后镜像清单一致时使用其标准输出的 `receipt` 和 `receipt_sha256`。
其中 `receipt` 位于 `$RUN_DIR/results/suite/regression.json`。跳过项另验，专用服务与站点验收均独立记录。

复测工作台的资源操作时，换用新的私有输出目录，把 `--include-tools` 换成 `--native-only mesa`。
[原生补测入口](../../scripts/dev/regression_native.py)在无显卡设备的容器中使用 Mesa EGL 和已锁定的 Panda 资产。
运行 `tests/resources` 的 native 组，逐项核对基准场景、起始状态、键盘控制、任务、回放和场景组合。
8 个指定用例须全部出现，跳过、重复、失败或报告不符均停止。结果位于 `native-checks.json` 与
`results/native/`。不生成通用回归凭据，也不授予 NVIDIA 渲染或站点资格。

核对固定源码、任务清单和参考观测时，仍使用同一断网回归命令及全新输出目录，将 `--include-tools` 换为以下参数。

```bash
--native-only sources --source-fixtures "$BUILD_CATALOG" "$BUILD_CATALOG_SHA256" "$LIBERO_TASK_ROOT" "$OBSERVATION_NPZ"
```

`BUILD_CATALOG` 取包含所需六份 Git 包的构建目录清单。单独的软件测试构件库可能缺这些包。
`LIBERO_TASK_ROOT` 含 `bddl_files` 和 `init_files`，`OBSERVATION_NPZ` 指向 `libero10-task0-init0.npz`。
[材料准备程序](../../scripts/dev/regression_source_fixtures.py)按提交核对 130 对文件、观测、上游代码和子模块，
仅将选中的输入放进临时只读检出。七项检查必须全过，结果同样只写为补测回执。此步骤无需运行原生模拟器。

要让补测脱离本机运行目录，可先用[源码样本转存工具](../../scripts/dev/transfer_source_fixtures.py)预览。
需要 Git、系统 Python 和独立临时空间。预览会准备一次完整临时检出，核对六份 Git 包、任务文件和观测。
记录 `selection_sha256`，另存接收时需要的 `selection.material_catalog` 相对路径和原清单摘要。

```bash
samples=(python3 -B -S -m scripts.dev.transfer_source_fixtures --commit "$COMMIT"
  --material-catalog "$BUILD_CATALOG" --catalog-sha256 "$BUILD_CATALOG_SHA256"
  --libero "$LIBERO_TASK_ROOT" --fixture "$OBSERVATION_NPZ")
"${samples[@]}"
"${samples[@]}" --selection-sha256 "$SAMPLES_SHA256" \
  --destination "$NEW_SAMPLES" --min-free-bytes "$RESERVE_BYTES"
```

目标须为仓库和输入外的新目录。接收时核对 `$NEW_SAMPLES/materials/transfer.json` 与预览摘要。
从该 `materials/` 目录选取上述相对路径下的清单、`libero/` 及 `libero10-task0-init0.npz`，
连同原清单摘要传给 `--source-fixtures`。原清单可列出其他对象，转存仅复制本组实际使用的材料。
仅供私有测试，保存和分发须遵守源材料的使用条件。

单独补验证数据库、版本桶或镜像仓库时，给断网回归命令换一个全新输出目录，再加一个选项。

| 选项 | 临时环境和检查 |
| --- | --- |
| `--services-only persistence` | PostgreSQL 16.16 的私有 Unix 套接字与 SeaweedFS 4.53 的回环端点。在空库和版本桶写入探针，重启两个进程后读回数据库标记、同一键的两版字节和不存在键的 404。随后运行存储用例，复核原始字节和临时库回收 |
| `--services-only registry` | Distribution 3.1.4 的本地回环测试，使用合成镜像核对版本轮换、跨库读回和回退 |
| `--services-only all` | 在同一临时容器内依次完成以上两组，先验证仓库 |

持久化补测把本轮随机标识写入空库和专属对象键。在两个服务都停止前将标识、数据库启动时间、
两版对象的版本号、长度和内容摘要写入临时回执。重启后由新的只读进程按预先固定的回执摘要复核。
数据库启动时间必须前进，两个版本及最新版本逐一读回。常规存储测试结束后再次核对，再交给断源恢复测试。
`restart.json` 保留回执摘要、前后启动时间和检查结果。连接文件和含原始版本号的回执只存在于容器内。
这项检查只证明临时进程重启后的读回，集群持久卷仍需在试点更换 Pod 后另验。

[独立服务锁](../../scripts/dev/regression-services-amd64.lock.json)固定两个上游 OCI 索引、对应 linux/amd64 单平台归档和 Distribution 发行归档。按锁将所需原件放入同一构件库的
`blobs/sha256/<摘要前两位>/<完整摘要>`。构建机只复制和核对选中的归档与索引。
仓库补测先从平台 Git 库读取 `oidc-recovery.recipeRevision` 对应的 Dockerfile。
转存时加 `--include-regression --include-services registry` 或选择 `all`，单文件随包进入
`regression/recipes/<recipeRevision>/<dockerfile>`。仅在缺少历史提交或文件对象时使用这份副本。
两个来源都要核对目录登记的路径和 SHA-256，文件上限 1 MiB。已知提交内路径不符、内容不符或两处均缺件时停止。
容器只接收文件和单提交检出。该文件仅用于测试，不能补足正式发布对 Git 历史的要求。
容器在临时内存盘中提取指定文件，复核内容后再执行。临时回归镜像按调用者非零 UID/GID 复用或补齐镜像内账户，数据库沿用本地 peer 认证。宿主账户不变。
单次最多 8 核、16 GiB 内存，默认其中 10 GiB 分配给临时文件系统上限。连接文件和服务数据随容器退出销毁。
保留私有目录中的 `inputs.json`、`results/services/`、`service-checks.json` 与标准输出的 `service_checks_sha256`。
持久化补测还会停掉临时对象进程，复制已静止的临时目录，在独立端口启动原件与副本。
用同键异值验证两处写入相互独立，再由备份命令逐项复核原版本。关停源端后只用副本恢复，
从空缓存检查历史导出的分段和全文、旧任务回读与新请求受理。补测回执中
`groups.recovery.independent_revisions` 记录双端核对的修订数。两处目录在同一临时文件系统，
不能证明硬盘失效时的恢复能力。缺材料、用例跳过、重启读回异常或镜像清理失败均不签发补测结果。
补测不会生成通用软件回归凭据，无法核实站点网络、持久卷可靠性、节点重启恢复或正式发布资格。

**按用例核对覆盖。** 在撤回本机普通镜像前，分别对 `worker-lerobot-export`、`bench-libero`、`gen-maniskill`
运行[角色补测](../../scripts/dev/regression_roles.py)。三组分别核对导出与读回、并行评测指标、官方动作封装。
每次只选一个角色，传入同一提交的材料暂存回执和仍可检查的本机构建回执。测试工具在另一构件库时加上
`--test-inputs "$TEST_INPUTS" "$INPUTS_SHA256" --test-catalog-chain "$TEST_CHAIN" "$TEST_CHAIN_SHA256"`。

```bash
python3 -B -S -m scripts.dev.regression_roles --commit "$MAIN_COMMIT" --role "$ROLE" \
  --inputs "$INPUTS" "$INPUTS_SHA256" --catalog-chain "$CHAIN" "$CHAIN_SHA256" \
  --staged "$STAGED" "$STAGED_SHA256" --existing "$LOCAL_RECEIPT" "$LOCAL_RECEIPT_SHA256" \
  --output "$ROLE_RUN_DIR"
```

以独立保存的摘要读回七份回执。下列路径都指向绝对文件名，各次运行的目录和测试报告需完整保留。

```bash
python3 -B -S -m scripts.dev.regression_coverage --commit "$MAIN_COMMIT" \
  --runner "$RUNNER" "$RUNNER_SHA256" --checks "$SERVICES_ALL" "$SERVICES_ALL_SHA256" \
  --checks "$MESA" "$MESA_SHA256" --checks "$SOURCES" "$SOURCES_SHA256" \
  --checks "$EXPORT_CHECKS" "$EXPORT_SHA256" --checks "$LIBERO_CHECKS" "$LIBERO_SHA256" \
  --checks "$MANISKILL_CHECKS" "$MANISKILL_SHA256"
```

[汇总器](../../scripts/dev/regression_coverage.py)接收一份 `runner.json`、一份 `service-checks.json`、
两份 `native-checks.json` 和三份 `role-checks.json`。它按收集到的用例标识去重、检查缺项，避免直接相加掩盖跳过项。
退出码 0 表示该提交的本轮收集范围已覆盖，1 表示仍缺用例或分组，2 表示证据不合格。
集群调度、模型前向、正式数据库迁移和发布回退另行验收。

已有开发环境时也可直接用已核验的开发解释器在干净工作树运行，输出路径取仓库外尚不存在的私有目录。
测试使用独立临时数据根。与 CI 软件任务相同，设置已固定的 Panda 素材路径。

```bash
export SIM_PLATFORM_TEST_PANDA_ASSETS="$PWD/.runtimes/assets/mujoco-menagerie-b0655057a9df/franka_emika_panda"
.venv/bin/python -B scripts/dev/local_regression.py --commit "$MAIN_COMMIT" --output "$CHECK_DIR"
```

[入口](../../scripts/dev/local_regression.py)分别在测试前后核对完整提交和工作树。
固定运行 `tests` 中排除 `native`、`gpu`、`egl` 标记后的套件。保留通过与跳过数，
不继承数据库和对象存储连接配置。Chart 测试使用空 kubeconfig、临时插件与配置目录和空的内存发布记录。单独验证[专用环境](local-development.md#软件检查)、前端和原生任务。
分离工作树时可显式传 `SIM_PLATFORM_TEST_MANISKILL_RUNTIME_ROOT` 指向带固定源码的工程根。
Nginx 测试可通过 `SIM_PLATFORM_TEST_NGINX` 选择本地程序，或通过 `SIM_PLATFORM_TEST_NGINX_IMAGE`
选择已存在的完整镜像配置 ID。镜像方式使用临时 Docker 客户端目录，只接受默认本地套接字或显式的
`DOCKER_HOST=unix:///…`，不沿用已保存的远端上下文，不拉取镜像。
进程失败、无通过项、JUnit 结果不一致或源码变化时，不产生成功回执。
保留 `regression.json`、`pytest.xml` 和 `pytest.log` 在本机，日志可能含本地路径或测试内容。
从受信任运行器单独取得 `receipt_sha256`。哈希可检查内容是否变化，无法证明回执来源。

### 从一次主线通知自动完成离线回归和构建

[受控入口](../../scripts/dev/verified_main_event.py)供本地运行器逐次调用，只接受已核对的本地 `main`
完整提交号。站点已有验收账本后再接入。先用下面的第一条命令看决策，第二条才会执行。

没有上游提交号时，可将示例中 `--expect-main "$MAIN_COMMIT"` 换成 `--from-local-main`。
此选项只采样本次调用开始时已检出的干净本地 `main`，不拉取远端、不切换分支。回归后和返回前复核同一提交与工作区。
两次调用可能读到不同提交。要精确执行预览的版本或从 `--resume` 继续，须用原提交号和 `--expect-main`。
该入口一次只处理一个事件，依靠受信任的本地调用方触发，不会安装后台监听器。

`TEST_ROOT` 是仓库、构件库和站点之外的自有私有目录。测试记录须由本机受信任运行器保管。
业务构建和测试分别固定目录链，两者使用同一份基础输入清单。
下例默认共用构件库，必须指定 `--test-catalog-chain`。测试原件放在独立库时，给第二条命令追加
`--test-inputs "$TEST_INPUTS" "$INPUTS_SHA256"`。测试库清单须与构建库逐字节相同，
测试扩展批次从测试库读取。若这个独立库只使用基础目录，可省去测试链参数。
ManiSkill 仍指向已锁定的 wheel，Panda 可用 `--panda-from-catalog` 替换本地源码库参数。
回读时核对测试清单摘要、相对目录路径与完整目录链。业务镜像始终只用构建库的批次。

```bash
source_event=(--expect-main "$MAIN_COMMIT" --state "$SITE/releases.json"
              --inputs "$INPUTS" "$INPUTS_SHA256" --catalog-chain "$CHAIN" "$CHAIN_SHA256"
              --python-image "$PYTHON_IMAGE" --node-image "$NODE_IMAGE" --web-image "$WEB_IMAGE"
              --export-python-image "$EXPORT_PYTHON_IMAGE")
python3 -B -S -m scripts.dev.verified_main_event "${source_event[@]}"
python3 -B -S -m scripts.dev.verified_main_event "${source_event[@]}" --build \
  --limits "$LIMITS" "$LIMITS_SHA256" --peaks "$PEAKS" "$PEAKS_SHA256" \
  --scratch-directory "$SCRATCH" --scratch-free-bytes "$RESERVE" \
  --include-tools --test-root "$TEST_ROOT" --test-catalog-chain "$TEST_CHAIN" "$TEST_CHAIN_SHA256" \
  --panda-repository "$MENAGERIE_GIT" --maniskill-wheel "$MANISKILL_WHEEL" \
  --test-peak-bytes "$TEST_PEAK" --test-cache-limit-bytes "$TEST_CACHE_MAX"
```

主线变化、账本待处理、上一轮准备回执尚未收尾或站点暂停时停止。`noop`、`hold` 和 `deployment-review` 均不启动测试镜像。
对需要构建的主线，在隔离回归、工具镜像回收及本机清单复核完成后再核对同一事件号，随后只构建被选中的角色。
建议如上追加 `--include-tools`，从构件库只读提供锁定的 Helm、Node 和 Nginx，补测 Chart、前端运行时和代理。
同一源码和测试材料复用已完成的回归，仍核对完成记录、原始回执、日志、JUnit 和实际镜像。
工具锁、解包文件及 Nginx 启动脚本的摘要都参与复用判定。未带此参数的回归保留独立目录。
一个事件被认领后，重试时须保持原测试选项。此入口不会启动数据库、版本桶或私库，按实际结果另报跳过项。
不完整目录保留待查，不会自动重启测试或重新认领失败的构建。
换用 `--cache-only "$CACHE_LIMIT"` 可仅验证构建缓存，不能与 `--build` 并用。
入口不会安装监听器，也不会上传、改站点或部署。调用时不要让外部 PR 代码控制本机运行器。

### 主线构建后自动封存并生成计划

已有正式账本、站点读回和逐角色验收命令时，两个主线入口的 `--build` 都可以追加下列参数。
先按[本地封存](#从离线构建生成发布计划)准备独立目录与容量预算，核实站点、当前 values 和
同修订 `observed-rN.json` 的摘要。仅更新镜像的批次适用。首次空站用首批构建流程。

```bash
prepare=(--prepare-release "$CANDIDATES" --store-limits "$STORE_LIMITS" "$STORE_LIMITS_SHA256"
         --max-tar-bytes "$LIMIT_BYTES" --store-min-free-bytes "$RESERVE_BYTES"
         --site "$SITE_FILE" "$SITE_SHA256" --accepted-values "$ACCEPTED_VALUES" "$VALUES_SHA256"
         --observed-sha256 "$OBSERVED_SHA256")
```

将 `"${prepare[@]}"` 加到[带离线回归的命令](#从一次主线通知自动完成离线回归和构建)末尾。
构建成功后、封存前会核对候选库的明确拉取地址、`qualificationNamespace` 和各角色的验收命令。
验收使用独立命名空间，避开控制面、`workloadNamespace`、集群任务命名空间及系统保留空间。
这些检查通过后再核对整批新增布局的下限，按角色顺序导出，逐次在锁内核对实际字节。
如目标配置不完整，修正并重算文件摘要，可重用已验证的同一批构建。
所有候选都要通过压缩层、解压后摘要、原标签和原构建回执检查，共享层在本次读回中只解压一次。
返回成功时，同时核对 `decision`、`main_completion` 和 `prepared_release.plan_sha256`。
`work/release/<角色>.json` 保存封存回执，`work/release/plan-rN.json` 保存下一版计划，
其中 `work` 为原事件返回的工作目录，`rN` 是 `prepared_release.revision`。

封存中断后保留已核验的构建。修复故障后原样重发通知，工具复查已留存的镜像和封存回执，
只导出缺回执的角色。目录损坏、旧输出冲突或现场基线变化时停止，不覆盖原件。
计划可交给[站点更新](#从站点批次生成更新计划)。仍需逐角色资格、现场读回和确认，
此处不会启动 Job、写远程仓库、切换应用或清除本地镜像。

### 处理一次已验证的主线变更

首个已验站点版本建立后，受控的本机运行器可将主线完整提交号与[回归回执](#生成本地软件回归回执)的摘要交给
[单次入口](../../scripts/dev/local_main_event.py)。命令默认只读，始终重新检查主线和本站。

```bash
event=(--expect-main "$MAIN_COMMIT" --state "$SITE/releases.json"
       --regression "$CHECK_DIR/regression.json" "$CHECK_SHA256"
       --inputs "$INPUTS" "$INPUTS_SHA256"
       --python-image "$PYTHON_IMAGE" --node-image "$NODE_IMAGE" --web-image "$WEB_IMAGE"
       --export-python-image "$EXPORT_PYTHON_IMAGE")
python3 -B scripts/dev/local_main_event.py "${event[@]}"
```

沿用[交接](#核对本地主线事件)时的目录链参数。新提交到达时，旧事件失效。
仅对仍是主线且已完成回归的最新提交重新比较当前账本。撤销了中间改动时可直接得到 `noop`。
站点配置变化或缺少构件时先处理 `deployment-review` 或 `hold`。这些决定均不执行构建。

**Chart 和镜像可以来自不同提交。** 镜像继续逐角色比较。单个 Helm 发布的站点在已确认的
`observed-<revision>.json` 内留有 `appliedChart` 时，交接程序用这次实际提交给 Helm 的
`config/kubernetes/chart/` 与本次主线比较。已确认的 Chart 不重复报变更，恢复到旧版也会提示复核。
其他配置路径、材料缺口和角色限制继续生效。交接事件绑定完整读回文件的摘要，发布计划也须引用它。

主线计划已固定 Chart。需要更新 Chart 时，先单独检查新模板和站点参数。现有的人工 `promote` 流程
可在单发布站点追加 `--reviewed-chart MAIN_COMMIT CHART_SHA256`。在启用 `pipefail` 的 Bash 中用
`git --no-replace-objects ls-tree -r -z "$MAIN_COMMIT:config/kubernetes/chart" | sha256sum` 独立计算树清单摘要，
确认命令成功，且该提交仍是本地主线。参数只选择经过核对的快照，仍需完成原有材料、资格及发布审批。
只有本次进程实际完成升级且站点读回匹配才记录。此证据标识提交给 Helm 的输入与绑定结果，
无法证明之后没有线下修改。仅准备、事后补做确认、多 Helm 发布和缺少记录的历史站点沿用原有保守比较。
回退、撤回后的暂停流程保持不变。带标记的读回与站点、账本、提交或摘要不符时暂停，不猜测版本。

单发布站点的[指定修订回退](https://github.com/helm/helm/blob/v4.3.3/pkg/action/rollback.go#L156-L193)
会使用目标修订的 Chart 和配置。目标存在已核实的 Chart 记录时，回退日志绑定该读回文件的完整摘要。
本进程完成回退并核对新修订的配置、镜像及就绪状态后，按目标的提交和 Chart 摘要生成绑定新修订的证明。
即使目标只有单独 `confirm` 留下的 `deliveryQualifications`，回退日志也会固定完整读回摘要。
回退或撤回进入新修订时，原验收修订、计划摘要、Job 和 Pod 身份原样保留。回退重试须核对目标读回摘要。
回退或撤回在提交账本后中断，恢复时还会比对新旧修订的资格记录。应有的摘要缺失或记录不符时保留待办。
若仅有资格记录、已回退但丢失执行响应，或目标仍待复核，则新读回保留 `rollbackChartReview`，不补签。
`withdraw` 时若 Helm 已在新修订恢复原值，原修订的 Chart 确认或待复核记录也会转为待复核。
撤回期间原记录变化时保留待办，恢复到原修订时保留原记录。
恢复更新后的交接会把 Chart 目录列为待复核，即使镜像来源与主线配置完全相同也要人工核对。
通过既有的单发布 `--reviewed-chart` 流程确认新修订后再按实际快照比较。

需要验证本次变更的 Dockerfile 时，可选择只写缓存。采用[本机限额](#限制本机候选镜像)和相同的离线基础镜像。
`TOTAL_CACHE_BYTES` 限制当前构建器的总缓存，`PEAKS` 为命中角色各自的预计峰值字节数。

```bash
python3 -B scripts/dev/local_main_event.py "${event[@]}" --cache-only "$TOTAL_CACHE_BYTES" \
  --limits "$LIMITS" "$LIMITS_SHA256" --peaks "$PEAKS" "$PEAKS_SHA256" \
  --scratch-directory "$SCRATCH" --scratch-free-bytes "$SCRATCH_RESERVE"
```

此模式要求同样的回归证据、站点账本和完整角色选择，不能与 `--existing` 或 `--build` 混用。
从暂存前到最后一个目标完成，持有本机构建锁，检查构建器和全部镜像绑定，逐项核对缓存与可用空间。
标签和配置数已达上限时仍可验证，超限或峰值无法容纳时暂停。临时交接文件在正常退出时释放。
`sim-platform-main-cache-check.v1` 的 `cache_batch.checked` 列出已检查角色，整批成功看顶层 `decision=cache-only`。
每次调用都会重新核对当前输入，不认领正式事件，不产生镜像或发布回执。重复调用可命中构建缓存。

生成本机候选镜像时显式加 `--build`。
`PEAKS` 仍须为覆盖所有命中角色的正整数字节数 JSON 对象。按需逐项加 `--existing FILE SHA256`
复核同一输入已保留的普通构建回执。未提供所需回执或容量不足时不会覆盖已有标签。

```bash
python3 -B scripts/dev/local_main_event.py "${event[@]}" --build \
  --limits "$LIMITS" "$LIMITS_SHA256" --peaks "$PEAKS" "$PEAKS_SHA256" \
  --scratch-directory "$SCRATCH" --scratch-free-bytes "$SCRATCH_FREE_BYTES"
```

- 新事件先取得构建锁和暂存目录锁，再认领请求。锁忙时没有新增认领，可稍后重送。
  认领前检查标签、配置、逻辑总量和工作空间。暂存按角色串行进行。每个角色的原件按内容摘要去重，
  取总字节数与申报峰值中的较大值，再取所有角色中的最大值。复用现有镜像也要纳入暂存预算。
  此时只查文件元数据，展开后的额外空间仍需计入申报峰值。
  若本批新产物与指定复用的镜像本身能放下，只因当前库存占位或空间不足而暂停，会返回
  `hold` 和 `claimed=false`。按退役回执释放无引用的候选后，可重送原通知。入口不会自行删镜像。
  批次本身超限、已认领或已开始暂存时，不按此规则重新认领。
  每次展开前复查原件总量和该角色申报峰值中的较大值。暂存和实际构建子进程均继承本机构建锁。
- 在站点 `main-events/<event_id>` 下写入独占的请求、交接、暂存索引和最终结果。站点锁只用于认领和收尾。
  同一事件即使改用另一暂存根也不能再次认领。不同主机或不同文件系统上的副本没有共享此锁。
- 暂存根 `main-<event_id>` 下有 `materials.json`、`staged/`、`built/` 和 `batch.json`。
  原件和目标选取、整批预算、现有标签与实际增长都要通过原检查。重复通知核对原回执和实际标签，不能新增镜像。
- 只读预览始终给出所传完整构件链的事件。构建时先找本站的同一事件。若没有，按本次给出的追加顺序，
  从长到短查找同一主线、站点、账本、基础镜像和角色选择下的既有事件。只有已核对的连续前缀可供复用。
  逐个比较锁定依赖和选中的文件，新增可用 wheel 文件名也视为变更。命中时复核原请求、暂存、回执和实际标签，
  并再次检查完整输入链。结果中 `requested_event_id` 对应此次预览，`event_id` 和 `selected_catalog_chain`
  对应实际复用的原交接。后续生成更新计划要传原前缀的文件及摘要，不能用新清单替换旧批次的原件记录。
  请求、交接和批次回执在同目录的临时文件写完并同步后才以正式文件名出现。已存在的回执不会被覆盖。
  完整批次核验通过后，构建器在释放构建锁前写入 `verified-batch.json`。若此后收尾中断，可重送完全相同的通知。
  入口会重新核对原请求、回归、批次、实际标签、主线与站点账本。全部匹配才会在站点锁内补齐原 `result.json`，
  返回 `reuse` 和 `main_completion`。检查点本身不能用于交付。
  若原请求以 `--existing` 覆盖全部角色，已写入暂存索引，且没有未决的失败记录，
  重送同一请求可以只读核对标签、配置和回执，再补齐结果。此路径不启动构建，也不依赖新角色检查点。
  其他未核验的中断批次仍返回 `in-progress-or-interrupted`，不会自动重建。
- 批次仍在构建时，两个主线入口每完成一个新角色都会在标准错误输出 `batch_progress` 路径和 `sha256`。
  独立保存最新一对值。若批次中断且尚无 `verified-batch.json` 和 `result.json`，确认原进程已退出后，
  在原来的 `--build` 命令后追加 `--resume "$LAST_PROGRESS" "$LAST_PROGRESS_SHA256"`。
  提交、站点、原构件链、回归、预算、暂存根和原有 `--existing` 必须保持一致。不要自行追加中途生成的回执。
  入口按[整批构建](#先核对整批构建)规则复查进度、标签和资源，只在独立的 `resume-*/` 目录续建剩余角色。
  如果再次中断，保留所有尝试目录和暂存根下的续建索引，使用最新一对值。没有可核实的进度、原标签丢失、
  失败意向对应的标签已加载或已有最终 `hold` 时，停止并核查现场。
  若已写完 `batch.json`，仅接受覆盖全部新角色的最后一份进度。入口只读复核原批次、回执、标签和配置 ID，
  成功后补写事件核验记录及最终结果，返回 `reuse`。不会改写原批次或启动构建。
  续建成功后，原先通过 `--existing` 提供的回执仍取原路径，其余普通回执在 `work/resumed/` 汇集，
  原目录里的中断记录保留。再次投递和封存时去掉 `--resume`，按通常方式核对 `main_completion`。
- `built` 或 `reuse` 只表示本地结果。可[同时生成计划](#主线构建后自动封存并生成计划)，再按[站点批次](#从站点批次生成更新计划)补齐资格和发布证据。
  本入口没有启用监听器、发布镜像或更新运行中的工作负载。站点回退后仍需显式恢复并重算事件。

本地主线入口只有在 `decision` 为 `built` 或 `reuse` 时才给出 `main_completion`。
自动流程须同时检查退出码、决定以及该数组的三项。第一项为原 `result.json` 的 SHA-256，后两项为
私有回归回执的绝对路径和 SHA-256。仅在本地传递，避免把路径写入公开日志。
预览和缓存检查也可能退出 0，不能用来生成站点更新计划。
重复通知复用的是原事件和原回归。若更长的目录链只新增无关材料，传入实际复用的前缀和原交接。

### 核对本地主线事件

首个站点版本验收后，给交接检查传入本地受控事件的完整提交号、站点绝对路径、已核对的材料索引和基础镜像摘要。在工程外选一个全新私有输出路径。两次检查之间不改参数。

```bash
args=(--expect-main "$MAIN_COMMIT" --state "$SITE/releases.json"
      --inputs "$INPUTS" --inputs-sha256 "$INPUTS_SHA256"
      --python-image "$PYTHON_IMAGE" --node-image "$NODE_IMAGE" --web-image "$WEB_IMAGE")
(set -C && python3 scripts/dev/image_handoff.py "${args[@]}" > "$HANDOFF")
python3 scripts/dev/image_handoff.py "${args[@]}" --verify "$HANDOFF"
```

按角色补充 `--export-python-image`，沿用[预检的目录链参数](#限制本机候选镜像)。只检查 `refs/heads/main` 和全部在用自研角色。主线、站点、账本字节、材料索引及选择结果共同决定 `event_id`，供同一站点合并重复事件。已经存在 `pending.json`、主线移动或旧结果不符时，停止并重新对账。每次交接都要在使用前重算。

退出 0 时仍须区分 `noop` 和 `build`。退出 1 的 `hold` 需先解决 `blocked`，`deployment-review` 要核对站点配置，即使 `rebuild` 有内容也须先复核。退出 2 表示检查条件无效。这里只查索引和基础镜像元数据，不能替代载荷校验、磁盘守卫、集群现状和发布锁。不写站点，不启动构建、监听器或发布。首次部署和人工回退另走原流程。

站点发布命令对同一状态目录加排他锁，直到本轮操作结束。这个锁只协调使用同一文件系统目录的新版工具。
回退或撤回时，`delivery.json` 记录暂停原因。保留该文件并随发布账本备份。即使本地 main 未变，
也不能把刚撤回的版本自动送回站点。此时仍可对账、完成已准备的发布、撤回或手动回退。

只有确认线上镜像、配置和版本与已验账本一致、无待处理日志，且准备重新评估当前本地主线时，
才用复核过的 `releases.json` 和 `delivery.json` 原始文件摘要显式恢复。

```bash
python3 scripts/dev/manage_release_images.py resume-updates --site "$SITE_CONFIG" \
  --from "$ACCEPTED_REVISION" --expect-main "$MAIN_COMMIT" \
  --state-sha256 "$STATE_SHA256" --paused-sha256 "$PAUSE_SHA256"
```

恢复命令只更新本地暂停记录。新事件使用新的 `delivery_epoch`，旧交接和批次不能重放。
重新生成事件，已核验的普通镜像可按实际输入复用。换站点或还原到不同目录时先核对站点身份。

原生构建回执按其源码提交核对系统锁、解释器、导入清单、运行时绑定和可编辑安装目录。
共用编译器锁与二进制检查工具变化时，复核 LIBERO、RoboTwin、RoboDojo 两侧和两套复用同一 evdev 成品的 OpenPI 策略。已锁 wheel 仍按原始摘要匹配，重新编译和换锁另行验证。
跨过 Octo 和 OpenPI 构建片段退役的提交时，两个已知片段的删除只触发相关策略镜像。片段重新出现、内容变化或其他未知站点文件变化仍触发配置复核。
MimicGen 兼容性清单和两份包锁按新旧配方选择使用者。构建源码包的公共工具变化还需重验 LIBERO CPU 回放。
安装与协议目录的 README、本机安装编排入口 `scripts/setup/reproduce.py` 不触发镜像重建。
单独修改 `scripts/setup/bootstrap_tools.py` 时，当前 22 个角色只需重建 `policy-groot`。
原生镜像的 GR00T 阶段运行[依赖检查程序](../../config/runtime-specs/policy-groot17/prepare_environment.py)，加载时会导入此模块。
主机安装与回归夹具仍须复测。未识别的配方保留复核要求，其他未分类的安装脚本仍按共享输入处理。
分离部署中由应用工厂装配的导入回执、采集控制、计划检查、验收登记和生成发布模块只触发控制面。
资源回收的 `gc.py`、`gc_api.py`、`object_cache.py` 同样只触发控制面。资源检查入口及未归类的新模块继续作为共享输入。
判断依据是执行时的依赖，工作镜像仍可能包含未使用的副本。若工作进程新增了对这些模块的依赖，
须同步调整变更选择。测试核对工作进程的动态处理器及其传递依赖，生成服务和数据传输处理器仍属于共享输入。
任务定义、共享运行路径脚本、协议文件和无法归属的共享执行输入仍按全部相关 Python 角色复核。
MimicGen 的四棵源码树由登记任务确定。构建和发布共用
[mimicgen-image-compatibility.json](../../config/runtime-specs/robocasa/mimicgen-image-compatibility.json)
的 `source_inventory_sha256`。摘要覆盖 `native.sources` 完整数组，保留组件和 Git 文件顺序，
对象键排序，UTF-8 紧凑 JSON，不带末尾换行。升级源码或选择规则时，先审查四个固定提交、
目标目录和逐文件差异，再一起更新摘要。旧提交缺少该摘要时应重新构建新候选，保留原发布和回退记录。

### 从离线构建生成发布计划

先核对回执类型。经典 Docker 驱动可能只给出镜像配置 ID。遇到这种情况，
构建器输出 `sim-platform-local-image.v1`，保留本地标签和 `local_id`，不填写 `manifest_digest`。
本地配置回执不可传入 `--completed-build`。本机仍保留这些标签和原始证据。有分发清单的普通构建按下方流程封存并登记。同一角色和摘要在保留期间只接受同一份自研构建回执，包含材料、构建标签和配置身份。若追加了无关材料后出现同摘要的新回执，先保留两份记录，按现有登记完成或撤回原计划，核实全部引用与本机清理状态，再重新登记。
该回执可用于本机核验。生成发布计划前需另取得实际分发清单及完整内容摘要。
即使已有测试结果，也不能将配置 ID 填入发布计划。使用 containerd 镜像库存储时，
当元数据另有独立配置摘要，本地 ID 可以与清单摘要相同。

**本地配置 ID 转为分发清单。** 对普通构建，选择独立的空目录或本工具已有的候选库，预先核对挂载与容量。
从本地构建记录取得回执的 SHA-256。工具通过本机 Docker 按 ID 读取导出流，要求能按内容摘要读取配置和未压缩层。
已在 [Moby 27.5.1 的导出格式](https://github.com/moby/moby/blob/v27.5.1/image/tarexport/save.go)上验证。
仅有旧版路径布局或配置、层顺序、非特权用户、提交不符时停止。不会重新打标签或联网。

自动封存时，先在库外准备站点预算 JSON，使用绝对路径和独立核对的文件 SHA-256。
文件仅含四个非负整数，`max_unique_bytes`、`max_layouts` 限制全库对象字节和布局数，
`max_role_unique_bytes`、`max_role_layouts` 分别限制每个角色。每次封存都应传入同一份已确认预算。
原有手工命令可省略 `--limits`，此时仅检查单次导出、盘上余量与库结构，不限制累计增长。

```bash
python3 -B scripts/dev/check_candidate_store.py --store "$CANDIDATES" \
  --inventory --limits "$STORE_LIMITS" "$STORE_LIMITS_SHA256"

python3 -B scripts/dev/check_candidate_store.py --store "$CANDIDATES" \
  --inventory --limits "$STORE_LIMITS" "$STORE_LIMITS_SHA256" \
  --batch "$BATCH" "$BATCH_SHA256" --build-limits "$LIMITS" "$LIMITS_SHA256"

python3 scripts/dev/local_image_store.py --store "$CANDIDATES" \
  --receipt "$LOCAL_RECEIPT" --receipt-sha256 "$LOCAL_RECEIPT_SHA256" \
  --limits "$STORE_LIMITS" "$STORE_LIMITS_SHA256" \
  --max-tar-bytes "$LIMIT_BYTES" --min-free-bytes "$RESERVE_BYTES" --output "$BUILD_RECEIPT"

python3 scripts/dev/local_image_store.py --store "$CANDIDATES" \
  --receipt "$BUILD_RECEIPT" --receipt-sha256 "$BUILD_RECEIPT_SHA256" \
  --max-tar-bytes "$LIMIT_BYTES" --verify
```

自动封存前用第二条命令估算整批最少需要的布局数。传入批量构建完成的报告与当时的引擎预算，
同时检查新建和复用的本地镜像。同角色未找到该配置摘要时必增一个布局。全库或任一角色确定超限则退出 1。
`batch.possible_reuse` 只表示同角色有相同配置，清单和压缩层仍需核对，不能据此确认零增量或放行发布。
预估不预留名额，也不预测额外字节，逐次封存仍在写锁内复核。普通构建与缓存测试无需封存名额。

`--inventory` 只读盘点整库，无需回执或 Docker，不复验压缩层内容。配置、清单和压缩层的共享对象在全库只计一次，
每个角色内另行去重。同角色同清单复核通过后增量为零，即使预算已调低也可重复封存。另一角色复用同一清单时新增一个布局，
仍须满足该角色的字节上限。目录、索引和临时文件开销另计。`--max-tar-bytes` 限制单次导出包内成员总大小。
同角色现有布局里没有该配置时，一旦全库或该角色的布局名额已用完，会在 Docker 导出前停止。
可能重复的候选仍完整导出并校验清单和对象。重复封存也需临时空间，候选盘须另留压缩开销和站点余量，
Docker 临时盘单算。

盘点正常退出 0。超预算、存在无完整布局引用的共享对象（`orphan_objects`）或未完成及异常路径（`incomplete`）时退出 1。
无引用对象计入全库字节，存在异常路径时统计可能不全。出现孤立对象或异常路径会阻止封存。工具不修复、不删除旧对象，
也不检查外部引用，处理前须另核对在用版本、回退、恢复点与其他集群。封存对库根目录加独占锁，盘点和回执核验共享读锁。
使用支持 `flock` 和硬链接的本地文件系统，禁止其他工具同时改库。目录忙或参数无效时盘点退出 2。

新布局先在私有目录备齐，最后链接新增对象并原子改名。改名前遇到可捕获的写入错误或键盘中断时，
仅撤销本次创建、仍与两个私有路径同一文件且没有额外引用及状态变化的共享链接。已发布的布局保持可读。
强制终止、掉电、文件被其他进程修改或无法安全撤回时，保留异常项，先按上面的盘点流程处理。

配置保留原始字节。根据有序的[解压层摘要](https://github.com/opencontainers/image-spec/blob/v1.1.1/config.md#diffid)
逐层核对后重新压缩，清单摘要以本次封存的字节为准。每个 `manifests/<角色>/<清单十六进制摘要>` 是独立的
[OCI 目录](https://github.com/opencontainers/image-spec/blob/v1.1.1/image-layout.md)，通过硬链接共享同盘对象。
保管新回执及其摘要，复核时按解压层总量限制读取，不需要 Docker。缓存测试不能转为普通构建回执。
多份候选同时核对时，用[本地封存检查](../../scripts/dev/check_candidate_store.py)对每份回执传入一组
`--receipt FILE SHA256`。下面仅比对登记、提交、清单、配置、层大小及各目录与共享对象的硬链接。

```bash
python3 -B scripts/dev/check_candidate_store.py --store "$CANDIDATES" \
  --receipt "$CONTROL_RECEIPT" "$CONTROL_RECEIPT_SHA256" --receipt "$WEB_RECEIPT" "$WEB_RECEIPT_SHA256"
```

首次验库、恢复前或发现异常时，另加 `--verify-diff-ids "$LIMIT_BYTES"`。在本次读取中每个已确认共享的压缩层只验一次，
每个镜像仍按原层顺序绑定 diff ID，重复层每次都计入该镜像的展开上限。完成后复查回执和链接，后续调用不沿用文件状态缓存。
不指定该参数时不证明层内容完整。

可另加 `--check-docker` 对照本机。普通标签未与**本次提供**的封存记录匹配或身份冲突时退出 1，检查错误退出 2。
仅有归档、缓存对照标签、其他标签或容器引用单列。未在本批找到回执的镜像可能还有其他存档。本检查不导入镜像、不清理，
也不检查其他集群或备份，不能据此认定可删除。

只在获准向站点候选库传输后，为原有的 `stage` 命令显式指定 `--oci-store "$CANDIDATES"`。
本机封存、仓库读回与集群资格分别记录。

### 从封存回执复验本机恢复包

针对一个普通候选，使用[恢复包检查](../../scripts/dev/prepare_candidate_recovery.py)把已封存的压缩层
转换到临时文件，再按原始配置 ID、有序 diff ID 和本机标签逐项读回。限定单个镜像所有层的展开字节总和，
临时目录应在候选库外，预留展开上限的两倍、tar 开销和文件系统保底空间。

```bash
"$PYTHON" -B -m scripts.dev.prepare_candidate_recovery \
  --store "$CANDIDATES" --receipt "$SEALED_RECEIPT" "$SEALED_SHA256" \
  --scratch-directory "$ABSOLUTE_SCRATCH" --max-tar-bytes "$LIMIT_BYTES" --min-free-bytes "$RESERVE_BYTES"
```

默认不保留 tar。需要实际保留时，可加 `--output "$ABSOLUTE_SCRATCH/recovery.tar"`，拒绝覆盖已有文件。
将结果中的 `archive_sha256` 与封存回执一起保存。日常仅保留共享层和回执即可重做同样的转换。
工具不访问 Docker，不修改原索引。恢复至引擎前仍须核对目标、磁盘、标签冲突及使用授权，
实际载入后另验配置、层、容器运行和回退。文件级复验不能单独作为原镜像退役依据。

### 试算本机镜像保留范围

用同一时点的 `local_build_inventory.py` 和带 `--check-docker` 的 `check_candidate_store.py` 输出，
独立固定两份文件的摘要。可传入与构建相同的六项 `--limits` 和多项 `--keep`（完整项目标签、配置 ID 或已封存清单摘要）。

```bash
python3 -B scripts/dev/review_local_image_retention.py \
  --inventory "$INVENTORY" "$INVENTORY_SHA256" --coverage "$COVERAGE" "$COVERAGE_SHA256" \
  --limits "$LIMITS" "$LIMITS_SHA256" --keep "$CURRENT" --keep "$ROLLBACK"
```

保留全部普通候选，不按日期推断新旧。每角色分别记录封存配置数和已核层配置距两份的缺口，两份封存不代表已验收过回滚。
仅对同配置、同提交且匹配普通封存标签的冷热对照组试算减量。别名、容器引用、身份冲突、显式保留等保护条件逐组列出。
带 Docker 核验的覆盖报告还绑定项目镜像对象表的摘要。标签改绑、引用变化或旧报告缺少该摘要时，
保留原有范围，重新盘点后再试算。无 Docker 的离线封存报告仅供与另行指定的库存对照。
当前超限、未封存、冲突、快照过期或保留引用无法解析时退出 1，输入错误退出 2。
默认仅核对两份离线报告。需要估算共享层时，在同一条命令追加 `--inspect-layers`。
它复核本地 Docker 设备、项目对象和全机配置 ID 清单，前后不一致时停止。
只读整机有序文件层摘要和大小，仅读取试算中不再保留项目标签的配置的数值历史。
`simulation.layers` 分开统计按父层链去重的层数和不同的 diff ID 数。
同一层内容放在不同父层下可产生不同的存储链。历史中的零字节记录可能是元数据或空层，
所以用所有相关配置共有的可行取值计算逻辑字节上下界。镜像、构建缓存和存储驱动仍可能共享数据，
`physical_bytes_reclaimable` 保留为空，构建可用空间不增加。

需要核对测试记录时，每份文件追加一组 `--pair-receipt "$FILE" "$SHA256"`。传入库存中的全部冷热回执，
以及有对应测试并与当前库存匹配的普通封存回执。使用独立固定的摘要，保留原始文件。此模式需要本地 Git 中
有对应提交，用提交日期与时间戳复算标签和构建时间基准。逐份核对角色、配置 ID、冷暖标志和完整输入摘要。
普通回执还须匹配封存记录中的文件、配置和分发摘要。缺件、重复、内容变化或提交不可用时退出 2。
旧测试若把配置 ID 记成分发摘要，只按本地身份登记，整对保留。这个核对不替代压缩层与 diff ID 检查。
未提供回执时保留原来的清单试算，`check_receipts_verified` 为假。
所有方式均不查外部集群、恢复点或其他消费者。处理前须核对这些引用，单独确认清理范围。

对准备退役的本地冷热对照组，先在独立磁盘保留能恢复原标签的副本。每组按**两个完整标签**
导出到全新文件，避免只按配置 ID 导出时丢掉标签。可将多组放入一份 Docker save 归档。
在带全套 `--pair-receipt` 的试算命令上，每份归档追加一次
`--check-archive "$ARCHIVE" "$ARCHIVE_SHA256" "$EXPANDED_BYTES"`。最后一项是完整 tar 流的字节上限，
包括元数据和填充。支持工作站 Docker 导出的 OCI 兼容 tar 及用已有 zstd 压缩的 `.tar.zst`。
不自动安装解码器。归档校验只在准备退役或复验恢复点时显式运行，普通构建和状态页不读大文件。

工具在本机核对文件摘要、展开上限、Docker 和 OCI 两套标签映射、配置、构建提交、运行用户、
基础层前缀和有序层摘要。每个配置的冷暖标签须在同一份归档中，不能夹带普通候选。
不执行镜像，不解包到文件系统。仅覆盖部分对照组时返回 1，在 `check_archives.missing_tags`
列出缺口。归档损坏、标签错配、重复或越界返回 2。通过后仍保留旧回执的保护原因和外部引用核对要求，
实际导入和恢复运行另验。压缩副本计入备份盘用量，只有实测的磁盘余量用于下次构建。

要核算下一轮普通构建，传入 `--limits` 后每个角色追加一次 `--reserve-build ROLE PEAK_BYTES`。
例如 `--reserve-build web "$WEB_PEAK" --reserve-build worker-data "$DATA_PEAK"`。每个角色按新增一个标签、
一个配置和完整峰值计算，保留原有普通镜像。只接受正整数峰值，不能重复指定同一角色。
`new_builds.before` 对应当前库存，`after` 只模拟去掉上文候选测试标签的结果。
`individual` 为单独构建的限制，`blockers` 为整批限制，`shortfall` 按各自单位列出缺口数或字节数。
两次都用实测磁盘余量，不从逻辑减量推算空闲字节。当前整批容量不足也会退出 1。
试算不验证真实构建输入、复用、并发、暂存盘或缓存余量。实际构建仍执行[整批检查](#先核对整批构建)。

### 复核本机构建缓存

镜像标签和 BuildKit 缓存分别核算。使用[缓存复核工具](../../scripts/dev/review_build_cache.py)在离线副本中对账。
先保存同一构建器、同一时间段的本机库存、完整的 `buildx du --verbose` 输出（含总计）、
按目标筛选的明细（不含总计）与独立核对过归属的目标文件。每份文件用绝对路径和另存的 SHA-256，单份上限 8 MiB。
目标 JSON 以 25 位缓存 ID 为键，每项包含可追踪的 `owner` 和 `rec`。
`rec` 保留明细表各字段的原名和去掉首尾空白的字符串值，省略随时间变化的 `Last used`。不向仓库提交构建命令和私有路径。

```bash
python3 -B -S -m scripts.dev.review_build_cache \
  --before "$INVENTORY" "$INVENTORY_SHA" --full "$FULL" "$FULL_SHA" \
  --scope "$SCOPE" "$SCOPE_SHA" --targets "$TARGETS" "$TARGETS_SHA"
```

预审可反复追加 `--keep ID` 保护仍需的记录。共享、不可回收、保留项依赖目标、筛选不符或保护项缺失时停止。
`reviewed` 只表示提供的快照和目标吻合。工具不连接 Docker，不证明归属或外部引用，不执行删除。
先独立排除在途构建、回退、恢复点与离线复用需求。归属不清的记录保留。
已有操作后的快照时，在原命令追加 `--after "$NEXT" "$NEXT_SHA" --after-full "$NEXT_FULL" "$NEXT_FULL_SHA"`。
仅精确移除指定记录、保留项不变且本机镜像库存一致时返回 `verified`。未通过时 `hold` 退出 1，输入错误退出 2。
总计为带单位取整值的上界，两次之差不能当作释放的磁盘空间。

### 评审空站的首批三个镜像

用 [review_cpu_pilot.py](../../scripts/dev/review_cpu_pilot.py) 复核同一提交上以 `--initial` 完成的整批结果。
选定 `control`、`web`、`worker-data` 三个角色。使用构建时独立保存的输入摘要、站点预算和批次摘要。
每组回执依次为材料暂存、本机普通镜像、封存镜像及封存文件的 SHA-256。沿用[构建时的目录链参数](#限制本机候选镜像)。
基础镜像参数传入上游固定引用，禁止用本机标签替代。

```bash
python3 -B scripts/dev/review_cpu_pilot.py --commit "$COMMIT" --store "$CANDIDATES" \
  --inputs "$INPUTS" "$INPUTS_SHA256" --limits "$LIMITS" "$LIMITS_SHA256" \
  --batch "$BATCH" "$BATCH_SHA256" --max-tar-bytes "$LIMIT_BYTES" \
  --python-image "$PYTHON_IMAGE" --node-image "$NODE_IMAGE" --web-image "$WEB_IMAGE" \
  --role-receipt control "$CS" "$CL" "$CO" "$CO_SHA256" \
  --role-receipt web "$WS" "$WL" "$WO" "$WO_SHA256" \
  --role-receipt worker-data "$DS" "$DL" "$DO" "$DO_SHA256"
```

评审时重新匹配配方、依赖、基础镜像和回执，按镜像限制展开量，流式复核最终 OCI 层和 diff ID。
只在首装评审、恢复或材料有变化时做此项检查。退出 0 表示可评审，结果内的 `plan` 为 `r1` 草案。
`plan_fingerprint` 仅用于对照标准化内容。文件字节摘要须单独保存。命令不读取旧站、Docker 或主线事件，
不会提交 Job 或写入发布账本。目标仓库、空站初始化、实际配置、模型绑定、运行证据和回退条件仍须另验。
已有站点使用下方更新流程。

需要在已授权的隔离容器里检查上述镜像时，先用
`python3 -B scripts/dev/pilot_image_checks.py --role worker-data` 查看固定的 `command` 和 `args`。
另两个角色为 `web`、`control`。按原数组传给对应的不可变镜像，禁止拼接命令或在宿主运行。
命令本身只输出 JSON。实际检查使用非特权用户、只读根、可写的临时 `/tmp`，不联网、不挂载站点文件。
容器退出码须为零，末行应包含对应的角色和检查项。它只检查入口、依赖或临时数据，不能替代业务和站点验收。

用上一节的完整输出和其中的 `plan` 对象分别保存为文件，独立核对两份文件的字节摘要。
以下命令只生成三份离线 Job 草案，目标地址和命名空间须取自拟用的候选库及隔离验收区。现场执行须用下文暂存后生成的模板。

```bash
python3 -B scripts/dev/plan_cpu_checks.py \
  --review "$REVIEW" "$REVIEW_SHA256" --plan "$PLAN" "$PLAN_SHA256" \
  --candidate-pull "$CANDIDATE_PULL" --namespace "$CHECK_NAMESPACE"
```

每个 Job 固定镜像清单摘要、命令、1 核、512 MiB、128 MiB 临时存储、64 MiB 临时卷和 180 秒上限。
实际提交前另核实候选镜像可拉取、站点网络隔离及授权。若已有现场记录，按角色各追加一次
`--replay ROLE JOB_FILE JOB_SHA256 POD_LIST_FILE POD_LIST_SHA256`，提供对应的完整 Job 与该 Job 的全部 Pod 列表。
检查两侧模板、属主、运行镜像和成功退出，拒绝重启、额外容器及跨角色复用。三组记录须全部带暂存注解，或全部出自未绑定的旧演练。回放仅核对记录之间的一致性，不能核实站点暂存、网络隔离或发放资格。

需同时准备本地空库种子时，在工程根目录使用模块入口。只向工具提供经节点网络核对的 Kubernetes API
目的地址和端口。此步骤不需要 kubeconfig 或任何密钥。相同端口的多个目标可重复指定，拒绝网段和通配地址。

```bash
python3 -B -m scripts.dev.plan_cpu_checks \
  --review "$REVIEW" "$REVIEW_SHA256" --plan "$PLAN" "$PLAN_SHA256" \
  --candidate-pull "$CANDIDATE_PULL" --namespace sim-local-qual \
  --workstation-api "$API_IP" "$API_PORT" --controller-data-claim "$PILOT_CONTROLLER_PVC"
```

输出 `workstation.values` 供私有目录中单独保存和评审。它把[单人试点模板](../../config/kubernetes/workstation-cpu.example.json)
绑定至上述三个候选摘要，记录模板和 worker profile 摘要。空模板本身缺少镜像和 API 端点。
仅适用 `sim-local`、`sim-local-system`、`sim-local-jobs`、`sim-local-data` 及
[配套的数据服务](../design/local-workstation-k3s.md#隔离空库的数据服务)。按实际 CNI 确认 API 转换前后的地址、
端口及 DNS、回调和对象连接，核对节点标签、配额、PriorityClass、TLS 与已有 Secret 引用。
选择独立试点控制卷时，`--controller-data-claim` 填入控制命名空间内的 PVC 名称。
输出包含 Chart 默认资源预算、默认值文件摘要和临时盘试算。将 `workstation.values` 单独保存后，
可直接用于[空库容量检查](../design/local-workstation-k3s.md#磁盘持久化和容量门槛)及离线渲染。
不传卷名仍可预览镜像和网络，编排器状态不持久化，不能据此判定可重启恢复。
生成草案不创建或验证卷。正式库地址和首次正式计划须另行绑定。生成时不执行 Helm、提交 Job、启用入口或记录部署。

#### 首站三个 CPU 角色的现场验收

用与 `control` 同一提交的维护工具准备首站。控制镜像的[检查命令](../../scripts/dev/pilot_image_checks.py)
按顺序核对每份业务迁移的摘要，并检查空站磁盘登记入口的调用参数。变更 SQL、登记入口或检查命令后重新生成验收作业。
旧镜像即使能启动 API，也不能据此取得新版本的写库资格。池配置实际写入前还须核对目标库的迁移状态。

以下操作需要已获授权的隔离站点。上述预审、Job 文件、离线回放和本机 Docker 读回都不能签发现场资格。
仅在尚无已验账本和待办日志的首站，使用同一份站点配置和原文件绝对路径。

1. 用同一份 `r1` 草案登记三份封存回执。分别把 `SEALED` 指向 control、web、worker-data 的原回执，执行
   `python3 -B scripts/dev/manage_release_images.py stage --site "$SITE_CONFIG" --for-plan "$PLAN" --oci-store "$CANDIDATES" "$SEALED"`。
   即使原先已单独暂存过，也要核对本站、计划和封存文件的字节摘要。
2. 运行 `python3 -B scripts/dev/manage_release_images.py qualify-cpu-pilot --site "$SITE_CONFIG" --review "$REVIEW" "$REVIEW_SHA256" --plan "$PLAN" "$PLAN_SHA256" --print-jobs`。
   命令按三份已暂存的记录生成 `jobs`，不联系私库或集群、不提交或写入资格。每个 Job 和 Pod 模板带本站对应暂存文件的摘要。
   退役后重新暂存会改变该角色的 Job 名。经授权后在隔离验收命名空间按返回的三个模板执行，保留完整 Job 和 Pod 观测。
   变更检查命令、预审、目标或计划后重新生成。旧模板和不同批次的证明均无法通过。
3. 运行 `python3 -B scripts/dev/manage_release_images.py qualify-cpu-pilot --site "$SITE_CONFIG" --review "$REVIEW" "$REVIEW_SHA256" --plan "$PLAN" "$PLAN_SHA256"`。
   [验收入口](../../scripts/dev/cpu_pilot_qualification.py)从候选库和集群重新读取三个角色，核对清单、配置、
   固定命令、资源和不同的 Job 与 Pod UID。缺一项、混入另一次结果或使用通用 `qualify` 证明都不能批准这批发布。
4. 验收成功后再单独验证种子。首批三角色正式 `reserve`、`prepare` 或 `promote` 除正式计划、
   `--from none` 和正式 `--values` 外，追加
   `--cpu-review "$REVIEW" "$REVIEW_SHA256" --cpu-plan "$PLAN" "$PLAN_SHA256"`。
   两个附加参数仍指向首装的原始预审和 `r1`。正式计划仅修订号不同。中断时按既有待办恢复，保留原文件和摘要。旧工具若已准备首装但尚未升级，先按原版本对账。已确认的历史发布和回退流程保持不变。

#### 首次正式修订

`r1` 草案用于核对首批候选。首装种子和首个正式版本分开记录。在隔离种子通过读回后，
以实测的 Helm 修订号加一和同一批已核对的三组回执，重新[生成正式计划](#从离线构建生成发布计划)。
例如种子为 1，本地尚无已接受账本，正式计划应为 `r2`，前态仍为 `none`。重新核对目标及全部绑定，
不能手改旧计划或把旧文件摘要充作新计划的摘要。后续再登记独立工作负载及附属 Helm 发布。

种子已使用控制卷时，正式参数必须显式沿用相同的 `controllerDataClaim`。首次升级不得顺带更换卷、
改成临时目录或从临时目录切换到未经试点验证的卷。通用试点若两边均省略或留空，仍沿用临时状态。
独立执行 `confirm` 时须能取回待办固定的前一版种子修订、提交值、生效值及清单。
持久化试点同时核对编排器清单、Deployment 与 Ready Pod。数据根须为可写的
`/var/lib/sim-platform`，使用同一控制卷的 `platform` 子目录。仍需现场核实 PVC 的 UID、
底层存储身份和重启后数据读回，同名卷不能单独证明数据连续。

正式值的单个 CPU 任务配置须能完成数据导入、检查、下载和预览。首次预留或准备时分别保存提交给
Helm 的完整参数（含镜像绑定）和 `clusterConfiguration` 的摘要。重试要使用同一份参数。
确认时按目标修订读取 Helm 的用户参数，另从 `--all` 核对生效的任务配置，再读取运行中的 ConfigMap。
Chart 为其他字段补齐默认值不影响参数核对。若缺少首单操作、待办缺摘要或配置改变，保留现有材料，核实原修订后恢复。
不从现场倒推旧待办的摘要。已确认的旧观察记录仍可按当时保存的字段核对。

首次 `reserve`、`prepare`、`promote` 在复制到正式库前核对种子的名称、命名空间、deployed 状态和修订。
升级前再次读取。若中断时仍在原种子，可核对待办并重试原计划。若已到目标，先读回该次部署，
再用 `confirm` 核实同一份待办。若自动回滚已产生更高修订，保留待办、现场记录及镜像。
首版没有已验槽，不得凭版本号直接撤单或改投另一计划。

#### 首次升级失败后核对种子

保留原 `pending.json` 和 `prepared-image-values.json`。在私有目录另存站点设置、Helm 历史、当前状态，
以及种子、失败修订、恢复修订各自的用户值、生效值和原始清单。先用
[`python3 -B -m scripts.dev.seed_recovery`](../../scripts/dev/seed_recovery.py) 离线诊断。
无工程环境时，使用[构件库入口](#不使用工程虚拟环境的候选检查)运行 `seed_recovery`，下列参数保持不变。
`--site`、`--pending`、`--prepared`、`--history`、`--status` 各接原文件绝对路径与独立摘要。
三次 `--snapshot` 各接修订号（如 `r1`）、用户值文件与摘要、生效值文件与摘要、清单文件与摘要。
缺原种子摘要要单独复核，不得根据新现场反填历史。离线诊断不变更待办，也不批准重新预留。

仅在原种子 `r1`、首升失败 `r2`、恢复完成 `r3`，且获准现场复核后，才走[同批原样重试](../../scripts/dev/seed_replan.py)。
用原三组回执生成 `r4` 计划，沿用原预审、`r1` 草案和正式参数。以下操作会写站点日志，需单独授权。

```bash
python3 -B scripts/dev/manage_release_images.py reserve --site "$SITE_CONFIG" "$PLAN_R4" \
  --from none --values "$VALUES_R2" --cpu-review "$REVIEW" "$REVIEW_SHA256" \
  --cpu-plan "$PLAN_R1" "$PLAN_R1_SHA256" --after-failed-cpu-pilot "$PENDING_SHA256" "$OVERLAY_SHA256"
```

最后两项是原 `r2` 待办和镜像覆盖文件的字节摘要。程序对照历史、当前工作负载、两座镜像库和原始资格，
在 `cpu-pilot-failed-r2.json` 留存原记录。该预留不复制标签。成功后仍须单独完成 `prepare` 再 `promote`。
此入口不更换镜像或配置。现场不符时停止，保留失败记录和回退内容。

### 从站点批次生成更新计划

只供已有首个已验版本的站点使用。[交接](#核对本地主线事件)的决定须为 `build`，对应的
[整批结果](#先核对整批构建)须为 `built` 或 `reuse`。每个重建角色都要有材料、普通本机构建和封存三份回执。
输入文件取绝对路径，摘要取独立保存的原始文件 SHA-256。站点配置、已确认修订的完整 Helm 生效值
（`helm get values --all -o json`）和 `observed-rN.json` 保存在私有目录。不要把这些文件、原始站点记录或计划提交到仓库。

在计算站点文件摘要前，在私有站点配置的 `qualificationCommands` 中按角色登记验收程序。
每个本批重建的角色都要有一条记录。`command` 使用非空字符串数组，`args` 可省略，格式与 Job 容器的同名字段一致。
把完整角色验收流程封装为固定入口，不把凭据放入命令或参数。首次 CPU 试点可用的[检查项](../../scripts/dev/pilot_image_checks.py)
只覆盖启动和小样本。站点仍需依据角色补齐真实任务、取消或读回检查。
生成计划会核对角色覆盖，验收时逐项比对 Job、成功 Pod 与站点预选的命令。证明只增加命令摘要，
发布前重新核对。修改了验收命令时，重新生成计划并验收。`qualify-cpu-pilot` 继续使用独立的固定检查。

以仅一项重建为例。沿用交接时的基础镜像和目录链参数。
多角色重复 `--role-receipt`，每组最后一个值是封存回执文件的摘要。目标必须是当前修订的下一号。
由本地主线入口认领的事件必须追加 `--main-completion`，三个参数按返回数组的原顺序传入。
下例使用该入口。独立准备、从未被主线入口认领的手工批次省略这一行。
生成计划时，核对原站点下的请求、暂存清单、交接和完成记录，按提交与源码树重新核对回归日志和 JUnit。
计划只带摘要。进入发布步骤前还会复查事件记录。保留原目录，复制交接文件无法补齐中断或缺失的记录。

```bash
(set -C && python3 -B scripts/dev/plan_image_release.py --state "$SITE/releases.json" \
  --commit "$MAIN_COMMIT" --revision "$NEXT_REVISION" \
  --handoff "$HANDOFF" "$HANDOFF_SHA256" --batch "$BATCH" "$BATCH_SHA256" \
  --main-completion "$RESULT_SHA256" "$REGRESSION" "$REGRESSION_SHA256" \
  --inputs "$INPUTS" "$INPUTS_SHA256" --limits "$LIMITS" "$LIMITS_SHA256" \
  --site "$SITE_CONFIG" "$SITE_SHA256" --accepted-values "$ACCEPTED" "$ACCEPTED_SHA256" \
  --observed-sha256 "$OBSERVED_SHA256" --python-image "$PYTHON_IMAGE" \
  --role-receipt worker-data "$STAGED" "$LOCAL" "$SEALED" "$SEALED_SHA256" > "$PLAN")
```

命令只在本地生成计划。仅保留成功结果并独立记录 `PLAN_SHA256`。它固定账本、暂停记录、原生效值、观察结果、完整构建提交、
提交中的 Chart 和本批回执。后续从旧值派生新值，只改已登记的镜像位置及其绑定，包括配对容器、输入准备和已登记辅助消费者。
外部 Chart、无法确定的绑定、需合并的变体和手工管理的变更应走单独复核。文件摘要用于检出变化，不证明发布人身份。

以下为获准操作隔离站点后才使用的[发布器](../../scripts/dev/manage_release_images.py)参数。
所有步骤使用同一个站点文件和计划。首次部署、旧版人工计划仍按下面的独立流程办理。

| 步骤 | 固定参数和验收条件 |
| --- | --- |
| `stage` | `--site "$SITE_CONFIG" --for-plan "$PLAN" --plan-sha256 "$PLAN_SHA256" --qualification-inputs --oci-store "$CANDIDATES" "$SEALED"`。候选库读回一致，保留返回的 JSON，供本次 Job 使用 |
| `qualify` | `--site "$SITE_CONFIG" --for-plan "$PLAN" --plan-sha256 "$PLAN_SHA256" --job "$JOB" "$SEALED"`。须先单独完成绑定本计划的真实资格 Job。逐角色检查容器、Pod UID、运行时镜像和退出码 |
| `reserve`、`prepare`、`promote` | `--site "$SITE_CONFIG" --plan-sha256 "$PLAN_SHA256" --accepted-values "$ACCEPTED" --from "$ACCEPTED_REVISION" "$PLAN"`。可直接 `promote`。需要预留正式镜像或分步发布时再用前两项。发布前另核对消费者、恢复点及 `--in-use`，成功确认后会进入清理流程 |

暂存整批后，可用[站点验收草稿工具](../../scripts/dev/plan_site_checks.py)一次准备所有 Job。只读本地站点记录、
原始封存回执与当前主线，校验候选暂存期、验收命令和已验配置。它不访问集群或镜像站，不提交 Job。
初次安装使用[首批 CPU 检查](#首站三个-cpu-角色的现场验收)，首版确认后才使用下列命令。

为每个重建角色提供审阅过的 `batch/v1` Job JSON。保留本站预先核定的资源、只读输入与运行限制。
在顶层 `metadata.annotations` 用 `sim-platform.io/qualification-container` 指定验收容器名。
该容器省略 `image`、`command`、`args`。其他容器与初始化镜像按摘要固定。重启策略为 `Never`。
名称、命名空间和两项绑定注解由工具生成。不要复用已运行的 Job。模板及参数不得放入明文凭据。

```bash
python -m scripts.dev.plan_site_checks --site "$SITE_CONFIG" --plan "$PLAN" \
  --plan-sha256 "$PLAN_SHA256" --accepted-values "$ACCEPTED" --from "$ACCEPTED_REVISION" \
  --role "$ROLE" "$SEALED" "$TEMPLATE" "$TEMPLATE_SHA256" --output "$PRIVATE_DIR/checks.json"
```

多角色时重复 `--role`，每项恰好一次。使用站点账本之外、仅自己可读写的绝对路径目录。
文件按 `jobs.<角色>` 保存完整草稿，仅本地留存。终端返回 Job 名称、摘要和未提交状态。
原输入重试复用同一文件。重新暂存或调整模板后用新文件，复核前一批和本次的差异。
草稿不验证辅助镜像本身的业务行为或现场资源。提交前还须核对本站权限、承载资源和验收内容。
正式验收以发布器读取的实际 Job 和 Pod 为准。

**按草稿整批验收。** 独立保存草稿命令返回的 `output_sha256` 作为 `CHECKS_SHA256`。
下面的参数组需重复提供全部 `--role`，每个角色一组。站点 `kubectl` 命令数组须明确列出两个元素
`"--context", "上下文名称"`，可另带 `"--kubeconfig", "文件绝对路径"`。使用站点认可的客户端与配置。
[提交入口](../../scripts/dev/submit_site_checks.py)默认只在本地复核，核对主线、计划、整批草稿、暂存回执和已保存的提交记录。

```bash
batch=(--site "$SITE_CONFIG" --plan "$PLAN" --plan-sha256 "$PLAN_SHA256"
       --accepted-values "$ACCEPTED" --from "$ACCEPTED_REVISION"
       --role "$ROLE" "$SEALED" "$TEMPLATE" "$TEMPLATE_SHA256"
       --checks "$PRIVATE_DIR/checks.json" "$CHECKS_SHA256")
python -m scripts.dev.submit_site_checks "${batch[@]}"
```

仅在获准向隔离验收命名空间提交本批作业后执行下一条。它先核对整批名称，逐项复核输入，
给 Job 加上绑定草稿的提交注解，只创建新 Job 并读回 UID 和规格。每条客户端命令有超时限制。
不删除或替换作业，也不等待完成或授予资格。另存返回的 `submission_sha256`。

```bash
python -m scripts.dev.submit_site_checks "${batch[@]}" --execute
```

在站点私有目录保留 `submitted-<Job 名>/receipt.json`。恢复时重新执行相同命令，
只接续整批中尚未尝试的角色。已记录的作业必须还在、UID 和规格一致。
若创建请求没有可靠回应、仅留目录或发现同名冲突，停止并核对现场与 API 审计，
不认领同名对象、不重发未决请求。确需重跑时先处理旧作业，再通过更新各模板的审核编号注解等方式
重新生成整批不同名称的草稿并复核，保留旧证据。

等待作业结束，保留已完成的 Job 和 Pod，在回收前执行读回。通过上述提交入口发起的作业须带原始提交摘要。
既有人工流程可在授权站点独立提交原始 `jobs` 草稿，整批读回时省略 `--submission-sha256`。
有提交记录或提交注解时不能改走人工流程。

```bash
python -m scripts.dev.manage_release_images qualify-site-checks "${batch[@]}" \
  --submission-sha256 "$SUBMISSION_SHA256"
```

命令不提交 Job。它重建并比对整份草稿，读回每个实际 Job 和全部成功 Pod，核对资源、
输入卷、辅助与初始化容器、目标命令、退出状态和实际镜像。已知的 Kubernetes 默认字段和
等价资源单位按实际含义比较。辅助容器缺少可核实的运行时摘要时停止，另查运行时与清单对应关系。
确认 `qualified=true` 后保存 `batch_sha256`。这一步不执行升级。

后续 `reserve`、`prepare`、`promote` 和该发布的重试均追加同一组
`--checks "$PRIVATE_DIR/checks.json" "$CHECKS_SHA256"`。整批任一证明缺失或变化即暂停。
写入中断时保留原输入与作业，重试整批读回。不能将已重建的同名 Job 接续到原证明，
也不能用手工资格补齐半批。预留后在 `deliveryQualifications.checksSha256` 核对草稿摘要。
回退沿用被选中版本的原始验收记录。

手工创建本站资格 Job 时，按[常规角色与容器标识](#发布一个新构建)选择 `role` 和目标容器，使用本次返回的 `image`，
把 `annotations` 原样合并到 `spec.template.metadata.annotations`。其中 `sim-platform.io/qualification-plan-sha256`
绑定同一计划，`sim-platform.io/qualification-stage-sha256` 绑定本次暂存记录。由发布器生成这两个值。
未传 `--qualification-inputs` 时仍只输出候选引用。对未撤回的同一暂存可再次带上参数读回。
验收时检查 Job 模板和每个成功 Pod 上的注解。只修改 Job 顶层注解无效。验收前后和使用证明时再次核对暂存记录。
缺任一注解、改用新计划或退役后重新暂存都要运行新资格 Job。保留旧证据，禁止在上面补写摘要。

执行涉及现场读回的发布命令前，请使用包含[本地依赖锁](../../config/requirements/local.lock.txt)
所列 PyYAML 的解释器。发布器会在变更前检查解析器，再按修订号读取主站与已登记附属站点的 Helm 清单。
逐项核对 API、编排器和 Web 的副本数、目标容器、配置校验和、只读挂载与就绪 Pod。
控制端还检查集群配置文件的实际路径，Web 核对代理配置内容。只升级任务镜像时，
即使控制镜像未变化，旧配置的编排器也会阻止确认。待新配置的副本就绪后重试。

本站自动更新在预留时按本次重建角色冻结 `deliveryQualifications`。准备时复核同一批 Job，
确认后保留在私有的 `observed-rN.json`，用于候选清理后的追溯。记录含原修订、计划摘要、
每个角色的分发摘要、Job UID、成功 Pod UID 和运行时镜像摘要，以及角色回执、暂存、命令和完整证明的摘要。
不保存命令正文、镜像站地址或 Pod 日志。回退到持有已核定读回的版本时，
复核目标角色和镜像，保留最初的验收修订。旧版缺失的证明不会自动补齐，回退不产生新的验收资格。

分步或自动准备发布时，发布器将完整待办及原发布账本的摘要另存到站点目录的 `prepared-site-journal.json`。
确认完成或正常撤回后才移除。进程中断后单独执行 `confirm` 时，现场读回前后都要比对回执、待办及回退槽。
站点自动交付在提交账本前还将整份现场读回的摘要写入上述回执。若账本已提交，重试只补齐收尾记录。
已验证镜像和就绪状态的 Pod 可以被替换，原 Chart 证明和读回文件保持不变。若读回缺失、被改动，
或现场的配置、镜像绑定和模型信息不再匹配，保留待办和原镜像，
核对上次准备时的独立记录与现场状态。不可根据当前待办自行补签。升级发布工具前应先处理上一版的在途发布。

自动交付确认或撤回时，先将本次完成证明写入准备回执，绑定账本、现场读回和待清理的镜像值文件，
再依次移除待办、镜像值文件和回执。收尾中断后，若 `pending.json` 仍在，重试原确认或撤回。
若只剩回执及可选的镜像值文件，新主线交接仍会暂停。按账本中当前已接受的修订运行 `confirm`，核实现场和完成证明后再收尾。
旧回执没有完成证明且待办已消失时，保留目录并人工核对，不能开始下一次发布。
这些本地摘要用于识别误用或变化，无法防止整个站点目录被一同替换。

每次现场确认都把 `helm get values --all` 的完整配置摘要记入 `observed-rN.json` 的 `helmValuesSha256`。
已有自动发布记录还要核对 `deliveryValuesSha256`。从现役配置推导下一版、重复确认及撤回时均检查已保存的摘要。
回退前将所选修订的完整配置摘要写入待办的 `rollbackValuesSha256`。首次读回、失败后重试和账本提交后的收尾
都必须匹配。即使只改变副本数，发现不一致也会保留待办，需先核对指定修订和独立备份。
旧记录没有完整摘要时，以指定 Helm 历史修订为比较依据。这只能证明两次读取一致，无法证明旧配置从未改动。

发布器核对现场 Helm 版本、完整设置、集群配置和 ConfigMap UID。配置有变化、主线前移或已暂停时停止新增操作。
已经复制的镜像、已准备的日志和原版本继续保留。主发布成功但确认中断时，先按目标修订执行 `confirm` 读回。
已恢复原站且读回一致时，才可用 `withdraw` 撤回并复核暂停记录。原计划不能接管其他计划的日志。
若撤回后同一修订标签仍指向旧清单，预留和准备会先检查全部目标。同摘要可继续复用，
不同摘要会在复制镜像、写新待办和准备文件前停止。此时先核实其他站点、备份和回退引用，
按退役流程单独处理无引用对象。发布器不会覆盖或清除旧标签，复制时仍重新检查不可变性。
绑定核验不会阻止外部工具同时写站点。正式更新要保证单一写端，并保留实际业务读回证据。

### 手工配对生成待验计划

对每个需要重建的角色，用同一提交、基础镜像摘要和本地材料，先执行构建器的 `--check-materials`，再执行 `--offline`。两次使用不同的回执路径。假设本次只有 worker-data 发生变化，可按下面的命令生成待验计划。

```bash
python3 scripts/dev/plan_image_release.py --commit "$COMMIT" --state "$SITE/releases.json" \
  --revision "$NEXT_REVISION" --pair "$STAGED_RECEIPT" "$BUILD_RECEIPT" > plan.json
```

每个重建角色各给一组 `--pair`。首次准备镜像可将 `--state …` 换为 `--initial`，用多个 `--role` 列全本次启动角色。生成计划不会安装首个 Helm 发布。增量计划覆盖已登记的整套镜像，保持无变化的摘要。存在阻塞角色、缺少构建、材料不同、缓存性能测试或无变化时停止，不能将空文件用于后续发布。

后续 `stage --for-plan plan.json` 和 `prepare` 或 `promote` 使用同一份含 `rebuild` 的计划。暂存前与准备发布时都按已确认版本重算变更范围，核对完整提交、构建输入和回执摘要。验收 Job 仍需使用实际候选摘要。人工复用已有版本、上游镜像和历史回退继续用原发布入口，不用材料检查代替构建或验收。

在[变更分析](#比较已提交的构建输入)的 `plan_image_updates.py` 上可追加 `--material-catalog "$SIM_MATERIAL_CATALOG" --catalog-sha256 "$SIM_CATALOG_SHA256"`。
`materials.requirements` 汇总此次 `build` 角色的 wheel、npm、Debian 包和外部 Git 提交，列出各自的使用角色。
相同要求只列一行。Python 版本、允许的哈希集合或专用文件名不同会分行，一份通用 wheel 可能满足多行。
`not_indexed` 是未匹配的要求数。另行提供的目录和基础镜像不纳入该数字，`base_inputs` 中的空值表示基础镜像由站点指定。
此步骤只读已提交的配方、依赖锁和构件目录，不扫描大文件，也不访问网络。仍须在[构建前核验材料](kubernetes-execution.md)
并单独核对基础镜像与实际执行资格。

### 准备单平台上游镜像

离线站点可保存登记的[原始上游索引](https://github.com/opencontainers/image-spec/blob/main/image-index.md)及对应的[单平台 OCI 布局](https://github.com/opencontainers/image-spec/blob/main/image-layout.md)普通 tar。索引文件必须保留原始字节。归档只放 `oci-layout`、`index.json` 和唯一平台的 manifest、配置及层对象。平台名包含上游明确标注的变体。

```bash
python3 scripts/dev/release_oci.py --role postgres --platform linux/amd64 \
  --upstream-index "$INDEX" --oci-archive "$OCI_TAR" --receipt "$UPSTREAM_RECEIPT"
```

该命令按项目登记的完整摘要检查原始索引，核对平台、镜像配置和各层字节，只写一份新回执。回执保留上游索引，`manifest_digest` 指向选中的平台清单。对 SeaweedFS 用 `--role seaweedfs` 单独核对。检查不授予安装、发布或原生验收资格。

站点选择按目录摘要离线发布时，在该站点的发布器配置中显式设置 `offlineUpstreamPlatforms`，例如 `{"postgres":"linux/amd64","seaweedfs":"linux/amd64"}`。启用前确认节点平台和站点信任要求。这种核验仅覆盖固定内容摘要，不能代替签名策略。已有 `upstreamPolicy` 的站点沿用原策略，两种配置同时存在时拒绝暂存。

站点就绪且允许发布后，使用 `python3 scripts/dev/manage_release_images.py stage --site "$site" --oci-archive "$OCI_TAR" "$UPSTREAM_RECEIPT"` 暂存。已存在的层按目标库摘要与长度核对，缺失层从本地文件流式传入候选库并核对，随后按标签与平台摘要分别读回清单。不会回退到公网。后续验收、部署、回退都使用同一平台摘要。原多架构索引不作为已完整导入的镜像。

上游只变动其他平台时，当前平台的摘要可能保持不变。自动清理会保留并报告旧索引下的候选。用新索引重新核验并暂存同一来源、角色、平台和清单后，候选记录更新索引并保留首次暂存时间和排期。原验收记录不随暂存改写，仍需新证据的发布按新回执执行 `qualify`。已不再登记的平台或摘要需单独复核，不能用旧回执直接发布或清理。

## 发布一个新构建

应用发布层和 Web 发布层将所选 Git 提交写入镜像的 `org.opencontainers.image.revision` 标签。构建器从实际加载的镜像读回标签，再生成构建回执。

1. 使用[项目构建器](kubernetes-execution.md#固定能力镜像与-profile-v2)或[应用发布层](../../config/kubernetes/images/Dockerfile.release)从指定 Git 提交构建，保存 JSON 回执。冷、热缓存检查保留专用回执，不进入自动发布计划。上游镜像的回执包含 `role`、目录中的完整 `upstream` 引用（含 `@sha256`）及同一 `manifest_digest`，使用 Skopeo 保留原始多架构索引。
2. 执行 `stage` 并使用输出的候选拉取地址运行该角色的真实验收。验收 Job 在站点指定的隔离命名空间运行，标签 `sim-platform.io/qualification-role` 指定角色。只有验收者可以在该命名空间创建 Job。GPU 或模型相关路径沿用已有原生前向、输入读回与资格流程。用 `qualify` 关联受控 Job、成功 Pod、容器退出状态和实际 imageID。在 [Job 模板](https://kubernetes.io/docs/concepts/workloads/controllers/job/)中指定候选摘要。多个普通容器使用同一候选时，通过 Job 注解 `sim-platform.io/qualification-container` 指定验收容器。完成后、清理前执行 `qualify`，按 Job UID 核对每个成功 Pod 的归属、验收容器名、镜像、命令、参数、退出码和运行时摘要。带 `rebuild` 的计划要求新回执包含验收容器及逐 Pod 证据。
3. 准备本次完整的 `plan.json`，字段 `revision` 是下一个 Helm 修订号，`images` 将每个启用角色映射到完整 manifest 摘要。站点 `values.json` 为准备部署的完整 Helm 值。新增或更换的构建使用正式名称，继承的旧路径必须匹配原执行位置和原摘要。发布器会从线上模型登记库检查冻结的 profile 与镜像身份。仍被 READY 或 VALIDATING 模型引用的配置需要保留，替换模型须在新的执行配置下完成原生资格验收。
   分批发布时，将候选登记到首次使用它的已审核计划。例如，下一次发布是 r43，而该构建要在 r44 上线，可执行 `stage --site "$site" --for-plan plan-r44.json "$BUILD_RECEIPT"`。发布器核对目标修订、角色及完整摘要，将目标修订写回原暂存记录。重复暂存保留初始时间和排期。若改期，使用选中同一摘要的新计划重新登记。
4. `promote` 从候选库传输原始 manifest、索引子项、配置和镜像层，随后执行 Helm 原子更新。它核对实际修订号、就绪副本及其 imageID、挂载的集群配置、输入准备和成对 worker 引用，再将原现役清单移入唯一回退槽。每个绑定都进入 Helm 校验。失败保留原有正式清单和待处理的发布记录，用相同计划恢复。
5. 成功后根据站点登记的全部集群重新收集在用引用，回收两份清单之外的正式镜像。未排期候选的保留期是七天，从首次暂存起算，绕过暂存入口的从首次盘点起算。发布后和定时执行的 `sweep` 会保留未来修订所需的候选及验收回执。线上已确认修订达到目标后，两种清理入口都会回收已采用或已被替代的候选。提前放弃可按确切回执执行 `discard`。在用或正在发布的摘要继续保留。宿主容器仍依赖候选镜像时，发布器保留清理回执，后续清理会再次核对。正式 Pod 与候选共享摘要时，已完成的本机候选标签可以退役。宿主容器也使用这个镜像 ID 时，清理程序会核对每个容器创建时选择的正式引用、正式库标签的摘要和本机正式标签的镜像 ID。容器仍选择候选名称或其他未核实引用时，保留候选标签和回执。离线恢复所需的引用按下文登记。将经过读回的 `stateDirectory/releases.json` 同步到 Git 中的工作站清单。

```bash
python3 "$release" stage --site "$site" "$BUILD_RECEIPT"
python3 "$release" qualify --site "$site" "$BUILD_RECEIPT" --job "$ACCEPTANCE_JOB"
python3 "$release" promote --site "$site" plan.json --from "$CURRENT_REVISION" --values values.json
python3 "$release" rollback --site "$site" --from "$CURRENT_REVISION"
python3 "$release" discard --site "$site" --completed-build "$ABANDONED_RECEIPT"
```

若 `promote` 或 `rollback` 已读回并写入账本，随后自动清理抛错，命令以 3 退出。
标准错误中的 JSON 会报告 `confirmed=true`、实际修订号、`cleanup=incomplete` 和 `retry=sweep`。
此时核对 `releases.json` 与现役修订，保留本次 `--in-use` 和 `--completed-build` 参数，
只重试同一站点的 `sweep`。再次执行切换可能破坏已恢复的组合。回退后的自动更新仍保持暂停。
中断或其他退出状态不能据此判断已确认，先检查待办、账本和线上读回。

**跨清理周期保留。** 同一站点的定时清理、发布和回退后的清理、手工 `sweep` 和 `discard`
共用站点配置中的 `retainedImagesFile`。有离线使用方、异地备份或恢复点依赖时，在启用清理前
把它设为本站受控 JSON 文件的绝对路径。每轮清理都重新读取。内容是字符串数组，正式引用写作
`sim-platform/<角色>@sha256:<64 位小写十六进制摘要>`，候选用 `sim-platform-build` 前缀。
两库分开列出，省略读写主机名。已配置的文件缺失、格式错误、带主机名或角色不在目录中时停止清理。
这项检查只保护清理阶段，发布或回退本身可能已经成功，应先读回状态再单独重试清理。

`--in-use` 只为本轮追加同格式的引用，下轮不会继承。未配置长期文件的站点仍沿用原有行为。
在清理窗口之外核实依赖并原子替换清单，全部解除后保留空数组 `[]`。这些条目只约束发布器操作，
独立的宿主同步、离线 OCI 布局和构建缓存仍需分别核对。

`discard` 只处理明确指定的候选、其本机原标签和本站读写地址下的同名候选别名。必须核对完整分发摘要、
本机配置 ID 和登记回执。它不会同步正式标签、替换旧站地址或处理其他角色的过期版本。
一个候选摘要还有其他库内标签，或仍有已知消费者时保留。回执、标签或引用在操作中改变时，先核对剩余状态再续做。
清理期间须保持单一写端，其他集群、离线构建和恢复点的引用仍须登记。只有配置 ID 的测试镜像不能走这条路径。

已有发布账本或待办时，`discard` 在删除前也会查询主站和已登记的附属 API。种子试单即使尚无 Pod，
也可能在升级后继续引用候选镜像。引用解除前保留候选、对应的本机标签及回执。仅正式库仍使用同一摘要时，
可单独清理候选。无法核对任务时停止删除。挂起的附属站点须核实 API 和编排器均已停用，
并在 `retainedImagesFile` 登记离线引用。尚无账本和待办的首装准备阶段不要求已启动 API。

核对[任务引用](../../scripts/dev/check_release_task_images.py)时要包含尚未派发的排队任务、执行中任务和仍待回收的尝试。
同伴镜像与已冻结 Job 的初始化镜像都可能继续占用旧摘要。核对[模型和资源池](../../scripts/dev/check_release_model_bindings.py)时，
更换服务路由须检查目标配置的就绪模型与封存资格，保留现役注册仍依赖的绑定。核对失败应先排查任务和模型，不得直接清理旧版。

模型资格绑定最终正式地址。候选镜像通过 Job 验收后，手工计划可执行 `reserve --site "$site" plan.json --from "$CURRENT_REVISION" --values values.json`。固定站点计划沿用原 `--plan-sha256`、`--from` 和 `--accepted-values`，先执行 `reserve`。预留保护候选和正式内容，保留两版已接受镜像。验收任务可以按正式地址读取预留摘要。取消时执行 `withdraw`。

对象存储站点给已登记模型更换执行镜像时，使用[发布资格程序](../../scripts/dev/qualify_release_model.py)。向编排器内的程序传入目标 `clusterConfiguration`、已登记的 `model`、目标 `profile`、本轮 `trial` 和 `action`。先用 `submit` 提交，再用同一组参数和 `finish` 收取结果。中途断线复用同一轮任务。程序使用原登记的固定检查点，通过真实前向后封存产物。运行程序需要站点操作授权。

固定站点计划在预留后可用[请求生成器](../../scripts/dev/plan_site_model.py)从原计划派生目标配置。将 `$private` 指向当前用户专用、位于站点状态目录之外的已有目录，先保存预留文件的摘要。以下命令只生成请求文件，不访问集群。

```bash
python3 -B -m scripts.dev.plan_site_model \
  --site "$site" --plan "$plan" --plan-sha256 "$plan_sha256" \
  --accepted-values "$accepted" --from "$CURRENT_REVISION" \
  --reservation-sha256 "$reservation_sha256" --model "$model_id" \
  --profile "$profile" --trial "$trial" --action submit --output "$private/submit.json"
```

收取时保持其余输入相同，将动作换成 `finish` 并写到另一个新文件。请求内容包含站点私有配置。输出摘要只证明请求内容固定。是否已登记、模型权重是否一致以及前向是否成功，仍须由编排器和封存产物证明。

- 手工计划把成功回执按模型 ID 写入本次 Helm 值中的 `clusterConfiguration.release_model_qualifications`。
- 固定站点计划只支持主发布使用 S3 且无附属 Helm 发布的情形。保留原计划和已接受的 Helm 值。在私有目录创建 JSON，字段为 `schema`（固定为 `sim-platform-site-model-receipts.v1`）、`plan_sha256`、`reservation_sha256` 和 `models`。两个摘要分别覆盖原计划和预留完成后、首次准备前的 `pending.json` 文件原始字节。`models` 以 16 位小写十六进制模型 ID 为键，值为成功回执的 `profile_id`、`attempt_id`、`qualification_sha256`。仅允许同一固定模型对象所在的执行镜像或配对镜像改变。已选中且受影响的模型全部换用新的封存尝试。
- 对同一固定计划执行 `promote` 时追加 `--model-receipts FILE SHA256`，摘要覆盖回执文件原始字节。可先用相同参数执行 `prepare`。重试复用原文件，不能用准备后的记录重新计算预留摘要。发布器先复算原计划，再叠加资格选择。准备记录只保存回执和完整配置的摘要。镜像绑定文件仅包含镜像信息，无法单独部署模型资格变更。

确认时重新读回前一 Helm 修订的配置，再检查准备之后新增的 READY 和 VALIDATING 模型。前一配置与预留的基线不符、模型仍依赖旧镜像或回执不匹配都会阻止确认。首次登记及原资格保留在数据库。回退时上一套 Helm 值同时选回其镜像、执行配置和已封存的模型资格。

执行 `prepare` 时，发布器将修订号、主发布的逐项镜像绑定、独立容器镜像和附属 Helm 配置的摘要写入待发布记录。重复准备与线上读回都必须匹配。即使摘要集合相同，两个执行配置对调镜像也会阻止确认。检查失败时保留待发布记录、现役和回退版本。修复部署或按原输入再次准备后重试。旧待发布记录如仍有完整的准备文件，可按原输入重新执行 `prepare` 补录摘要。缺少原件时，先恢复至已验收版本再执行 `withdraw`。

分步部署可用 `prepare` 生成 `stateDirectory/prepared-image-values.json`，将它作为最后一份 Helm values 部署，再用 `confirm` 读回线上修订、`sweep` 清理。放弃已准备的发布时，`withdraw` 会先核对线上仍运行上一套已验镜像。若 Helm 已原子回退并产生新修订号，发布器逐项比较原修订和新修订的 Helm 值，验证运行副本后同步修订号，并保留原回退组合。主动执行 `rollback` 成功后，切换前的现役组合进入唯一回退槽。

回退及其重试均从最初的 `--from` 修订读取模型配置，核对已接受的配置摘要及已有镜像绑定。
在写入账本前还要复查切换期间新增的模型依赖，防止目标配置无法承接已登记的模型。
回退中断且仍有待办日志时，使用最初的 `rollback --from` 修订重试。主发布失败后，日志将失败修订与下次目标修订一起保留。若重试先在辅助服务处中断，发布器会重新核对 Helm 状态和完整的目标值，再继续相邻修订。若主发布已经进入目标修订，须有明确的回退目标且 Helm 值与该目标一致。若发布账本已写完且日志尚未移除，重试只核实目标和当前修订各自的镜像绑定、现场与回读记录，然后结束待办。遇到未知修订、缺少必要的记录或现场不一致时，保留日志和受保护的镜像，先按修订核对实际发布历史。

[发布器配置模板](../../config/kubernetes/images/workstation/publisher.json)记录正式端点、候选端点、凭据文件路径和消费者集群。本站运行时读取 data2 的 `site/conf/image-release.json`。已迁移的站点和新部署可省略 `previousDockerAuthority`。现有站点清理旧标签时，保留这个字段到宿主引用复核结束。集群节点使用读账号。宿主标签可用 `host` 核对。每日 04:15 起，[用户定时器](../../config/kubernetes/images/workstation/sim-platform-image-retention.timer)调用同一条清理命令，最多错开五分钟。`~/.config/sim-platform/image-release.env` 指定发布程序 `RELEASE_TOOL`、站点配置 `RELEASE_SITE`、Distribution 程序 `REGISTRY_BINARY` 和配置目录 `REGISTRY_CONFIG_DIR` 的绝对路径。工作站服务使用 data2 的 `registry-formal` 与 `registry-candidate` 两个私有目录和独立的用户级 systemd 单元。

RoboTwin Easy / Hard 的仿真器另有 `--target robotwin-installation`。把官方安装目录中的 `runtime-assets.json` 和 `background_texture.zip.revision` 原样放入 `layer/`。此目标只复制两个文件，保留镜像内 Git 源码目录的所有者。使用原生解释器、正式只读素材挂载验收镜像时，给 `scripts/validation/verify_evaluation_scene_coverage.py` 同时传入布局、解包目录和 `--robotwin-simulator` 指定的仿真器源码目录。检查会逐项运行固定协议的原生身份预检。

### 一起发布辅助服务

站点发布配置的 `releaseWorkloads` 登记每个随主发布切换的辅助容器。每项给出所用 `consumers` 集群的零基索引 `cluster`、`namespace`、`kind`、`name`、`group`、`container` 和目录中的 `role`。支持 Deployment 和 StatefulSet 的普通及初始化容器。同一角色可以同时服务主应用和多个辅助容器。 对实际停用的零副本服务登记 `suspended: true`。更新和回退都核对副本数和所属 Pod。

宿主独立服务可在同一份 `releaseWorkloads` 中登记 `kind: ComposeService`，提供 `project`、`service`、固定容器名 `name`、角色 `role`、Compose 文件绝对路径 `file` 和其字节摘要 `fileSha256`。每份定义管理一个服务，`image` 从 `SIM_PLATFORM_RELEASE_IMAGE` 读取。同目录的 `.env` 只存这一条完整的摘要地址，供宿主重建时使用。发布器按宿主只读地址启动服务，核对 Compose 所有权、配置摘要、健康状态和 Docker 镜像 ID 后更新该恢复文件。回退同步恢复容器与文件。可用 `waitSeconds` 指定服务就绪时限，默认 600 秒。

宿主重新启动时，以相同的站点配置和 `docker/<项目>/<服务>` 键执行 `host-service start`。它从持久化的 `.env` 重新拉起服务并校验运行身份。`host-service check` 读回现有容器。需要持续监护的 systemd 服务在启动前检查数据盘和挂载目录，随后以 `watch` 监视本次启动的容器 ID，在 `ExecStop` 使用 `stop` 和同一运行记录。每个 unit 使用自己的记录文件。发布和恢复通过 Compose 定义旁的文件锁串行进行，发布期间替换容器时，上一轮监护退出只会停止自己记录的容器。

```bash
python3 "$release" host-service --site "$site" --consumer "$service_key" start
python3 "$release" host-service --site "$site" --consumer "$service_key" check
python3 "$release" host-service --site "$site" --consumer "$service_key" watch --receipt "$unit_runtime/compose.json"
python3 "$release" host-service --site "$site" --consumer "$service_key" stop --receipt "$unit_runtime/compose.json"
```

登记容器从节点预装镜像迁到正式库时，发布器会在同一次 Pod 模板更新中把 `Never` 改为 `IfNotPresent`。节点上已有相同摘要时直接启动，缺少摘要时从正式库拉取。`Always` 策略继续生效。发布记录保存实际镜像和拉取策略，回退到历史预装镜像时可恢复原策略。

离线导出会先核对所选槽的镜像职责与摘要，再核对已记录的主服务配置、镜像绑定和辅助服务的独立 Helm 修订。辅助服务的新恢复快照另记所属主修订与服务名。旧档只核对当时已有的证据。若不同站点的修订号和镜像相同，单靠账本无法确定站点归属，恢复前仍要核实备份来源。任何核对失败都应保留整组文件，避免跨站点或跨修订拼接。

工作站在发布器配置中设置 `bootstrapPrimary: true`，需要离线恢复的辅助服务在 `releaseHelm` 条目中设置 `bootstrap: true`。发布器按每个服务实际验收的 Helm 修订保存完整 values、渲染清单和内容摘要。副本数、访问控制、模型资格和工作路由随发布槽一同恢复。凭据由原站点的 Secret 恢复流程提供。备份 `releases.json` 以及两个修订各自的 `observed-rNN.json` 和 `helm-rNN.json`，即可离线取回主服务与辅助服务的启动配置。

```bash
ledger=/mnt/data2/sim-platform/site/release-images/releases.json
consumer=0/sim-workbench/workstation
python3 "$release" bootstrap "$ledger" --consumer primary --slot current --format values
python3 "$release" bootstrap "$ledger" --consumer primary --slot rollback --format manifest
python3 "$release" bootstrap "$ledger" --consumer "$consumer" --slot current --format values
python3 "$release" bootstrap "$ledger" --consumer "$consumer" --slot rollback --format manifest
```

把这些容器的正式地址写入本次 Helm values 的 `releaseWorkloadImages`，键依次由集群索引、命名空间、工作负载种类、名称、容器组和容器名组成，用斜线连接。首次接管时，发布器读取并保存原模板中的固定摘要。同一工作负载的镜像字段一起更新，遇到并发修改时保留待发布记录。发布验收逐容器核对就绪 Pod 的所有者和实际 imageID。整套回退读取原修订的辅助清单。按独立流程部署时，使用同一份辅助镜像映射更新相应工作负载，再执行 `confirm`。

宿主连接器和恢复工具可按工作负载读取现役或回退槽的容器镜像。此命令从本地的发布清单、该修订的 `observed-rNN.json` 与 `workloads-rNN.json` 取出当时已验收的容器，核对完整正式地址和角色摘要。

```bash
workload=0/sim-launch-preview-identity/StatefulSet/launch-preview-identity
python3 "$release" workload-bindings --site "$site" --slot current "$workload"
python3 "$release" workload-bindings --site "$site" --slot rollback "$workload"
```

独立 Helm 部署通过 `releaseHelm` 加入站点发布。每项登记消费者集群索引 `cluster`、`namespace`、`release`、该集群的 Helm 命令数组 `helm` 和此命令能读取的项目 chart 路径 `chart`。命令需要支持通过标准输入读取 values。保留 Web、已冻结 API 和编排器的站点可登记 `suspended: true`，此状态要求两个业务 Deployment 的期望副本数均为零。

主发布 values 的 `releaseHelmValues` 按 `集群索引/命名空间/发布名` 登记每个辅助部署的 `images` 和完整 `clusterConfiguration`。每个部署在自己的数据库检查模型选择。部署完成后读回原命名空间的配置、工作负载、实际镜像和副本。发布器把每个辅助 Helm 修订记入 `stateDirectory/helm-<站点修订>.json`，整套回退时使用该修订执行 Helm rollback。独立修改的服务配置需要先与站点发布记录核对，然后再继续切换。 历史发布按该次 Helm 修订实际登记的消费者验收。之后首次加入的服务使用接管前保存的配置恢复，新的正式发布须覆盖当时登记的全部服务。

## 备份和恢复旧镜像

对需要长期恢复的备份，在停写或存储快照上使用归档工具。它将镜像层复制到独立磁盘，逐个验证 SHA-256 后生成不可覆盖的索引。恢复过程依据原仓库名、标签、digest、索引子项与镜像层重建可独立运行的 Distribution 数据目录。

```bash
python3 scripts/dev/archive_release_images.py capture --source "$FROZEN_STORE" --archive "$BACKUP_POOL" --index "$POINT_INDEX"
python3 scripts/dev/archive_release_images.py restore --archive "$BACKUP_POOL" --index "$POINT_INDEX" --target "$NEW_STORE" --ref "$ORIGINAL_REPO_DIGEST"
```

在隔离恢复环境用只读 Registry 打开 `NEW_STORE`，将恢复节点中原私库名称的 mirror 指向该端点。原模型身份、数据库和已保存计划保持可读。只有完成独立恢复读回、确认所有在线和离线消费者都有替代来源的旧仓库才可退役。同一定时器每周最多为各库实际清理一次无引用层。待发布清单、活跃连接或近一小时的上传会推迟清理。作业只暂停对应写端，完成后重新读回标签和摘要。[Distribution 垃圾回收](https://distribution.github.io/distribution/about/garbage-collection/)

### 准备独立节点的磁盘和基础镜像

在同一工作站演练恢复时，把演练节点的 kubelet 暂存、containerd 镜像目录，以及供任务批量读取的对象存储工作卷放到独立于原站 etcd 的物理盘上。data1 存放原站 etcd 和离线恢复材料，本机可在 data2 建立演练的独立可写副本。用 `findmnt -T` 和 `lsblk` 核对宿主源目录及父磁盘，再在容器内用 `stat -Lc '%d:%i'` 核对 kubelet、containerd 和对象服务实际挂载的目录。迁移对象服务前后，从业务 API 读回同一桶的完整版本清单，比较键、版本号、大小、ETag 和当前版本标记。现场出现过同盘读取已限制到 32 MiB/s、原 etcd 仍失租的情况。[原节点的磁盘观测记录](../validation/single-node-k3s-etcd-20261129.md)

r45/r44 的恢复索引登记了 k3d 节点镜像、K3s 基础包、Gateway API 安装器、Helm、GPU 恢复工具、etcd 与运行时盘启动检查，以及工作 Pod 使用的对象存储 Service。两槽业务演练使用索引 `490600352d41…`。随后更新了 GPU 恢复工具和 etcd 启动检查，其余 11 项一致。新索引的 13 个文件已逐一读回。以下命令在工作站校验恢复材料，将顺序读取 data1 的速率限制在 4 MiB/s。

```bash
set -euo pipefail
cd /mnt/data1/sim-platform-backups/sim-registry-auxiliary-20261202/release-bootstrap
digest=f24c31e4529a2c6cdcb3e4bebad526c8f68ac0f953798ce0d25449e28f34ae6e
index="r45-r44/node-inputs-$digest.json"
printf '%s  %s\n' "$digest" "$index" | sha256sum --check --strict
python3 - "$index" <<'PY'
import hashlib, json, sys, time
from pathlib import Path

index = json.loads(Path(sys.argv[1]).read_bytes())
entries = [index[k] for k in ("ledger", "infrastructure", "chartInstaller", "chartInstallerImage")]
for entry in [*entries, *index["releaseInputs"].values()]:
    path = Path(entry["path"]).resolve(strict=True)
    if not path.is_relative_to(Path.cwd()) or path.stat().st_size != entry["bytes"]:
        raise SystemExit(f"{path} 的文件路径或大小不符")
    digest = hashlib.sha256()
    size = 0
    start = time.monotonic()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024**2), b""):
            digest.update(block)
            size += len(block)
            time.sleep(max(0, size / (4 * 1024**2) - (time.monotonic() - start)))
    if digest.hexdigest() != entry["sha256"]:
        raise SystemExit(f"{path} 的文件摘要不符")
    print("OK", entry["path"])
PY
```

首次启动时，将索引中 `infrastructure` 和 `chartInstallerImage` 对应的两个归档放入恢复节点的 K3s `agent/images/` 目录。前者提供 CoreDNS、pause、local-path provisioner 和 NVIDIA device plugin，后者提供原站使用的 `rancher/klipper-helm`。隔离节点已用该安装器完成 `kube-system/helm-install-gateway-api-crd`，逐一核对了与原站一致的 10 个 Gateway API CRD。将正式 Registry 域名登记到恢复网络的 DNS 或节点启动配置中，重启节点后复核域名、TLS 证书和按摘要拉取。

创建恢复节点时，按索引中 `releaseInputs.readOnlyInputs` 的 6 组 `source` 和 `target` 添加 Docker 绑定 `--mount type=bind,src=<source>,dst=<target>,readonly`。本机这六个目录都位于 `/dev/sda1`。其中 `prepared-generation-1130` 供 `sim-step3-paired` 的 API 和 orchestrator 使用。按 `pairedClaim` 恢复 PV 和 PVC，将节点亲和性设为恢复节点，卷绑定引用恢复站点新建的 PVC UID。该输入的 6 份封存记录覆盖 251,572 个文件，校验依赖原文件的 inode 和 ctime。送入任务前，在两个 Pod 内分别核对只读挂载标志、设备和 inode，并验证全部封存记录。

若恢复过程中 Pod 被重新创建，通过控制器、PVC/PV UID、底层目录和实际镜像摘要确认数据仍属原卷。本次重启后重新核实了 2 个 PostgreSQL 卷和 3 个对象存储卷，核对了冻结时的 5,668 条对象版本记录，按版本号实际下载了其中 10 个对象，并从两份数据库重新核对了成员关系和迁移记录。

### 在空 k3d 节点恢复 GPU 运行时

工作站的 GPU 恢复包与业务镜像分别保存在 data1。包中的 ELF 加载器、glibc、NVIDIA 工具、驱动库和 CDI 规格都有独立 SHA-256。工具逐一核对包内普通文件的实际目录、权限和内容。额外分配的驱动挂载可以是符号链接，其目标必须存在。

恢复工具只支持原独占池。登记前和写入后都核对节点的 `capacity` 与 `allocatable`，存在非零共享卡或 MIG 分区时拒绝确认。
新站同一任务双容器共享设备须单独验证，不能借用此流程登记为独占卡。

先分配已登记的物理设备，并读取目标 Docker 容器的完整 ID 和 Kubernetes Node UID。在目标节点登记原独占池 `execution.sim-platform.io/gpu-sharing=exclusive`。用 `nvidia-smi --query-gpu=name --format=csv,noheader` 读取设备型号，把名称中的空格换成连字符后写入 `nvidia.com/gpu.product`，例如 `NVIDIA-GeForce-RTX-4090`。运行下列命令恢复用户态文件并读取 containerd 的 `runtimeHandlerReady`。若为 `false`，先在空恢复节点运行 `docker restart "$K3D_CONTAINER_ID"`，等同一 Node UID 就绪，重跑命令核对处理器已加载。再恢复原登记的 NVIDIA device plugin DaemonSet，等其滚动更新完成，用同一命令加上 `--plugin-image "$PLUGIN_DIGEST_REF"` 核对当前控制器修订下的就绪 Pod、实际镜像、kubelet 注册的 UUID 和显存。工具根据实测结果补全数量、显存和共享策略标签。[k3d GPU 恢复工具](../../scripts/dev/restore_k3d_gpu_runtime.py)

```bash
python3 scripts/dev/restore_k3d_gpu_runtime.py "$GPU_BUNDLE_INDEX" \
  --sha256 "$GPU_BUNDLE_SHA256" --container-id "$K3D_CONTAINER_ID" --node-uid "$K8S_NODE_UID"
```

r45/r44 的索引位于恢复盘的 `release-bootstrap/infrastructure/workstation-gpu-runtime/index.json`，SHA-256 为 `f5518b5cfe50f7acbefc96df5c6f6c3964af51d8fb8e0ad98e2fead277ae8cab`。在上述节点恢复索引中读取 `releaseInputs.gpu.path`，该文件登记了离线工具的路径和摘要。在该次空节点演练中，29 个文件共 350,628,615 字节。设备插件登记的两张卡与实际 GPU UUID 一致，每张实测 24,564 MiB，两个发布槽的 GPU 配置均通过原调度器的容量校验。

### 在空节点准备模型任务

先启动数据库、对象存储、API 和 Web。工作站的工作 Pod 通过短名 `launch-preview-objects` 读取按版本签名的输入。主站与工作 Pod 位于不同的命名空间，恢复时还要从 `release-bootstrap/infrastructure/worker-object-service.json` 恢复原有的 `ExternalName` Service。从工作 Pod 核对短名和完整服务名都能访问本恢复站点的对象存储，再用真实任务读回数据。

按执行配置准备 worker、输入初始化器和组合模拟器的镜像，然后开放对应任务。工作站首次从正式库拉取并解包 5.22 GB 的 LIBERO 镜像实际耗时 15 分 11 秒，该模型的启动预算为 10 分钟。在准入前完成镜像准备后，节点使用相同摘要和原业务预算完成了成员任务，读回了 4 张带版本号的结果图。

要提前准备整个主站，可从已验收的发布槽读取所有固定引用。以下命令在目标 k3d 节点通过常规 CRI 拉取并逐个核对摘要。设置 `slot=current` 或 `slot=rollback` 选择组合。r45 和 r44 的主站各有 160 个镜像字段，分别引用 21 个不同的镜像。

```bash
set -euo pipefail
python3 "$release" bootstrap "$ledger" --consumer primary --slot "$slot" --format bindings |
  jq -er '.[]' | sort -u |
  while IFS= read -r ref; do
    docker exec "$K3D_CONTAINER_ID" crictl pull "$ref"
    docker exec "$K3D_CONTAINER_ID" crictl inspecti "$ref" |
      jq -e --arg ref "$ref" '.status.repoDigests | index($ref) != null' >/dev/null
  done
```

## 工作站正式发布与回退

2026-12-05 20:51（北京时间），原节点接受 r45，r44 成为唯一回退版。每版启用 26 个角色，两套清单共用 25 个摘要，只有 Web 不同。r45 使用 `web:r45`，r44 使用 `web:r35`，标签中的数字表示该内容首次发布的修订。两套清单共引用 26 个正式仓库、27 个标签。主站 160 处镜像字段、10 套辅助 Helm 的 64 处字段、42 处独立容器绑定以及 17 项模型资格均已核对。发布后读回了原站 10 个指定 S3 对象版本，并恢复了各站原有的接单设置。[两套发布清单](../../config/kubernetes/images/workstation-release.json)

原站在 r45 和 r44 各完成主站 15 条、辅助站 3 条业务路由。12 月 5 日 21:21，所有者恢复了当次启动的 OIDC 接收器，21:23 本机 Chrome 打开成员工作台，身份库记录事件 `40870`，HTTP 200。12 月 6 日 06:04 原节点重启，接收器的内存被清空。08:11 访问工作台时返回 503。所有者再次完成恢复后，新代理于 09:11 启动。09:15 本机 Chrome 通过本人账号进入工作台，读到 113 次运行中的 105 次已完成记录。身份库新增 `workbench-overview` 事件 `42854`，HTTP 200。该事件晚于浏览器打开前的水位 `42819`，关联本次接收器和代理。[OIDC 灾备接收器](#oidc-灾备接收器)

隔离节点启动时仅有 4 个基础镜像，12 个通往旧库和候选库的地址均被屏蔽。r45 和 r44 各从正式库核对了全部 26 个角色的摘要，并在各自的发布配置下完成主站 15 条、三个辅助站各一条真实业务。两版在原站和隔离节点合计 72 个独立的任务、Pod 和执行记录，按版本读回 108 份结果文件，共 10,532,629 字节。10 套辅助部署在两版均从实际 Web Pod 读取首页及所引用的静态资源。隔离站的 OIDC 接收器使用演练专属凭据验证内存交接、HTTPS 和授权跳转。回执为 `whole-site-business-executions.json` 和 `whole-site-cold-current-and-rollback.json`。

隔离站首次下载了 PostgreSQL、SeaweedFS、控制面和 Web 镜像。从节点移除 r44 专用 Web 缓存后，主站从本地 Helm 修订 3 回退到修订 2，新 Pod 重新从正式库下载了 r44 Web。两个辅助站也实际回退到修订 2，配对站点从修订 4 回退到修订 3。回退后核对全部 5,668 条原对象版本记录，并按版本号下载其中 10 个对象。对应回执为 `cold-native-image-pull-history.json` 和 `cold-object-versions-after-rollback.json`。

旧端口原先列出 96 个仓库，其中 14 个为空、11 个只供备份恢复，其余 71 个仓库存放业务、实验和历史镜像。两槽演练结束时，正式库有 26 个仓库、39 个标签和 27 个不同摘要。07:58 移除了指向相同内容的 12 个旧标签和 7 个宿主别名。集群与宿主的两个正式读端随后均列出 26 个仓库、27 个标签。每个读端按标签和摘要共读取 54 次 manifest，12 个旧标签均返回 404。

12 月 6 日 09:22，三个登记节点均已移除旧库配置，并用 CRI 从正式库按摘要拉取了 `control`。旧端口 `15444/15445` 随后关闭。逐文件核对后移除了旧在线库的 4,307 个文件，其中独占磁盘块 80.95 GiB。09:26 本机 Chrome 重载成员工作台，身份库记录新的 HTTP 200 事件 `42898`。随后复核了业务库、成员映射及九个启用辅助站的接单设置，并从原业务 API 按版本号读回 10 个对象，65,994 字节均与迁移前的 SHA-256 一致。

候选库和正式库分别回收了 445 个和 97 个无引用文件，另释放 30.38 GiB。正式库保留的 59 个清单和 848 处配置或镜像层引用全部可读，候选库的标签、清单和镜像层均已清空。旧库与这两个库合计回收 111.33 GiB。

三个登记节点分别清除了 43、1 和 303 个过期镜像引用，清单内的 347 个引用在 CRI 复查中均已消失。三个节点合计移除 312 个节点本地镜像 ID。旧别名与现役镜像共用 ID 时，只移除已核对的别名，并重新读取保留的正式摘要。三套集群共 165 个 Pod 或工作负载模板、19 个 Compose 服务及 72 条原引用均已核对，旧库和候选库在运行配置中的引用数均为零。

宿主已退役 19 个正式服务接管前的副本、25 个历史容器和 15 个旧镜像引用，原业务数据卷均已保留。三台临时演练节点、六个专用 Docker 卷及其网络也已退役。逐文件清单覆盖三个镜像缓存目录中的 226,991 项，以及两个演练临时目录中的 1,164,405 项，五个目录均已清空。清理前这些目录的单链接普通文件占用 333.00 GiB。11:10 完成后，再从原站读取 10 个指定对象版本，核对业务库、成员关系和九个辅助站的接单设置。11:12 本机 Chrome 加载了原成员工作台及最近运行记录，身份库记录事件 `43254`，HTTP 200。[原节点磁盘观测](../validation/single-node-k3s-etcd-20261129.md#12-月-5-日工作站启动设置)

data1 的 OCI 归档覆盖全部 71 个旧仓库、202 个原标签、176 个 manifest 和 689 份配置及镜像层，共 86,883,180,227 字节。独立恢复读回覆盖 31 个历史恢复点的 114 条引用和 21 条辅助引用。另从 data1 的 08:00 原生 K3s 快照，在仅有回环网络的内存环境恢复了 etcd 成员和引导证书。恢复后的 API 通过就绪检查，读回的原节点、身份命名空间、OIDC StatefulSet 的 UID 和正式 Web 镜像摘要均匹配。快照 SHA-256 为 `bbd5416395b24d209c9c03e675a7aa3ec72d587f16b39d65b05ff9d190003a2b`。

三个辅助站点共 5 个对象存储目录已预复制到 data1，合计 1,137 个文件、229,470,615,345 字节。源、目标逐文件元数据匹配，索引完整读回，较大的数据卷分别抽取头、中、尾各 64 KiB 校验。范围和逐文件清单见 `verified-auxiliary-volume-precopy.json`。切换时取得三个辅助站点的数据库快照，补齐 96 个卷文件共 6,962,090,664 字节。三个站点的接单开关分别在 12.696 秒、13.105 秒和 10.694 秒后恢复原设置。各站对象版本数见 `cold-original-authority-deltas.json`。

### 2026-12-05 原节点续迁恢复点

在原机空闲时续迁，按原节点、冻结输入和完整模型复验。所有模型发布仍从正式发布器进入。12 月 5 日 11:17（北京时间）制作 r42 现役、r41 回退、r43 预留时的恢复点。主站和 9 个启用的辅助站点逐项核对任务、上传与原准入开关，另一个辅助站保持暂停。从全部准入关闭到逐站读回原设置用时 14.8 秒。

业务库和身份库在同一短暂写锁窗口导出 PostgreSQL 事务快照，并在原单成员 K3s 生成原生快照。data1 上的 K3s 快照有 76,628,000 字节，SHA-256 为 `ce8e84dd2bd7dfccc61da5d67a7d967b7d356897469dac36e89a2c82e06cd823`。隔离还原后的 API 就绪，原节点、身份命名空间、OIDC 接收器的 UID 和 Web 镜像摘要均匹配。两份数据库在独立 PostgreSQL 实例分别通过 164 项和 161 项检查。

主业务桶先限速补齐 36 个变更文件，共 4,350,080,216 字节。快照前后对象版本目录相同。data1 上的预复制文件从尚未部署业务的演练目录同盘移入独立恢复目录，生产源卷持续提供服务。后续可写冷启动演练应另建工作副本。1,401 个卷文件中完整比对 952 个，其余 449 个大数据文件比对头、中、尾各 64 KiB。使用只读原始卷、临时写入区及仅回环联网的 SeaweedFS 恢复原生 filer 元数据后，4,497 个版本的完整目录摘要匹配，版本字节合计 245,572,087,800。通过 S3 按版本号实际下载的 10 个对象与原 SHA-256 一致。

data1 的独立清单位于 `sim-platform-backups/sim-owner-invite-registry-cutover-20261202/resume-r42-1796440659/independent-recovery.json`，SHA-256 为 `bd4aa954544e3ecc33ca885dfd7a6872cb23565490e1478fec3ea48d09a2e7a0`。逐项读回记录和原准入设置在同一目录。

### r44 预留与原节点 etcd 冷迁

本节是 r43 在用、r42 回退期间的恢复记录。旧版本、设备名和操作窗口仅供原站复查。

11:54 和 11:56（北京时间）控制器两次失租，原节点重启计数由 102 增至 104。失租前一次 etcd 请求耗时约 8 秒。12:21 读回时计数已达 110。从 r43 正式切换结束到此次读回，内核没有记录新的 SATA 复位、块 I/O 或 ext4 错误。业务和身份数据仍由原节点提供，正式和辅助站点保持各自原有的接单设置。data1 上已复制 108 个独立的演练卷文件，共 15,650,538,892 字节，后续传输可以从该进度继续。

data1 独立临时目录的四轮测试共执行 1,280 次同步写。8 KiB 顺序追加的 P99 在 1.926–3.215 毫秒之间，16 KiB 定点覆写的 P99 在 0.849–2.392 毫秒之间，两轮带有合计 32 MiB/s 的并发读写。12:03 在独立的 data2 目录生成了 76,628,000 字节的 K3s 快照，SHA-256 为 `75c3eeb9b62d56fc1d680d23a4040bce96e37f34f9c3f6027f332947d1385b7b`。从该盘单独恢复后，API 就绪，原节点、身份命名空间和 OIDC 接收器的 UID 匹配，Helm 中 r43 已部署、r42 已被替换。data2 恢复目录为 `sim-platform/site/k3s-state/registry-migration-recovery-20261205`。该目录和已登记的恢复凭据由 root 专用。

12:35 至 12:37（北京时间），管理员在原机执行冷迁。停单后生成的 data2 快照 SHA-256 为 `c0a8bfe0f3c352427dd7b63b075c327683c57b2f9c77d1e0d40b81da0431df40`。同一 K3s 节点于 12:36:28 启动，业务数据库、身份目录和对象存储读回通过，12:37:21 恢复各站点原有的接单设置。现场回执为 `etcd-cold-window-1796445345-f4eff6a9.json`。同一份停单快照随后在仅回环联网、无交换空间的空内存卷中完成独立还原。新启动的 API 可读回原节点 UID、身份命名空间、OIDC 控制器、Web 镜像及 r43 现役和 r42 历史 Helm 记录。回执为 `etcd-data1-window-restore-1796445345-f4eff6a9.json`。

宿主机的 systemd 持久挂载将 `/mnt/data1/sim-platform-etcd-workstation` 绑定至原 K3s 状态目录的 `control-plane-ssd`。从运行中的原 K3s 进程查到，其打开的 `member/snap/db` 和当前 `member/wal/*.wal` 均在 data1，文件系统 UUID 为 `1928cad7-e993-4487-b912-8b32d57d9c2e`。原节点 UID 为 `77a72256-4863-41a6-b8ec-91a6571ac2e9`，磁盘守卫、etcd leader 和 API 就绪检查通过。现场回执为 `data1-original-post-move-identity.json`。随后的四分钟采样中，API 23 次检查全部就绪。568 次 WAL 同步和 358 次后端提交的 P99 直方图桶上界均为 8 毫秒，未观察到控制器失租、节点重启或新的 SATA、块设备和文件系统错误。

12:58:58，原节点记录了一次 1.497 秒的 WAL 同步。12:59:07 调度器和控制器管理器续租超时，随后控制器失租。Docker 记录该节点以状态 1 退出，13:01:14 再次启动。同期内核没有记录 SATA 复位、块 I/O、ext4 或 OOM 错误。重启后一次 12 秒采样测得系统盘读取 282.3 MiB/s，同机独立的 `mxf-benchmark-work.scope` 中一个策略进程同期读取 3,364.2 MiB。该采样在失租之后，不能据此确定失租根因。恢复后五分钟的 32 次 API 检查全部就绪，827 次 WAL 同步及 447 次后端提交的 P99 桶上界均为 16 毫秒。现场回执为 `data1-original-first-restart-diagnostics.json` 和 `resume-r42-node-data1-post-restart-1796446966587233451.json`。

13:19:37 和 13:43:57 原节点再次失去控制器租约。第二次失租附近，四秒采样窗口内系统盘平均刷盘延迟最高 145.5 毫秒，data1 最高 1 毫秒。第三次失租前，两次本机 etcd 事务超时。仅提高原 K3s 进程组的 I/O 优先级仍出现失租，重启后已读回默认优先级。13:51 再次核实，原节点 UID 相同，打开的数据库和 WAL 均在 data1，冷迁以来内核未报告新的 SATA 复位或文件系统错误。逐次记录见 `data1-second-original-restart-and-storage.json`、`data1-original-post-move-identity-after-third-return.json` 和 `workstation-sata-diagnosis-data1-third-return.json`。

14:11:01 控制器第四次失租。在此前一分钟，原 K3s 的内核栈采样记录到 397 次等待换入页面，同一秒最多 30 个线程。宿主交换文件位于系统盘 `/dev/sdd2`。对该盘公开二进制文件的一次 4 KiB 直接读取耗时 16.748 秒。该次失租前，data1 演练目录独立同步写的观测仍正常。14:12:07 原节点重新启动后，从实际打开的文件再次核对 etcd 后端和 WAL 均在 data1。逐项证据见 `data1-root-latency-original-stability.json` 和 `data1-original-post-move-identity-after-fourth-return.json`。

14:15 在原节点的启动组和 K3s 服务组禁用交换。随后 38 分钟内，辅助站 `sim-local-k3s-1125` 成功完成了原登记模型的真实推理，验收结果封存且 Pod 已回收。同时系统盘的一次 4 KiB 直接读仍耗时 15.447 秒。236 次 API 就绪请求全部成功，其中 233 次同时取得完整的控制器、内核和 etcd 样本。未出现新的失租或线程换页等待。首个连续观测窗口记录了 6,666 次 WAL 同步和 4,744 次后端提交，两者的 P99 均在 32 毫秒桶内。

14:53 排空主站和 9 个启用的辅助站，取得 data2 新快照，随后受控重启同一容器。新 K3s 进程从启动钩子取得两个交换限额，打开的数据库和 WAL 均在 data1。原节点 UID、36 个控制器及原有的 38 个就绪副本、业务与身份数据库、10 个指定版本的对象均核对通过。14:55:51 各站恢复原有接单设置。回执为 `data1-control-swap-load-proof.json` 和 `data1-control-swap-startup-window.json`。[工作站启动设置](../validation/single-node-k3s-etcd-20261129.md#12-月-5-日工作站启动设置)

15:25:26，配对模型准备输入时，原节点发生冷迁后的第五次失租。故障前的采样中两个控制组交换用量均为零，35 个线程栈样本正等待文件缺页，最多有 28 个 K3s 线程同时阻塞。该进程当时只映射了镜像内的 `/bin/k3s` 和 data1 上的 etcd 后端库。配对尝试已取消并回收，未取得资格回执。`sim-resource-catalog` 在此之前已完成真实推理并封存结果。现场回执为 `r44-step3-fifth-lease-and-file-faults.json`。

同一节点在临时目录演练了原版 K3s 的只读、不可交换内存挂载，核对完整程序并执行了版本命令。首次现场启动时，API 早于服务控制组就绪，验收程序按预案恢复了前一启动配置。第二次排空并取得 data2 快照后，原容器于 15:40:12 启动。通过进程打开的程序 inode 核实其已在内存卷运行，etcd 后端库和 WAL 仍在 data1。36 个原控制器、38 个原就绪副本、业务与身份库及 10 个指定对象版本通过读回，15:41:20 恢复各站原接单设置。回执为 `data1-k3s-memory-code-startup-window.json`。快照 SHA-256 为 `c217930fa329364e3b7e2ddfea8fca2c7817d09170dacf6b95aae676ba40eea6`。

12 月 5 日 16:20，发布器从原站业务库验明 r44 的全部 17 项登记模型。主站 10 项和三个辅助站点各 1 项按新摘要重新完成推理、封存结果并回收任务，另 4 项沿用经复核的资格。最后一次启动后完成了配对执行及 RoboTwin 的普通、预热、重叠预热和 Pi0.5 四种执行方式。发布输入的 SHA-256 为 `04885c1a6c092cd2fa28c49d38cc583bc4a9b0c4716870dba030ecaa47c00234`，回执为 `r44-all-models-qualified.json`。

15:40 启动后的前 40 分钟内，原节点无重启或失租，控制进程无换页等待。每次新建客户端的 275 次就绪检查通过 273 次，两次在 6 秒内未返回。8,068 次 WAL 同步和 6,022 次后端提交的 P99 桶上界分别为 32 毫秒和 64 毫秒。同期系统盘一次 4 KiB 直接读取仍耗时 15.25 秒。现场回执为 `data1-memory-code-load-proof.json`。

辅助站点 `sim-local-k3s-1125` 的磁盘心跳曾停在 12 月 3 日，原有的 120 秒有效期届满后，模型验收的输入请求收到 HTTP 503。已为该站恢复用户定时器 `sim-platform-workbench-local-k3s-1125-disk.timer`。它每 30 秒核对 data2 的挂载 UUID、可写对象目录和可用空间，并使用原站的专用监测账号上报。两次连续心跳均使原库准入开放，原有 100 GiB 停单、200 GiB 告警水位继续生效。现场回执为 `r44-local1125-storage-heartbeat-restored.json`。

`sim-local-k3s-1125` 和 `sim-resource-catalog` 的原库都登记了 data2。异盘恢复演练先依原记录核对数据库、角色和水位，再将隔离副本的监测目标登记为实际承载对象卷的 data1。正式 PostgreSQL 镜像在断网临时实例中执行了 26 项业务库迁移。以专用监测角色依次上报 data1 实测可用空间、缺失观测和恢复后的实测空间，数据库三次读回依次为开放、关闭、开放。临时实例已回收。回执为 `data1-auxiliary-disk-admission-native-test.json`。

复核 systemd 时发现，本机邀请签发方的回环监听套接字等待签发服务，而该服务启动时又经 `basic.target` 等待套接字。已将等待关系保留在转发服务，监听套接字可先于 `sockets.target` 建立。修改后通过 systemd 启动顺序检查，三个原服务实例保持运行，使用原 CA 验证发现端点得到 HTTP 200。回执为 `r44-invitation-issuer-socket-order.json`。

本次维护入口 `operations/run-etcd-data1.sh` 按现场 r43、r42 和已预留 r44 校验版本。`check` 只读，`rollback` 会停单并将届时最新的 etcd 成员冷拷回原盘。切换工具索引位于 data2 的 `sim-platform/site/ops/registry-control-move-20261205/recovery-tools-index.json`，SHA-256 为 `a1da804b539accb7a76bd9798511c61306cb77833cef2f550f91f625eee15203`。

### 原节点 SATA 检修

2026-12-04 在宿主按磁盘序列号、分区设备号和实际挂载定位了两块 GeIL R3 4TB SSD。下表使用盘身序列号末四位。Linux 盘符和逻辑端口为检修前的值，现场沿数据线确认主板丝印。

| 硬盘与用途 | 本次开机的内核记录（自 12-03 11:06） |
|---|---|
| **8518**，`ata4` / `sdd`，系统及原节点 etcd WAL | 14 次链路硬复位。12-04 09:51 一次读取返回 I/O 错误，最近一次硬复位在 10:10。上一次开机期间 `ata4` 有 131 次硬复位。 |
| **8532**，`ata1` / `sda`，containerd 及隔离输入 | 2 次链路硬复位。12-03 19:53 一次读取返回 I/O 错误。 |

两个端口均记录了物理链路就绪状态变化和 10b 到 8b 的解码错误。四块盘从 UDisks2 刷新读取时均为 40 °C，SMART 总体状态通过，重映射计数、已报告的不可校正计数和 UDMA CRC 计数均为 0。四个 ext4 分区的错误计数也为 0。现有证据将这两次读错误定位到 SATA 传输路径，具体部件仍需交叉验证。现场明细见 `workstation-sata-diagnosis.json`。[Linux libATA 错误说明](https://docs.kernel.org/driver-api/libata.html#ata-bus-error)

14:33:06，etcd 的一次 WAL 同步耗时 10.10 秒。15:24 至 15:36 连续采样 12 分钟，72 次 API 就绪检查有 2 次失败。仅在同一 etcd 进程内取计数增量，2,543 次 WAL 同步的 P99 桶上界为 128 毫秒，1,353 次后端提交的 P99 桶上界为 512 毫秒。15:35:15 的系统盘采样中，刷盘平均等待 4.785 秒。3 个控制器续租超时，15:35:22 原节点发生第 50 次重启。该窗口内核没有新增 SATA 硬复位或块 I/O 错误。15:38:02 又出现一次 4.23 秒的 WAL 同步，15:38:22 发生第 51 次重启。

同一窗口内，系统盘 17.07 GiB 读取中有 16.77 GiB 计入 `user.slice`。可见的 `codex` 进程在所有设备上的读取为 27.41 GiB，单个文件对系统盘读量的贡献尚未确定。检修后先在低负载下复核，再在正常工作负载下验证刷盘与续租。逐次采样见 `workstation-sata-observation.json`。三份诊断及复查工具已在 data1 逐文件读回，位置和摘要见 `workstation-sata-handoff.json`。同盘 08:00 原生快照也已重新计算 SHA-256，与此前实际恢复到隔离 K3s 的记录相同。

1. 在维护窗口排空正式和辅助站点的任务、上传及宿主独立 GPU 作业，核对 data1 恢复点，然后正常关机，关闭电源并拔下交流电源线。
2. 按序列号找出上述两块盘。拍照标记原端口，逐块用良好的 SATA 数据线替换原线，并检查两端接头。检查 SATA 供电接头是否松动、变色，两块盘是否共用转接头或松动的支线。需要替换供电线时，使用与该电源型号匹配的原厂线材。[MSI PRO Z790-P II 接口图](https://download-2.msi.com/archive/mnu_exe/mb/PROZ790-PII.pdf#page=34)
3. 记录换线、端口变化及开机时间。先按序列号和文件系统 UUID 复核磁盘与 WAL 绑定，再检查新启动后的 SATA 错误、原节点重启数、API 就绪及同一 etcd 进程内的 WAL 和后端提交延迟。etcd 官方排查慢盘时采用的 P99 参考值是 WAL 同步低于 10 毫秒、后端提交低于 25 毫秒。若链路错误复现，按盘逐次换到确认可用的空闲端口、独立供电支线，以确定故障跟盘还是跟端口或供电。[etcd 磁盘延迟说明](https://etcd.io/docs/v3.6/faq/)
4. RoboDojo Pi0.5 seed2 已按原冻结输入取得第 40 份验收。12 月 5 日原节点先后接受 r43、r44。后续版本与回退演练以两槽清单、业务输出读回及隔离节点的实际回退回执为准。[工作站发布进度](#工作站正式发布与回退)

工作站的 `operations/observe_storage_links.py` 支持 `inspect after-service` 和 `watch 12 after-service`，检修后按真实挂载重新定位磁盘，结果另存。设备主动短自检需本机管理员在 Ubuntu「磁盘」的「SMART 数据和自检」中授权。本次现场结果来自已刷新读取的 SMART 属性。

### 主机重启后的历史容器

12 月 4 日清理前，宿主有 73 个容器，其中 24 个运行、49 个停止。按容器 ID 对照原登记，停止的包括 19 个正式服务接管前的副本、25 个历史存储容器、3 个 K3s 节点和 2 个实验站 Dex 身份服务。3 个节点中有 2 个用于较早的镜像仓库演练。逐容器归属见 `host-stopped-container-owners.json`。

已用原镜像在仅回环联网的临时副本中核对 11 个 PostgreSQL 数据库的 1,637 张表和 185 个序列。另从 13 个 SeaweedFS 服务停机时的 filer 元数据读回全部 6,092 条对象版本记录，逐条比对键、版本号、最新标志、删除标记和大小。索引登记的数据共 96,717,339,469 字节。第 25 个容器与现役对象存储共用同一个卷，已核对路径、设备和 inode。原机上的两项根存储服务仍由发布流程管理。两槽业务与恢复验收通过后，按原容器 ID 复核了停机状态和挂载，退役了这 25 个容器并保留了持久卷。

逐项回执见 `stopped-drill-native-readback.json`。原始机器发生故障时，可在 data1 的 `/mnt/data1/sim-platform-backups/formal-etcd-system-disk-20261202/native` 找到本次增量 `registry-release-delta-67f7457b87cca294919485e5efd223aa58dffea2777492f478d8ab983fc2b404.tar.gz`。包内 `manifest.json` 记录基包、上一增量和每个文件的 SHA-256，按基包到最新增量的顺序恢复站点工具与回执。

2026 年 12 月 2 日首次清理时，宿主 `docker images` 从 360 行降至 76 行。逐项保留理由见工作站 `.local-data/maintenance/image-retirement-20261202/retention-reasons.json`。随后各版的配置与验收回执保存在 `.local-data/maintenance/registry-promotion-20261202/` 和 `.local-data/maintenance/registry-cutover-20261202/`。

12 月 6 日最终盘点时，宿主 `docker images` 有 48 行、47 个不同镜像 ID。25 行缓存现役角色，`oidc-recovery` 已由 K3s 节点的 containerd 拉取。其余 23 行分别是 10 个已登记的本机构建输入、4 个离线依赖和 9 个上游或基础设施引用。宿主 `docker ps -a` 有 26 个容器，23 个运行，3 个已停止。停止的是两个暂停站点的 Dex 服务和一个另行登记的恢复节点。最终明细见 `workstation-inventory-complete.json`，33 份退役回执的 SHA-256 汇总在 `whole-site-registry-retirement-complete.json`。

工作站发布配置已移除旧宿主仓库地址。用该配置实际执行了一次发布器 `sweep`，两套发布清单的 SHA-256 与执行前一致。正式库仍为 26 个仓库、27 个标签，候选库为零。每日保留任务已启用，实际执行及定时器读回见 `final-scheduled-retention-after-withdrawal.json`。


### 重建宿主的两个 K3s 存储绑定

分别从[绑定挂载模板](../../config/kubernetes/k3d/host-storage.mount.in)生成一个单元。
将 `@STATE_ROOT@` 替换为实际 data2 上的 `site/k3s-state` 绝对路径。运行时单元的
`@SOURCE@` 为 data3 上的 `sim-platform-k3s-runtime/containerd`，`@TARGET@` 为状态目录的
`agent/containerd`。输入单元的源为 data3 上的 `sim-platform-isolated-inputs`，目标为状态目录的
`isolated-inputs`。先核对两块盘的 UUID、目录和现存挂载，再用 `systemd-escape --path --suffix=mount "$target"`
生成各自的文件名。安装在 `/etc/systemd/system/`，在维护窗口用 `systemctl daemon-reload` 和
`systemctl enable --now "$unit"` 启用。用 `findmnt -T "$target" -o SOURCE,FSROOT,OPTIONS,UUID`
逐项核对两个绑定，从节点执行运行时磁盘检查。恢复用的 data2 重建来源也需同步相同版本的启动检查。
