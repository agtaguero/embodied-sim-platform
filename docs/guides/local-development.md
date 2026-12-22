# 本地开发与验证

控制面运行 FastAPI/SQLite，前端位于 `apps/web/`；仿真器与模型由独立解释器启动，
控制面不导入原生引擎或加载权重。HTTP 字段以运行中服务的 `/docs` 为准。

## 安装与启动

在 Linux x86-64 的新克隆中执行以下命令，脚本会安装项目私有 Node.js 和 Python 工具链：

```bash
./scripts/setup/setup_local.sh
./scripts/run_local.sh
```

默认地址 http://127.0.0.1:8080，控制面环境 `.venv/`，数据根 `.local-data/platform/`。
`SIM_PLATFORM_PORT` 和 `SIM_PLATFORM_DATA` 可分别覆盖端口及实例目录。

全部 `/api` 接口和接口文档都需要访问令牌（单一角色）。部署方可用 `SIM_PLATFORM_AUTH_TOKEN`
注入至少 32 位的令牌；未设置时，首次启动在数据根生成仅属主可读的 `auth-token` 文件。
浏览器登录页用令牌换取 12 小时的 HttpOnly、SameSite=Strict 会话 Cookie，页面不保存令牌；
脚本可直接发送 `Authorization: Bearer <令牌>`。更换令牌即作废全部会话。
Kubernetes worker 回调使用各自 attempt 的 token，不经过此登录。
HTTP 验收脚本统一支持 `--auth-token-file <目标实例的令牌文件>`；未指定时先读取
`SIM_PLATFORM_AUTH_TOKEN`，再读取 `SIM_PLATFORM_DATA`（默认 `.local-data/platform/`）下的
`auth-token`。隔离实例或远端验收须选择对应实例的凭据；令牌不作为命令行明文参数或报告字段。
JSON、媒体下载和 Range 请求使用同一认证入口；验收客户端不跟随 HTTP 重定向。
需要基准源码、原生环境、资产、模型和轨迹时，使用[一键安装入口](../../scripts/setup/README.md)。
使用固定规格，安装结果不等于任务验收通过；任务请求只选择已登记的入口。

控制面启动的子进程只继承白名单内的环境变量：路径、语言区域、临时目录、设备与渲染、代理与证书、
模型缓存目录、`SIM_PLATFORM_*` 及 `LC_`/`XDG_`/`CUDA_`/`NVIDIA_`/`MESA_` 等前缀。名称含 TOKEN、SECRET、
PASSW、CREDENTIAL、PRIVATE、API_KEY、ACCESS_KEY、AUTH、COOKIE 的变量即使匹配前缀也不传递；
其他设置由调用处显式写入。清单见 [environment.py](../../local_platform/native/environment.py)。
外部推理 host 的会话 worker 同样只得到白名单环境；适配器另需的变量（如模型仓库凭据）在 host 配置的
`pass_env` 中逐个声明，host 启动时缺失即报错，访问密钥本身不会传递。Kubernetes Pod 的环境由部署注入。

## 迁移本机安装与模型绑定

运行时设置和 RoboTwin、RoboCasa 的 Pi0.5 安装绑定以含有 `.sim-platform-root` 的工程目录为基准。例如，策略解释器写为 `.runtimes/envs/policy-pi05/bin/python`。在「执行资源 → 本机维护 → 运行时路径」选择目标运行时，可填写工程相对路径或外部绝对路径，清除覆盖并保存即可恢复默认位置。ManiSkill 的 `.models/maniskill-visual.json` 以登记文件的父目录为基准，权重可写为 `maniskill-rgb-sac/pickcube-visual.pt`。路径解析与启动服务时的工作目录无关。

复制安装后，用 `.venv/bin/python scripts/validation/audit_runtime_isolation.py --root "$PWD"` 检查当前实例的设置、原生绑定、模型登记和解释器。旧绝对路径仍指向原位置。原安装已迁移时，使用新目录下的解释器和已核对的权重重新生成原生绑定。RoboTwin 的 `scripts/setup/setup_robotwin_pi05_binding.py` 同时输出设置片段，RoboCasa 使用策略解释器运行 `-m local_platform.robocasa_execution.policy freeze-binding`。安装引用可以随工程移动。已执行的模型资格、作业及产物保留执行时的身份，迁移或更换解释器后须重新验证。历史生成验收基线按原摘要封存。读回随工程迁移的旧报告时，存储审计 `scripts/dev/audit_data_retention.py` 可用 `--previous-project` 明确指定旧工程根目录，并在当前位置复核报告摘要。
只对旧根下的 `.local-data/` 做这项映射。未映射的外部路径、跨目录引用或指向工程外的链接单列为 `unmapped`。
完成映射后，按新位置的原件区分 `matched`、`changed` 和 `missing`。旧位置仍可读或同配方后来成功，都不能补齐历史缺件或授予目标镜像资格。
只核查历史报告时，用 `--gate-only` 代替 `--platform`，保留 `--project` 和未使用的私有 `--output` 路径。
此操作仅核对有原摘要的报告，另计缺少路径或摘要的配方。它不读业务库、不遍历存储单元，也不提供清理依据。

在「评测 → 模型」选择 π0.5 和对应基准。LIBERO、RoboTwin 和 RoboCasa 可以直接提交原生观测前向。RoboDojo 可选择训练 seed 0、1 或 2，以同一布局种子准备单回合原生验证。

## 软件检查

按[交付标准](../../AGENTS.md#测试验证与交付标准)选择适用检查。前端改动执行下列全部 npm 命令，测试覆盖完整前端套件。纯文档改动可用 `python3 -B scripts/dev/check_doc_links.py` 检查仓库链接，另核对差异与命令适用性。

```bash
./scripts/dev/static_checks.sh
check_root="$(mktemp -d)" || exit 1
SIM_PLATFORM_DATA="$check_root/data" .venv/bin/python -m pytest -q tests --basetemp="$check_root/pytest"
source scripts/lib/runtime_paths.sh
sim_platform_node_path "$PWD" || exit 1
npm --prefix apps/web run build
npm --prefix apps/web test
npm --prefix apps/web run lint
npm --prefix apps/web run format:check
npm --prefix apps/web run smoke
node apps/web/scripts/lazy-load-recovery.cjs
```

示例在本次独占的 `check_root` 下分开数据和测试目录，不能指向正式数据。完成后按[清理规则](../project-layout.md)清理。
最后一项在本机回环服务中模拟页面资源失效，验证会话探测、重新登录、显式重载与路由恢复。
模块预加载和动态导入可能各请求一次同一文件，进入恢复后不得静默重试。
静态检查覆盖 Python 错误、未用导入/变量、文档链接和验收 JSON 约定，不代替运行测试。

退出重试测试可使用本机 Nginx 或已核验的本地 Web 镜像。使用后者时，在同一台 Linux 主机上以非 root
用户运行，把完整镜像配置 ID（`sha256:` 后接 64 位小写十六进制）赋给 `SIM_PLATFORM_TEST_NGINX_IMAGE`，
不要同时设置 `SIM_PLATFORM_TEST_NGINX`。测试用本机 Docker 临时启动该镜像，禁用网络与拉取，
仅通过临时目录内的 Unix 套接字连接模拟身份服务。它不访问实际登录端点。未指定镜像且无本机程序时跳过该项。

跨模块导出须显式声明；仅为有注册副作用的导入逐处注明忽略理由，生成 protobuf 文件单独豁免未用导入。
前端 lint 只检查 React hooks 规则，不允许任何警告。以资源版本或 URL 键为身份的 effect 在键变化时
运行，并经 `useEffectEvent` 读取最新值，不靠省略依赖；格式由 Prettier 统一（`npm --prefix apps/web run format` 写入）。
前端组件测试的加载器只把列入 `SHALLOW` 的子组件替换为同名占位，未映射的导入直接失败。

页面冒烟用构建产物、临时数据根和随机令牌启动服务，经登录页进入后逐个打开导航中的全部工作区，
页面异常、控制台错误（含资源加载失败）、API 5xx 或标题不符即失败。
涉及操作流程时，另在浏览器中从实际入口完成受影响的操作并核对结果。例如修改任务提交时，检查表单、入队响应、历史记录及后续状态能否衔接。

首次运行页面冒烟前，执行 `./scripts/setup/setup_local.sh --only browser` 安装锁定的 Playwright 浏览器。
`--profile ci` 包含此步骤。要复用现有浏览器，可用 `PLAYWRIGHT_CHROMIUM` 指定可执行文件。
控制面解释器默认 `.venv/bin/python`，可用 `PYTHON` 指定。

软件回归使用固定主机形态：资源池 8 个 CPU 槽位，`tests/fixtures/bin/nvidia-smi` 提供两张健康的
假 GPU，并清除宿主的 `CUDA_VISIBLE_DEVICES`/`NVIDIA_VISIBLE_DEVICES`，结果不随开发机或 CI 的
CPU、GPU 和驱动变化（见 `tests/conftest.py`）。发现逻辑本身的测试自行替换所测的探针。
`native`、`gpu`、`egl` 标记说明环境要求，不自动跳过用例；`gpu` 用例改用真实驱动和宿主 CPU 分配。
缺少相应环境时用 `-m` 显式排除（例如无 EGL 的 CI 用 `-m "not egl"`）并记录；真实缺少依赖的 skip 不能记作通过。
TestClient/gRPC 需要本机 socket 权限，受限沙箱挂起应在有相应权限的环境核对。
不要对受执行身份约束的代码顺带格式化。

## PostgreSQL 跨节点执行账本

默认开发实例使用 SQLite。本地安装入口同时安装锁定的 psycopg 客户端，pytest 可以直接收集完整套件。
需要真实数据库的用例在未配置专用测试库时跳过。已有开发环境可用下面第一条命令补齐客户端。
要验证数据库事务，还需安装普通用户可用的 PostgreSQL 服务端工具，再运行第二条命令。

```bash
.runtimes/tools/bin/uv pip install --python .venv/bin/python --require-hashes -r config/requirements/postgres.lock.txt
bash scripts/dev/test_postgres.sh
```

脚本以当前用户创建临时数据库目录，通过私有 Unix socket 运行真实 PostgreSQL，每个用例使用独立数据库。可用 `PG_BINDIR` 和 `PG_SHAREDIR` 指定已安装的服务端工具与初始化资料。

隔离阶段按 `postgres` 标记选择整个测试目录中直接或间接依赖两种数据库夹具的用例，包含其他模块的迁移与调度测试。
可先用 `.venv/bin/python -B -m pytest --collect-only -q -m postgres tests` 复核选集。收集阶段不启动数据库。
同时依赖对象存储的用例还需单独满足其条件。其他软件检查仍覆盖不需要数据库的用例。

为独立 Kubernetes 控制实例启用 PostgreSQL 时，将 libpq 连接串文件挂载为 `SIM_PLATFORM_DATABASE_CREDENTIAL_FILE`，将至少 32 字节的随机密钥文件挂载为 `SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE`。控制面各次启动使用同一份密钥来恢复同一 attempt 的回调令牌。数据库仅保存令牌散列。初始化或升级选定的数据库使用以下命令。

```bash
.venv/bin/python -m local_platform.persistence.postgres --credential-file "$SIM_PLATFORM_DATABASE_CREDENTIAL_FILE"
```

控制面启动检查迁移版本与 SQL 摘要。新账本负责远程调用的任务、attempt、租约、取消、事件、候选与封存输出发布。现有评测、合成、模型等领域仍各自拥有业务记录，当前部署维持单控制实例。迁移前保留原数据根与历史资格。

## 原生验证

环境检查验证创建、reset、step、观测、终止与回收，不能作为模型成绩。
模型前向准入、原生流程对照、任务闭环和完整评测分别记录，见[模型评测](model-evaluation.md)。
合成身份变化按[合成验收](native-synthesis-validation.md)执行。
本机原生评测在选方案时核对安装与协议。RoboDojo 按固定清单检查文件类型、大小和安装摘要，LIBERO 读取已通过前向验证的权重清单。创建任务复用属于同一请求的服务端核验结果。入队核对方案摘要与任务状态。工作进程启动模拟器前再读取实际输入，逐项验证冻结身份，失败原因记入该次运行。RoboDojo 在此阶段计算实际文件的 SHA-256 或 Git blob 摘要，按本机 CPU 配额共享最多八个读取线程。评测副本的封签也纳入文件内容。
使用旧版元数据封签的副本须先按原固定清单复验字节，再生成当前封签。
使用独立数据根、明确的设备与时间/输出预算；不同数据根的锁不会自动互斥。

当前重测安排与尚未完成的工作统一见[工程状态](../status.md)，不在本页累积历史测试数字。

### 在隔离实例演练领域数据切换

运行、协议计划、组合评测、模型和验证、资源、数据资产、生成批次，以及生成作业与幂等回执支持 PostgreSQL。旧格式的原生结果、资源描述和数据集仍按其原有格式和摘要读回。生成作业以外的文件产物仍需保留。此阶段使用单实例控制面。

以下变量分别指向停写的测试数据根、私有快照目录、全新的目标文件根和独立 PostgreSQL 连接串文件。先停止旧实例的接单和进程，保留其执行环境。快照命令检查未终止 Run、作业、会话和未回收租约。旧二进制不识别新冻结标记，切换期间须保持停用。

首次快照使用全新空目录，仅当前用户可访问。复制时独占源根和目标目录，封存清单落盘后才原子写入源端冻结标记。发布前再次核对锁和源目录身份。标记写入与临时文件清理由已锁定的目录句柄定位。
若目录或锁被替换，保持停写并核对两处目录，勿凭原路径下缺少标记就恢复接单。
若中断，先检查源端标记和快照身份。

- 本次开始前及中断后均无标记，旧端仍持有写入权。保留非空残留目录，改用新空目录重做。单独的清单不能用于本次切换。
- 标记已存在时保持停写。对同一目录重试会验证快照和身份。旧版工具遗留的未选中目标的 v2 冻结若缺完整快照，可在新空目录重新捕获。已选中目标时只能核对原快照。不要手动移除或复制标记。

```bash
py=.venv/bin/python
"$py" -m local_platform.persistence.postgres --credential-file "$TEST_DB_CREDENTIAL"
"$py" -m local_platform.migration snapshot --source "$OLD_TEST_ROOT" --vault "$PRIVATE_VAULT"
"$py" -m local_platform.migration import --credential-file "$TEST_DB_CREDENTIAL" --vault "$PRIVATE_VAULT"
"$py" -m local_platform.migration hydrate --vault "$PRIVATE_VAULT" --destination "$NEW_TEST_ROOT"
"$py" -m local_platform.migration activate --credential-file "$TEST_DB_CREDENTIAL" --source-id "$VERIFIED_SOURCE_ID" \
  --source "$OLD_TEST_ROOT" --vault "$PRIVATE_VAULT" --current-files "$NEW_TEST_ROOT"
```

`VERIFIED_SOURCE_ID` 取自快照与导入的相同输出。已知旧版提交时可在 `snapshot` 传入 `--source-commit` 和完整 SHA。导入逐表提交，重试会重新核对已经提交的行数与摘要。文件按相对路径、字节数与 SHA-256 建立映射，数据集实际读取 manifest、episode 元数据与数组。可用 `activate --empty` 初始化明确为空的新测试库。

迁移发布要求 Linux 上的目标文件系统支持 `renameat2(RENAME_NOREPLACE)`。快照、展开目录、
联合备份、恢复目录和新交接文件都须使用独立目标。如果复制途中出现同名项，即使是空目录也会停止。
首次制作本地快照和 PostgreSQL 联合备份时，复制过程中记录已打开文件的设备号、inode、大小和时间戳。
完成数据库、历史或对象版本检查后，发布前复核文件清单和这些元数据。缺件、增项或身份变化都会中止。
这一步不重新读取大文件，不取代停写、独立备份和恢复时的内容验证。
保留原目标，核对来源和数据库状态后选用新的空路径。已选目标中断时遵循下方的同目标重试规则。

迁入库的 `activate` 须用原始 `--vault`，空库的 `--empty` 不接受它。最终交接只读快照清单，
同时核对已验证库的源标识、快照摘要、工件清单和已展开文件。在持有源和目标文件锁的情况下，
交接前重读源端 SQLite 业务表、已提交的 WAL 内容、历史行和小型生成及采集记录。
此步骤不遍历源端模型、录像或轨迹。清单不符、换卷或发现冻结后仍有写入时保持停写，
核对写入来源及目标库状态。不得用另一份快照替换已选目标。重用快照时仍须验证归档内容。

离线迁移命令使用真实目录，可传普通相对路径。源根、备份、工件卷、目标根和中间目录不得经符号链接
或 `..` 跳转。备份目标须在当前卷目录外，恢复目标须在原备份目录外。遇到登记库或文档的断链，
保留原件并核对真实挂载后重试。目录检查不能判定不同名称的绑定挂载是否指向同一份数据。

激活迁入库时，在能够独占原冻结目录、目标文件根并连接目标数据库的维护环境中操作。目标文件根指向日后实际提供给编排器的目录。原冻结标记在提交前记录目标实例、快照摘要与选中目录的随机标识。交接文件通过已锁定的目录句柄落盘，激活前复核两端目录、锁和选定的目标。若挂载或目录改变，先恢复原目录再重试，不向替代目录重建标记。若中断，先核实数据库状态。仍为 `VERIFIED` 时只用原目录和同一实例重试，已经 `ACTIVE` 时保持旧站停写并检查新站。未选中的同源副本无法凭启动工作台或备用编排器取得绑定。已绑定文件根的完整克隆会复制标记，须另核卷身份与恢复时间。禁止复制标记到其他根。

制作和读回快照时，按现有清单核对资源内容地址、大小和完整性检查记录，不另读一遍所有资源。
仍在用的版本只要有过完整性通过记录，就必须带齐当时声明的文件。纯声明可以保留未上传状态。
使用外置资源卷时，先把原件纳入隔离快照源的 `resources/blobs/<sha256>`，并核对未做过完整性检查的外置文件。
仅凭上传预约无法判断文件是否已经写完。缺件或内容变更时保留原站和旧快照，核对后重做。

同一次快照预检按内容核验本地对象，逐条检查登记大小。首次 `hydrate` 先核对库、历史、文档及工件类型与大小，再在私有临时目录边复制边校验每份工件。全部通过后才写绑定并整体发布。重试已有文件根时重新核验快照及绑定，保留激活后的本地修改。不同命令之间不复用上一次的内存校验结果。

导入时按实际读取的文档和历史 JSONL 原始字节复核长度及摘要，包括行序和换行。反向归档对复制流执行同样检查。
首次 `hydrate` 在新私有根内保留可丢弃的 `.migration-file-stamps.json`。仅在可信的本机私有目录中，
首次激活和中断重试才可凭它跳过未变副本的全文重读。此时持有数据库行锁与两端文件锁，
先按 PostgreSQL 中的快照清单核对全部工件路径、大小和文件类型。来源、摘要、设备、inode、mtime、ctime
须与恢复回执相符。文件的 ctime 还须严格早于发布前生成绑定的 ctime，避免同一时钟刻度内等长改写漏检。
文件身份变化或时间不能区分时重读该文件，旧根、回执不可用或不再私有时逐件验算。
缺件、多件、链接或内容不符时保持 `VERIFIED`，不签发新交接标记。激活后的业务写入按现行业务和备份规则检查。
反向冻结前也核对目标库、文件根与快照来源的绑定。

导入和回退回执中的 `verified_tables` 统计双端核对的表。旧 RoboCasa、RoboTwin 服务在运行库中留下的 14 种历史表，只有在定义匹配、封存行数和摘要均对应空表、实际查询为空且 PostgreSQL 没有同名关系时，才单列为 `retained_empty_tables`。这些表保留在原始 SQLite 快照和回退库中。遇到未识别的表或含数据的退役表须先核实迁移方式，保留原始快照。

启动目标应用时设置 `SIM_PLATFORM_DOMAIN_BACKEND=postgresql`、`SIM_PLATFORM_DATABASE_CREDENTIAL_FILE` 和 `SIM_PLATFORM_DATA="$NEW_TEST_ROOT"`。切换前原有模型的资格、镜像和 profile 身份保留在历史证据中。远程历史 attempt 可用原 ID 查询，原 worker token 不进入新账本。

新版冻结使用 `sim-platform-frozen-source.v2`。旧版冻结没有记录切换对象，保留源端停写，先离线核实全部目标和权威状态。不能用新版工具直接激活旧冻结或自动解冻。已经启用且具有合法文件根和实例绑定的数据库照常运行。

快照已封存、导入还没开始或在登记前失败时，先停止所有迁移进程，确认操作的是原始冻结根和原定目标。给下方的 `abort-before-activation` 增加 `--unimported`。命令会在独占锁下核对目标为无绑定的 `EMPTY`、原根的 v2 冻结标记仅指向同一来源且从未选定目标，再解除源端冻结。保留空库与快照，再次迁移须用新快照。如果目标无法连接、已有绑定或冻结标记不明确，保留停写并核对，不能手工移除标记。

目标尚未激活时，可用 `abort-before-activation --credential-file "$TEST_DB_CREDENTIAL" --source "$OLD_TEST_ROOT" --vault "$PRIVATE_VAULT"` 关闭该次导入并重新开放原根。已标记目标的源只能由同一实例中止。

- 为保留可写的回退副本，新快照在复制前后比对登记的 SQLite 文件集合、设备和 inode。空文件、符号链接和多硬链接数据库不能作为新冻结源。
- 新快照发布前、中止事务提交前和释放原根前均按本次冻结清单复核生成文档、原生验收索引及记录、采集会话 JSON 的路径、字节数和摘要，重查未结束的作业及会话。提交中替换同内容文件仍保留冻结标记，须核对后重试。冻结时缺失的历史报告仍记为缺失，不能补发资格。
- 中止事务提交前与释放原根前，按快照的键顺序核对业务表和本代历史摘要，包含 WAL 中已提交的行。此处针对停写边界，不扫描模型和大型工件，不要求已退役历史另有在线库。
- 若提交后原库被换掉、内容变更或冻结选择改变，原根须继续停写。核清原根、回执和目标状态后用相同参数重试，禁止手动清除遗留标记。没有冻结标记的已中止重试不会重新接管原根。

目标已经接单时，先排空并停止目标服务，再冻结当前状态。可表达为旧格式的领域数据可回迁到一个新根。两条命令使用同一份当前文件根。回迁时核对冻结数据库的实例 ID、来源 ID 和快照摘要。另从同一快照初始化的未启用目录缺少切换以来的增删记录，会被拒绝。带有相同实例标记的历史副本仍可能过期，操作时需核对挂载和冻结时间。恢复目标须位于当前文件根和快照目录之外。

```bash
"$py" -m local_platform.migration freeze --credential-file "$TEST_DB_CREDENTIAL" --current-files "$NEW_TEST_ROOT"
"$py" -m local_platform.migration restore-legacy --credential-file "$TEST_DB_CREDENTIAL" --vault "$PRIVATE_VAULT" --current-files "$NEW_TEST_ROOT" --destination "$RECOVERED_SQLITE_ROOT"
```

已导入对象存储的运行结果、录像、生成日志、候选回合及索引、资源原件在回迁时要与原快照和对象绑定一致。
已绑定的模型资格证明及随附清单按原件核对，包括按尝试分目录保存的证明。回迁保留历史证据，目标站点仍需独立验收。
切换后新增且有完整性通过记录的资源也要按当前数据库声明核对。使用独立资源卷时，先将对应原件备齐至
冻结副本的 `resources/blobs/`。只声明、尚未上传且没有通过记录的文件不能据此判定丢失。
回迁复制时核验内容，文件缺失或被替换则不发布新根。已在目标端删除的运行不会从旧缓存恢复。
未导入对象存储的旧格式文件仍按当前冻结文件根处理。两种存储的[回收预览](resources.md#删除与回收)不可交叉执行。

旧格式无法保存目标端新增的任务、独立执行尝试、业务排队记录与事件或新对象版本。
即使请求在派发前已过期、从未创建任务，仍须保留回执和幂等键，走冻结库的联合恢复。
空站初始化和首次导入也会拒绝带有这些工作记录或上传的目标。仅凭 `EMPTY` 标记无法证明业务库未使用。
回迁成功且 `historical_evidence_retained` 为真时，退役的执行和容量记录仅存放在
`migration-history/`，不重建活动租约。保留这个目录、同级来源记录及原快照。
若以后从这个恢复根重新迁出，先核对原快照回执中独立保存的逻辑摘要 `snapshot_sha256`。
停写排空后，把原快照与新空目标分开指定。只有实际执行迁移演练时才运行下列命令。

```bash
"$py" -m local_platform.migration snapshot --source "$RECOVERED_SQLITE_ROOT" \
  --vault "$NEXT_PRIVATE_VAULT" --history-from "$PRIVATE_VAULT" "$PRIOR_SNAPSHOT_SHA256"
```

已有旧版归档但缺同级来源记录时，同样需要独立摘要。逐项核对文件名、长度和散列，只读原快照清单。
第一次迁出仍用 v1，有跨代历史时使用 v2，须由支持 v2 的工具读回。
对照回执的 `retained_history_rows` 和导入的 `historical_rows`，按原来源和尝试 ID 核对历史详情。
多次回退始终传入最近一次回迁所用的原快照，历史按原来源各保留一份。

运行联合备份与恢复的维护环境须能调用匹配数据库版本的 `pg_dump` 和 `pg_restore`，可通过
`PG_BINDIR` 指定客户端目录。请用独立的空目标库，先核对端点和库名，保持原写端冻结。
将 `backup-postgres` 输出的 `sha256` 单独保存在恢复点目录以外。演练和切换时把选定回执的值作为
`RECOVERY_SHA256` 同时传给恢复和恢复接单命令。不能从待恢复目录现算现填，否则另一份完整的旧备份也能通过。
指定 `--recovery-sha256` 时，两步都在连接目标、取对象和展开文件前比对。旧命令未指定时仍按原规则校验清单，
不校验所选备份的身份。它也不能代替核对目标端点或隔离旧写端。

`restore-postgres` 核对归档长度和目标库。空目标在新文件根的父目录所在文件系统另需
一份 `control.dump` 的临时空间。流式复制时核对摘要，使用同一份匿名临时文件作为
[`pg_restore --list` 和实际恢复的标准输入](https://www.postgresql.org/docs/16/app-pgrestore.html)。
先检查客户端能否读取归档目录，
随后才校验对象并展开文件，真正写库前加锁复查空库。已提交过数据库的重试只接受匹配的冻结实例，
核对原归档摘要，跳过临时复制和客户端调用，仍须复核表、序列、版本清单和文件。恢复点记录的业务实例标识无法区分内容完全相同的源库和副本。
数据库工具通过[临时服务文件](https://www.postgresql.org/docs/16/libpq-pgservice.html)复用已连接的主机、
地址、端口、数据库与账号。服务文件只允许当前操作账号读取，子进程结束或出错后清理。多主机环境仍须保持维护窗口
内路由稳定，使用会将新连接指向不同实例的代理时另行核对实际目标。

已产生 v2 任务的实例使用 PostgreSQL 联合恢复点。先暂停接单，排空执行、回收和开放上传，停止编排器，执行上面的 `freeze`。对象存储环境还要在同一冻结窗口取得能保留 S3 version ID 的独立提供方快照。恢复清单逐项绑定表、序列、旧文件、artifact revision、对象键、version ID、长度和 SHA-256。以下变量指向本次隔离演练提供的凭据文件。

已有历史对象导入的库还会逐条核对原始路径、别名、上传身份与版本。上传完成而路径未登记时，先用原快照补齐导入，重新排空后再备份。仍使用旧文件根、从未导入历史对象的库可以单独备份。

`replica_checked=true` 表示两个不同的读取端点或桶都通过了全部非空版本清单的逐项读回。空清单或仅核验源端会返回 `false`。两个凭据指向同一个读取端点及桶时拒绝计作副本。不同域名也可能落到同一存储，仍需在演练中单独证明提供方快照、故障域与恢复过程。

```bash
"$py" -m local_platform.migration backup-postgres --credential-file "$TEST_DB_CREDENTIAL" --current-files "$NEW_TEST_ROOT" --destination "$RECOVERY_POINT" --object-credential-file "$SOURCE_OBJECT_CREDENTIAL" --recovery-object-credential-file "$RESTORED_OBJECT_CREDENTIAL"
"$py" -m local_platform.migration restore-postgres --credential-file "$EMPTY_DB_CREDENTIAL" --vault "$RECOVERY_POINT" --recovery-sha256 "${RECOVERY_SHA256:?}" --destination "$RECOVERED_FILE_ROOT" --object-credential-file "$RESTORED_OBJECT_CREDENTIAL"
"$py" -m local_platform.migration resume-postgres --credential-file "$EMPTY_DB_CREDENTIAL" --vault "$RECOVERY_POINT" --recovery-sha256 "${RECOVERY_SHA256:?}" --current-files "$RECOVERED_FILE_ROOT" --object-credential-file "$RESTORED_OBJECT_CREDENTIAL" --cluster-config "$TEST_CLUSTER_CONFIG"
```

恢复到独立空库后保持 `FROZEN`。文件根保留 `database-authority.json`，从 SQLite 迁入的实例还要保留 `migration-file-source.json`。恢复时检查实例、来源及快照摘要，拒绝仍有旧冻结标记的文件根。开放接单前，CLI 再次逐项读回，并使用已认证的 Kubernetes 客户端全量列举 Job、Pod。对每个受影响的 namespace 重复提供 `--cluster-config`。开放接单的事务在文件独占锁和数据库行锁下复核身份。绑定不符、缺少指定对象版本或发现遗留执行时保持冻结。核对原恢复点并从中恢复正确文件，勿手改标记。完成独立权限授予后切换 API 和编排器的数据库及对象端点，使用原任务 ID 复核下载，并通过新任务核对接单。原写端保持冻结。仅有旧文件和数据库的恢复点可省略对象服务参数。

更换工作站主盘时，先在目标机器上核对[两盘挂载和布局预算](../design/local-workstation-k3s.md#磁盘持久化和容量门槛)。
给上面的 `resume-postgres` 命令追加
`--replace-storage-volume "$FROZEN_UUID" "$TARGET_LAYOUT" "$TARGET_LAYOUT_SHA256"`，
同时指定独立保存的 `--recovery-sha256`。第一项是冻结库原登记的主盘 UUID，
新 UUID 来自目标布局。仅适用于原库已登记守卫、目标仍以一个文件系统承载业务的恢复。
源库与备份保持不动。目标库先按原证据完整比对，在最终事务内核对旧盘和布局摘要，
更换预期 UUID，保留停止线、告警线和心跳有效期。核对返回的 `storage_replacement`。
同盘恢复省略换盘参数。换盘、阈值变更或无守卫站点首次登记不能混用。

已登记工作站磁盘守卫的库恢复为 `ACTIVE` 时，事务同时清空原站的磁盘观测。
保持外部入口关闭，确认恢复卷、UUID 和监测目标一致，由目标站点上报新心跳。
实际读到接单开放且水位符合要求后再试新任务。恢复库的状态和原站最后一次心跳都不能证明目标磁盘可接单。

`resume-postgres` 首次按联合恢复点重算目标工件摘要。完成对象和集群查询后，在文件锁和数据库锁内
再次核对文件集合、文件系统、inode、大小、修改及状态变更时间和锁归属，第二遍不重读工件内容。
此优化依赖恢复卷排他使用和可靠的文件元数据。发现恢复时仍有外部写入或挂载变动，先隔离写端，
再用同一恢复点完整重试。禁止把元数据复用到下一次恢复。

### PostgreSQL 业务队列

在独立编排器上设置 `SIM_PLATFORM_DOMAIN_BACKEND=postgresql`，并指向已激活的领域数据库和已核对的文件根。编排器会消费 Run、合成、模型资格、外部模型检查、数据获取和组合以及合成批次。原生 stream 继续使用自己的执行与计分协议。一次执行多条 stream 时，Run、stream 关系、日志和队列额度在同一事务内提交。原业务入口通过数据库接单，编排器重启后会从数据库重新发现任务。对象后端的独立 API 挂载原有领域接口、v2 任务与产物，以及集群内的 worker 回调。

原入口继续返回业务 ID。`GET /api/v2/business-work/{lane}/{source_id}` 提供该 ID 的各轮队列记录、排队期限及其实际派生的 task 和 attempt。项目或全局等待额度用尽时，新工作返回 HTTP 429，暂停接单时返回 HTTP 503。输入暂存也占用等待额度。已接任务的排队期限在 PostgreSQL 接收时确定，执行租约和运行超时从 worker 获准执行后独立计算。


### 隔离环境的版本化对象存储

独立 API 可通过 `SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE` 接入已启用版本控制的 S3 桶。控制器安装 `config/requirements/artifacts.lock.txt` 中锁定的依赖。凭据文件由部署方私下提供，字段包括 `endpoint_url`、`region`、`bucket`、`access_key_id`、`secret_access_key`，临时凭据另含 `session_token`。内外访问地址不同时，`signing_endpoint_url` 指定用户下载地址，`worker_endpoint_url` 指定 Pod 可达的签名地址。控制器自身访问 `endpoint_url`。端点默认使用 HTTPS。隔离的 HTTP 测试服务可显式设置 `SIM_PLATFORM_ARTIFACT_ALLOW_HTTP=1`。

上传客户端向 `POST /api/v2/artifact-uploads` 提交幂等键、`schema_version: 1` 及包含相对路径、字节数和 SHA256 的文件清单。通过返回的上传 ID 领取限时单文件或分片传输地址。单文件上传确认对象返回的版本，分片上传可用 `progress` 查询已完成分片并用 `complete-file` 完成原上传。调用 `seal` 后，服务端读取精确版本并核验文件内容。已提交版本可由不同 API 副本按 `artifact://项目/资产UUID@版本` 查询和下载。

完成离线领域快照的 PostgreSQL 导入并激活后，以下命令按快照清单绑定历史相对路径与精确对象版本。相同内容可复用已校验的版本，历史资格记录保留原始字节。GC 命令在传输凭据到期后核对会话归属及可保留版本。

```bash
"$py" -m local_platform.migration.artifacts --credential-file "$TEST_DB_CREDENTIAL" import-snapshot "$PRIVATE_SNAPSHOT"
"$py" -m local_platform.migration.artifacts --credential-file "$TEST_DB_CREDENTIAL" verify-snapshot "$PRIVATE_SNAPSHOT"
"$py" -m local_platform.migration.artifacts --credential-file "$TEST_DB_CREDENTIAL" collect-garbage
```

导入可续跑。一次导入中，每个不同内容的快照对象在上传前只计算一次本地 SHA-256。确认与快照一致后，使用同一文件描述符传输。即使传输中断也复核文件标识、大小和时间戳。仅网络中断时保留已传分片。若传输时原件变化，或待提交版本没有通过封存时的完整性校验，停止并标记这次未提交的上传为已废弃。恢复快照原件后重跑原命令，使用新修订传输。保留已提交版本，不直接删除存储对象。

首次切换前保持外部入口关闭，执行 `verify-snapshot` 并保存 JSON 回执。它在只读事务里用快照对照历史路径、上传和封存清单，结束事务后按对象键与 VersionId 去重，逐版本读回并核验 SHA-256，不使用本地缓存。缺项、错绑、版本丢失或暂时不可读都不能放行。按新路径读取一次代表性数据集和历史结果，另行核对业务可见性。

日常复核可在同一命令末尾加 `--versions-only`，只查精确版本与长度。将 `source_id`、`snapshot_sha256`、`project_id`、`bindings_sha256` 与首次完整回执核对。首次验收、恢复后或绑定变化时重新完整读回。这里核对的是不可变历史映射，允许当前业务路径因后续编辑、删除或恢复而不同。

控制器自失败完成起保留已校验且执行资源已回收的诊断七天，到期后按清单退役；已签发的读取票据到期并逐版本确认删除后退还配额。运维人员可用 `retire-diagnostic --project <项目> --attempt <编号>`
只读列出一个已退出 Worker 的诊断文件、版本、字节数和清单摘要。需要保留的文件先按联合备份流程核验。
对选定清单再次运行同一命令并传入 `--manifest-sha256 <摘要>`，系统停止为该诊断签发下载地址。
原有票据到期后，`collect-garbage --upload-id <清单中的上传编号>` 逐版本确认删除并退还相应项目额度。

在独立 API 和编排器的集群配置中选择 `"artifact_backend": "s3"`，并为各自的角色提供对象存储凭据。此模式允许 `"volumes": []`。固定的 init 容器凭经核实的 Pod UID 获取冻结输入，在私有 emptyDir 校验并落盘。worker 只读挂载同一输入目录，在另一份 emptyDir 产生输出。worker 的身份、任务期限、文件预算、对象版本、封存回执和终止证据都满足后，编排器才提交可下载的正式版本。控制器的 `object-cache` 可以从精确版本重建。切换前先排空依赖原 PVC 的任务，再更换部署配置。

对象模式中的模型 profile 可另行指定 `model_artifact`，其中 `ref` 和 `sha256` 固定管理员选定的模型 revision 与 manifest。init 将它物化在输入卷的 `model/` 子目录，worker 重新检查文件系统只读标志。VLA 模型按 `checkpoints/<原检查点名称>` 和 `fixtures/` 查找检查点与观测样本，解释器、源代码继续由固定镜像提供。原生模型的 `binding_path` 可使用 `$model/<相对路径>` 引用该目录的绑定数据。新资格和消费任务均核对模型 revision、内容清单摘要和只读挂载位置。更换任一项须重新取得对应资格。
