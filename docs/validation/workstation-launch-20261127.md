# SimLab 第二轮工作站上线验收

2026-11-27，北京时间。正式入口为 [sim.agtaguero.win](https://sim.agtaguero.win/)。
**交付草稿，尚未发布：c3/cf 固定部署的本轮原生、导出、训练、联合恢复与应用回退保留各自已验范围。
当前发生登录维护事故，正式队列关闭；c402 修复候选已通过完整软件回归并推送主线，尚未正式部署。
浏览器 checkpoint、最终命名保存及外部依赖尚未齐全，不宣称整轮验收完成。**
本表以实际记录区分“已通过 / 待验证 / 阻塞 / 本版禁用”；未验范围不沿用其他版本的通过结论。

## 固定候选与身份

- 已正式验收的 Web 源码：`cf0189417b50b0bdd6ffc7b0654c3aae2cded75e`，已经线性合入并推送 `main`。
  Control 与专用导出/训练 Worker 来源 `c3f39af2b0e64ca34136d45fde2bb1477fe94b3a`；
  LIBERO CPU 回放来源 `d5572ecfa485685925613d7499e628fdf79bcef9`。文档及测试目录修复未改变 c3 运行字节。
- 工作站 `byd-MS-7E06`，业务 `sim-launch-preview`、Worker `sim-launch-preview-workers`，
  Helm release `sim-workbench-launch-preview`。业务 schema23 与邀请 schema26 沿用各自原 authority。
- Chrome 身份是首位真实获准**普通成员**；外部项目 `sim-owner-invite` 对应内部 `default`。
  本轮没有第二成员登录证据。记录不含账号、令牌、Cookie、数据库口令或 OIDC 密钥。
- Helm4 部署 Control、CPU-data、新原生镜像及原 c3 Web；native/导出/A/B 在该身份执行。
  Helm5 于 `03:15:22.556Z` 开始、`03:15:31.504Z` 就绪，仅更换 Web 为 cf018；训练在 Helm5 提交。
  边缘修订21，实际 gateway48组，新增训练3组精确路由并保留原45组及项目权限。
  已实际回退到**管理修订6／修订3的内容**，再恢复为**管理修订7／固定候选内容5**；
  最终Helm7、edge21、gateway48组，候选manifest SHA为
  `f1cc6925e8f77eb5c11353d6861f5f6976b8b1d35fcd3f9b7c34b834de8fdc39`。
- 当前修复候选为 `c402579ce1392aa90d4c92dff86f5af243ecd54d`，依次包含 worker `023c3401`、
  API `ee2f4c91` 与 Web `c402579c`。9768项完整软件回归、标准镜像构建和隔离真实 Chrome 已通过；
  已线性合入并普通推送，代码合入时远端 `main` 精确等于该SHA；合后8项文档/布局检查通过。
  其正式部署、正式新训练及新CI尚待核对；[c402 CI45944230172](https://github.com/agtaguero/embodied-sim-platform/actions/runs/45944230172)
  最近观察仍在运行，不继承 c3/cf 的现场通过结论。
- 拟发布 `workstation-2026.11.27-rc.1`，标记prerelease、latest=false；远端已核对该名称无冲突，实际发布、
  训练/交付分支清理：**待补**。首份交付记录 `cc8bf3808721f41b48ae94bcac51f49b4b636cb8`
  已线性合入并普通推送，远端精确一致，合后8项文档/布局检查通过。
  现有 [workstation-2026.11.26](https://github.com/agtaguero/embodied-sim-platform/releases/tag/workstation-2026.11.26) 保留。

下表均是 manifest digest（前缀 `sha256:`），不是本机 config/image ID。
Registry 前缀为 `registry.sim-platform.internal:15445/workstation/`；下表为已验 Helm7 内容的8种业务镜像。
模型、官方示范、权重和下载缓存不复制进新增镜像。

| 职责 / repository | 固定 source commit | digest | 运行时与拆分理由 |
| --- | --- | --- | --- |
| Web / web | `cf0189417b50b0bdd6ffc7b0654c3aae2cded75e` | `cd68b3d98e7a4ea5ce8ac15287ef93dbba134393c5e541e7ebcc3c8779b5e73e` | 静态工作台独立发布，含导出状态绑定及加载失败恢复 |
| API、编排、迁移 / control | `c3f39af2b0e64ca34136d45fde2bb1477fe94b3a` | `3ef8747691f4744c7c88d4f2a54328d5074f40b03ff3196596da49cfa93beff0` | 同控制面镜像按进程角色复用 |
| LeRobot导出、训练 / cpu-data | `c3f39af2b0e64ca34136d45fde2bb1477fe94b3a` | `769b13451fba9e63fe52416829cd3b0d47201f486e0678add968f57144ed94b2` | LeRobot0.4.4/Torch2.7.1+cpu；共镜像、独立profile/资源/输入合同 |
| LIBERO CPU回放 / libero-suite-replay | `d5572ecfa485685925613d7499e628fdf79bcef9` | `fbb6b8d6c9950ccbcf4c51106b0b707874ad885326fe185b7d9416ca066dd444` | 独立CPU仿真与llvmpipe；标准干净构建已实测 |
| CPU资产 / cpu-resource | `0b73486ebda60de7971439ec1338cb0810b18354` | `3b439c4c96dc3a61158e012c7b73ce3eba1954cb90e7cb7b7709b7aa4d53932e` | 沿用资源/场景原生依赖 |
| 既有CPU数据 / cpu-data | `0b73486ebda60de7971439ec1338cb0810b18354` | `b7ae8cd745376321ca1b8dba29b0a932850cd8a03a5453a8219a4fc25b4bf39d` | 沿用导入、预览、质检、发布处理身份 |
| 资格、采样 / qualification | `35f0dba231b2fc8d8fcfba9dc27ce31cdf20b6cf` | `344388132e87248e15548e30394dc8af7f03027bcf96b5fc9450363e370e13c8` | 同运行时按资格/采样profile分配资源 |
| LIBERO GPU / libero-native-pi05 | `2ac411eff309ccfd8c68c283ec408806b15b3054` | `55061187c42d15a69918fc9a48cc7185d911b19c8bce01c917a484a4bb22d750` | 策略与仿真同Pod；模型按固定对象引用供给 |

c402候选另已构建三种替换镜像，尚未用于下文正式任务：Control
`622000752bd4570564dfc932302a3d852e315f80d80ed2fd76fe9a9ac912e97e`、Web
`77bd33157bf9fb14e54093cf6e180dee7fc366fdc5235473de3693643a4a68f3`、专用导出/训练CPU-data
`ae1d383818ff1a797dc38c6c0e4f24e986ef925e2aefb9f75f6fd2aa9f84baf3`。
新CPU-data镜像内实际3episodes/194帧/5step优化及独立weights_only前向[1,7]通过，
模型输出仅checkpoint/report；这是隔离镜像验证，不计为新增正式训练。

数据库、版本桶、Registry、GPU插件是单独的基础设施，不能混入8种业务镜像数。
其沿用身份见首轮 `business/rollout-r3/image-inventory.json`，本轮固定配置见下文证据索引。
原生 profile `registered-libero-replay` SHA 为
`767723f39578dcf39f77746677b70f233f0da297d7f998190fbbe0adaf77d5d6`；
训练 profile SHA 为 `787d86d77a073791ed9123236f0cebb8690b6507b23d927a8e3a64e284b00cf3`。

## 软件、真实 Chrome 与本轮业务

| 项目 | 状态 | 固定证据与限制 |
| --- | --- | --- |
| R-151 导出回执竞态 | 已通过 | d4 修复在最终Web中保留。隔离真实Chrome让A晚于B返回，旧链接/交付状态立即撤销，迟到A不能覆盖B；两真实HDF5内容读回。正式Helm4的A/B另按下表实际提交、下载和校验，正式顺序导出不冒称发生了强制乱序。详见[专项记录](export-download-20261127.md)。 |
| R-156 小包错误的流式入口 | 已通过 | 独立Chrome注入长度和MIME错误，错误可读、当前包流式入口保留；未把“交给浏览器”称为字节校验完成。正式E3再验证真实大包。 |
| R-79 干净源码镜像可复建 | 已通过 | d557标准构建242.305秒，禁用成品层，实际执行依赖与源码安装；K3s按digest拉取15.634秒。新镜像在本轮N1/D3完成原生回放和官方导出，补齐[构建阶段记录](libero-clean-build-20261127.md)当时的待验项。 |
| Web加载失败恢复 | 已通过 | cf018完整Web439项、build/lint/format通过；实际构建产物四种加载错误场景通过。正式Helm5 Chrome读到 `index-CUhm8GUh.js`。03:29:27.960自然过期会话打开资产页，03:29:30.716实际CSS preload失败后出现正常登录界面；本人续登于03:30:44.317返回原 `#/resources/overview`。途中一次ERR_NETWORK_CHANGED经显式reload恢复；未改鉴权/TTL，也未把CSS拒绝推定为401。 |
| 本地平台组合检查 | 已通过 | 仅组合覆盖范围：c3完整命令9721通过、2失败、45跳过、25排除、1026.60秒，退出1；两失败仅文档导航和测试域目录。536修复后在合后主线全部tooling+训练合同208通过，运行源码不变。保留原失败日志，不将原完整命令改写为成功。 |
| cf018代码CI | 已通过 | [cf018 CI45931788769](https://github.com/agtaguero/embodied-sim-platform/actions/runs/45931788769) 实际success，software job于03:21:41Z完成；隔离PG、全Web、smoke、格式及固定Panda软件回归全部成功。与上述本地组合证据分别记录，不作为c402 CI。 |
| R-162至R-172训练修复 | 待验证 | 软件已通过，正式待验。c402包含输入元数据先验/128MiB及512维准入、版本条目SHA合同、拆分/非拆分取消、逐行可见结果错误、只读小报告的状态查询、训练scratch隔离及结构校验；前端修复成功提交后的新幂等键、RECOVERY_REQUIRED轮询/取消和短暂读取失败恢复。完整软件回归exit0：9768通过、45跳过、25排除、2项既有弃用警告，1027.18秒；隔离PG16/S3，排除native/gpu/egl，与镜像内真实训练及Chrome分别留证。 |
| R-157及c402导出乱序Chrome | 已通过 | 隔离真实Chrome范围：不存在编号返回404且无保存/流式入口；真实E3的ZIP头200且大于16MiB保留准确流式入口，HTML200移除入口。B先于迟到A返回，A释放时aborted=true，仅B可保存；04:56:34.352Z实际Chrome收到110,956字节，SHA与正式B相同。事件等待10s超时不否定实收，也不证明最终命名保存；该页面使用本机隔离服务，未改变正式部署。 |
| N1 新原生资格样本 | 已通过 | Chrome新freeze/plan；NATIVE_VALIDATION，1配置/1候选/1成功episode，71动作/72观测；QC通过、终端真、T+1、llvmpipe、CUDA0。首末128×128图实际Chrome解码；官方验收登记通过。 |
| D3 真实训练数据 | 已通过 | 同一配方DATASET/TRAIN，3候选全部成功；demo42/43/44，71/63/60动作，共194训练帧，原始观测197。全部T+1/有限/终端/QC通过。属于官方原示范原生重放，不是新独立示范或轨迹扩增。 |
| E1/E3 官方LeRobot导出 | 已通过 | 专用Worker实际LeRobot0.4.4/v3写入和逐帧读取，分别1episode71帧、3episodes194帧；原生动作合同保留。逐确切VersionId、长度、SHA与ZIP CRC读回。 |
| E3 正式大包下载 | 已通过 | 实际字节范围； 正式Chrome收到20,400,894字节，超过16MiB；SHA与确切S3版本相同，ZIP13条目CRC通过。CUA download事件45秒超时，但Chrome实际暂存文件完整；不把事件超时当作丢包。 |
| 正式A/B参数切换 | 已通过 | Helm4范围； native1同数据集，动作边界A±1/B±2；4个状态观测无RGB。切B立即撤销A保存链和交付状态。两实际Chrome文件各110,956字节；71×7动作满足B=A/2，最大误差1.11e-16，native/obs/next_obs完全相同。Helm5于03:33:30.565点击读取既有B时清除已准备A链接，03:33:48.561保存B，实际110,956字节/SHA匹配。草稿ID输入本身保留上次已核对A；点击读取才替换当前回执，无新增任务。 |
| T 唯一K3s训练闭环 | 待验证 | 待补浏览器checkpoint； Chrome提交且观察SUCCEEDED；5次真实优化、参数变化、有限损失、worker重载及独立S3版本重载前向通过。报告/日志实际Chrome字节SHA匹配；checkpoint两次站点200/9785，尚未观察Chrome本机文件，不能以S3下载代替。 |
| 最终命名保存 | 待验证 | 大包、A/B、训练报告/日志证实Chrome实际完整临时文件并归档；浏览器最终命名保存完成未观察。与“实际字节收到”分列。 |

Chrome操作时间为UTC；首反馈是按钮/状态首次可见反馈，不是任务执行时间。
首次观察含工具调用间隔，不能据观察差计算精确服务端延迟。全部本轮网页身份均为上述普通成员和同一项目。

| 操作 | Chrome点击 / 首反馈 | 网页业务编号 / 实测计数 |
| --- | --- | --- |
| N1冻结/提交 | 02:42:05.789 / 1348ms；02:43:26.226 / 1447ms | `gen-9f9ae57424004bc59d55`，plan `gplan-2d29a2245f5842cc9bd1`；1候选1episode |
| D3冻结/提交 | 02:56:28.857 / 296ms；02:57:19.105 / 203ms | `gen-56418521422145b99ea9`，plan `gplan-e44eaf758ed44e52b3ad`；3候选3episodes |
| E1 / E3 | E1验收登记首次观察02:45:38.490；E3点击03:01:37.900 / 275ms | `export-0c6e83b52c6b473cbdeb4397ef169e32` / `export-2a3a048746fb4712ac13896be2346859` |
| A / B | 03:11:15.400 / 256ms；03:12:11.388 / 241ms | `export-939aad6ca7c14d8d86cb49c799b441d1` / `export-33bf79e5d84f4ff0a8ebfc2faa0a96b2` |
| T输入核验 / 提交 | 03:17:11.057 / 265ms；03:17:30.775 / 273ms | `2cb43d86-6de6-43c9-8df5-201f9afb8e34`；03:18:15首次观察成功，唯一训练5steps |

N1/D3合计2个生成作业、4次实际原生候选执行；两者都含demo42，跨作业去重仅3条官方源。
目录、冻结、检查、预览、发布、导出不计原生episode。N1、D3发布分别为
`publication-1925105136ba420da1c6` 和 `publication-e4bfe00a6358497884ed`。
02:39:51与02:55:11的首次冻结点击随会话到期，账本均无接单；续登后的两次有效freeze分别计一次。
第二个计划复用同一执行身份的冻结证据，实际新增generation.freeze Worker仅1个。

以下是本次现场捕获并与持久账本核对的实际UID，7项均已完成并回收。

| 操作 | task UUID | Job UID | Pod UID |
| --- | --- | --- | --- |
| N1 原生 | `8e8cfdae-4ea5-42bf-9514-34a0e1b4002a` | `0c19bef7-55b8-4dfa-9b31-29e678540d26` | `eef21727-73e1-4fc6-b36d-23defdc838d2` |
| D3 原生 | `4800f0a7-080f-454b-839b-152c20c0570e` | `49947240-cc85-4bcc-a4cb-45de624ff97e` | `2f39115f-f54f-4606-91eb-86a4f78f1711` |
| E1 导出 | `85cbd849-c4be-45ad-97f4-6bb89ddfa523` | `4e5dd3a8-5dfe-4a20-b31d-a90aa85d29f8` | `4e879f5a-df75-4a32-b2e4-b86bc88ec8d0` |
| E3 导出 | `50e2a568-aade-4904-b8a9-55010d17b4e9` | `e8452842-c107-475d-af10-481b89f5366c` | `2de95d35-4d5d-408a-ac3b-6473367439ef` |
| A 导出 | `441f0de7-4297-4c52-bb10-b85bf5939aad` | `d9ba4854-7e6a-4852-b6c1-455302d4607a` | `b6990958-916a-4c65-9ce1-6187e759aba6` |
| B 导出 | `6400cf23-a45f-4b66-8c5d-ebcc5048582a` | `ef32d861-b7fe-496a-a7f0-6d55c41dcb63` | `84d9587d-2a1c-41a2-93f3-df7befce87e3` |
| T 训练 | `2cb43d86-6de6-43c9-8df5-201f9afb8e34` | `a6c16aa8-277f-4546-b47a-1fa6f676a826` | `76140d01-46a9-4ea2-8f5b-9a29d12e32aa` |

数据集为 `dataset-gen-9f9ae57424004bc59d55` 和 `dataset-gen-56418521422145b99ea9`。
下表对象均已实际按确切S3版本读取；完整artifact ref、manifest SHA、object key、所有输出路径及发布Job/Pod见本机安全关联表。

| 对象 / artifact内路径 | 字节 | VersionId | SHA-256 |
| --- | ---: | --- | --- |
| E1 / `dataset.zip` | 7,527,058 | `67143926cd973d5817fbb46ffd9a0fa7` | `d4bb7a232c2a21ce76021fd21bce45733f1953d53297e58c05331741902c23fb` |
| E3 / `dataset.zip` | 20,400,894 | `6714383ece7990c6deef5fcdfa26052d` | `0cb0d8faad1fc7aad9bafefa6bbc2ec5536905311a4a077e58f841bbd3101293` |
| A / `dataset.hdf5` | 110,956 | `671437b9e0d59ad07308a402b9b1e606` | `d58789f8d9596e0b5e100b1c552435a32463093a28a0c55c237158971e793543` |
| B / `dataset.hdf5` | 110,956 | `671437acfd1eb189ffc222217dde4379` | `d28ecd534edc210cdf256125a89799a1dded1358cc85fa0a7a053dbebc914a52` |
| T checkpoint / `model/checkpoint.pt` | 9,785 | `6714376213ebf18ec9068a197de2ac48` | `f3f328625149fd691fc4c13f22709b8f65858b3340c693d876c1f3d5431c0412` |

训练精确输入为E3的artifact `artifact://default/1b0a45e3-d42f-447b-b334-af2763c75c9f@1`、
`dataset.zip`及上表版本；数据集SHA为 `e47539bbb7ecd86f72668579baef21ef50e3d032ff6b193dff0ca49cddaa2190`。
报告核对Panda／MuJoCo／OSC_POSE、20Hz与原始7维归一化请求动作，保留源控制顺序，无隐式动作转换。
观测eef_pos/eef_quat/gripper_qpos/joint_pos，action=`action`；steps5、lr0.001、batch32、hidden32、seed7。
实际请求2CPU/4096MiB RAM/2048MiB暂存/0GPU；统一K3s准入、取消、回收与不可变发布合同，没有独立调度器。
5次损失依次0.23138499、0.23282461、0.23069575、0.21802089、0.21095601；
独立CPU weights_only加载前向输出[1,7]并与报告一致。
输出artifact为 `artifact://default/bd43b3de-ded8-41a3-8600-51fc9a13a142@1`，
`model/report.json` 3486字节，SHA `2e65f8679a337d79ed0a40a774ae5a63145d045ef886b9326cdf011f70f6ddf5`；
`worker.log` 452字节，SHA `703ff0fb3397d352a08aa4608f0a24ed9199a0e7add5a341f5d1721ba3a65d66`。
此项只证明数值状态到动作MLP行为克隆管线，不训练视觉策略，不承诺机器人任务成功率。

## 恢复、回退、迁移与容量

| 项目 | 状态 | 证据与适用边界 |
| --- | --- | --- |
| 首个本轮联合恢复 | 已通过 | 数据点已退役。`sim-owner-invite-round2-joint-20261127t015038z`当时覆盖rev3原评测、回放、数据集、训练交接ZIP；322确切版本、业务154表/103artifact revisions，独立恢复通过。最终033001点精确覆盖其全部版本与历史行后，04:08:44.162586Z按清单删除190文件/14目录，释放data1实占13,169,184,768字节（约12.264GiB）；保留精简证据及逐文件SHA，原015038数据点不再可用。 |
| 最终新产物联合恢复 | 已通过 | data1点 `sim-owner-invite-round2-joint-20261127t033001z`，196文件/13,292,436,910字节、621确切版本；旧4组+新8组原生/发布/导出及唯一训练全部覆盖。隔离目标实际恢复、12组固定task/Job/Pod/镜像/artifact身份和A/B内容通过；恢复后checkpoint与精确输入CPU重载前向[1,7]通过。核心恢复读回34.012秒；维护窗口03:25:27.637至03:28:36.720，共189.083秒；对象冷复制100.322秒。精确冻结03:25:31.527995Z，覆盖冻结前已提交数据；点名称为封存标识，不是冻结时间。未实测持续写入/突发故障RPO，核心耗时不含人工材料和身份边缘重建，不能称为端到端故障RTO。 |
| 正式应用回退与回候选 | 已通过 | 管理6/content3→管理7/content5，Helm操作分别13.057秒/12.40587秒，03:40:41.006Z返回固定候选并恢复原准入；实际Chrome旧脚本 `index-D_-x167E.js` 读原dataset元数据与 `export-f8bec70e831d460e823864f1cf859a72` 的7,527,059字节，SHA/ZIP CRC通过。预览需新Worker而被ADMISSION_PAUSED拒绝，没有把拒绝当预览通过或新增任务。旧版无training API，该阶段未使用。03:41:46.465Z真实Chrome读到原训练SUCCEEDED、5steps/194frames、相同loss/checkpoint SHA/Version；未新增训练。实际checkpoint浏览器文件仍单列待验。 |
| c3编排器重启 | 已通过 | 隔离CPU实测：新namespace/authority/桶，60s probe运行中替换leader；epoch1→2，同task/attempt/Pod继续成功，只发布1次。正式Chrome、GPU进程与训练中间态不由该探针证明。 |
| c3 Worker丢失与显式重试 | 已通过 | 隔离CPU实测：指定测试container SIGKILL、exit137；回收前retry409，回收后同任务新attempt，重复键幂等、成功只发布1次。所有probe资源按UID回收；不是episode/step级原地恢复。 |
| 双真实π0.5并行 | 阻塞 | 02:03UTC容量快照32CPU/64,011.633MiB/2GPU，已有requests19.65CPU/21,446MiB；两份6CPU/28GiB/1GPU仍缺14,778.367MiB（14.432GiB）。历史namespace有各自入口和恢复引用，不能无条件全部停机凑内存。 |
| 单GPU评测及管理页既有证据 | 已通过 | GPU/资格/数据处理镜像沿用首轮digest；引用[首轮](workstation-launch-20261126.md)1配置/1调用/1episode、32计分步、任务成功0/1但执行异常0及资产/场景/任务查询。没有新增完整基准成绩，也未将旧GPU作业计作本轮新调用。 |
| GPU冷部署与迁移 | 待验证 | 已确认单作业容量和固定模型/输入具备；同机隔离空CRI方案的创建操作被自动审批要求具体目标授权，已集中请求，未绕过重试。当前另需先恢复登录及完成Registry轮换。此项不要求第二物理机；仍须真实网页、按digest冷拉取与调度/产物核对，CPU拉取不能代替GPU实测。 |

返回候选后自动预览新增2个 `dataset.preview`（03:41:31/03:41:37），使用仍现役的旧b7ae通用data镜像；
2个派生artifact、22个确切版本共286,692字节实际GET/SHA通过，均成功回收。
冻结点621版本仍全部在场，当前643；固定12run与唯一训练13组身份未变，没有新生成、导出或训练。
这些可重建预览缓存不在冻结点中，不为追逐缓存重新采集备份。

运维守卫核对4个namespace UID、原部署/StatefulSet UID、schema/authority、队列、直接task、输入预留和全量Worker Job/Pod，
故障回退不依赖候选健康。冻结与可读resume guard在单PG事务中，6个故障阶段实际注入均回滚ACTIVE，正常冻结后实际resume成功。
这些证明脚本防护，不替代上表正式恢复/回退执行。最终调度时需重新计算容量；队列global/default各4、等待120秒、dispatch6不是GPU并行能力。

## 当前登录事故与维护状态

读取节点认证配置时误将node-puller口令带入工具回执，随即启动该单一只读账号的轮换，凭据不写入本记录。
正式队列已关闭，reader已实测新值200/旧值401。CPU集群的容器重启触发k3d入口脚本内置强制drain，
04:31:34Z删除两个裸OIDC Pod，随后启动自动uncordon；有控制器的Pod换新UID。
原node、namespace、service、持久存储和控制器身份保留，守卫拒绝该漂移，正式GPU节点尚未重启。
这是维护方案未提前核对入口脚本行为造成的实际事故，不把Pod重建或原历史登录通过当作当前登录正常。

CPU active OIDC已按原spec重建，但原client材料尚待持有人本机无回显注入并重绑转发身份；
原candidate同样曾为Ready，且仍存在历史/按需入口引用，必须恢复，不能为通过守卫而退役。
CPU source/generated auth均为新值；
正式节点source为新值、generated仍为撤销的旧值，轮换未完成。新no-drain脚本已准备并做实际BusyBox
入口控制流、pidfd身份及故障测试（12项加原轮换14项通过），尚未执行正式停止/启动。
恢复流程要求两个原CPU接收Pod均Ready、精确新UID与转发实证，再封存独立新基线；保留原基线与事故记录。
完成两节点认证与CRI核对后计划先恢复节点调度、继续保持queue=false，交由新候选升级与健康复核后统一恢复原准入。
历史621版本恢复点不包含此后将发生的新训练，也不含已缺失的外部OIDC原client秘密材料。

候选接收Pod的hostAlias准备又发生一次操作错误：脚本仅在DELETE URL query放入dryRun=All，
DeleteOptions body未声明dryRun，原本声称只读的检查实际删除了刚重建、preflight失败且从未注入secret的
candidate `df037970-1287-4461-8eb9-65670504b42b`。05:19:21Z只读取证确认candidate不存在，
repair UID `f7c2409b-5c75-498c-af7f-fd15796f88e3`未变；命令返回码为0，原API响应正文/状态码未保留。
所有正式写操作已停，新candidate仅准备create-only恢复，尚未执行或取得Ready/登录证据。
旧candidate与当前repair的hostAlias均为本机fake-IP映射；当前repair映射通过provider DNS/TLS/JWKS核对，
不是已确认的真实公网IP，也未解决整机冷启动时的动态DNS恢复问题。

重复审批排查已将全局reviewer旧别名规范为auto_review，原会话本就解析为auto_review，故不将旧别名认定为已证实根因。
on-request、workspace-write及联网限制保留；已观察7条自动同步审核路由，后续采用固定脚本和明确子命令。
data1/data2、Docker/K3s/GitHub跨沙箱与动态命令不能复用窄规则是已识别因素；39次escalation调用不等于39次人工批准。
浏览器授权仍独立；GPU隔离目标创建被自动审核要求对应范围授权，待答请求不因本次配置规范而失效。

## 阻塞与本版禁用

| 项目 | 状态 | 真正缺少的条件 |
| --- | --- | --- |
| 第二位真实受邀成员 | 阻塞 | 获准身份、项目归属及其本人Chrome登录；再验最小任务、日志/产物、非成员项目列表/直链/产物拒绝。单账号及隔离权限测试不能代替第二人。 |
| OIDC原客户端恢复及当前登录 | 阻塞 | 原材料持有人在工作站本地无回显注入，完成原spec/新Pod UID、TLS leaf和转发绑定后再验真实登录。当前登录尚未恢复，凭据不经对话或Git。 |
| 第二物理节点 | 阻塞 | 第二台真实机器及网络、存储、设备条件；第二张GPU或同机VM不是第二物理节点。 |
| 整机无人登录冷启动 | 阻塞 | 真实无人登录重启窗口及恢复手段；用户级服务active或Pod重建不足以证明。 |
| ManiSkill、RoboTwin、RoboCasa及其他原生生成/benchmark | 本版禁用 | 正式缺完整profile/固定输入/权限/新资格组合；仓库与历史站的样本不能授予正式开放资格。RoboCasa MimicGen同样不在本版开放范围。 |
| RoboDojo、Simpler原生生成 | 本版禁用 | 保留既有原生还原/任务成功核验缺口；不以空样本或数据拼接补验。 |
| 实时采集、本机环境、Panda试运行、未开放结果对比 | 本版禁用 | 当前导航可见不等于执行允许；仍由网关限制。发布handler不代表完整实时采集器。 |
| 视觉/多GPU/多节点训练、episode/step级原地续跑 | 本版禁用 | 本版仅CPU数值BC最小闭环；Worker进程丢失的显式重试重新执行，未承诺从episode或step中间恢复。 |

## 清理与交付证据

最终新产物联合恢复通过后，完成本轮可安全删除对象的逐项清理与镜像引用盘点；历史项目和业务数据保留。
Docker只读计264个tag行/217个唯一image ID；本轮能确定归属的5个manifest/10个tag全部被现役、回退或验收引用。
删除候选0、实际镜像删除0；Helm3/4/5的13个业务镜像引用均保留。未把年龄、零容器或tag名当作无引用证明。
已删除的隔离CPU生命周期测试资源不涉及正式数据；其PG约69.5MiB、对象约376KiB，临时私密材料13,631字节。
以下是中间点退役后已封存的每个根**独立** `du -B1 -d1` 实占；根内hardlink只计一次，跨根共享使三个根不可直接相加。
先前多根同次du把部分共享字节计入先访问的.cache，得.runtimes220.288GiB；这是口径差，不是删除环境或本轮回收收益：

| 根目录 | 实占GiB | 主要保留内容 |
| --- | ---: | --- |
| `.cache/` | 202.636 | uv117.109、wheels30.887、uv-robotwin16.051、uv-robodojo-pi0514.891；安装与重建材料 |
| `.local-data/` | 162.841 | source-replay103.868、platform43.437、validation14.757、generation-inputs0.471；官方源与业务数据 |
| `.runtimes/` | 221.156 | envs133.684、sources43.051、assets41.469、tools2.453；仍被执行/恢复引用 |

`.models/`不展开。既有运行、回退、恢复及构建引用默认保留；禁止全局prune。已完成的export/native/web-lazy三个工作树及本地分支按清单普通remove/branch-d清理，释放329,977,856实占字节（314.691MiB）；先清理95项自建忽略缓存，未删历史证据、共享依赖或镜像。旧536训练validator树也已在依赖结束后清理，可从固定提交重建；当前交付树及新worker/API/Web修复树仍在使用。后续新构建和回归会改变占用，最终收尾需另作末次盘点。

本机证据根为 `/home/byd/Projects/sim-platform/.local-data/maintenance/round2-20261127/`，
下面路径相对该根；它们不是可由Git克隆恢复的附件。安全发布摘要不含凭据、原始日志、数据库或媒体。

| 证据 | 内容 |
| --- | --- |
| `formal-new/acceptance-table.json`、`acceptance-selection-current.json`、`browser-timeline.json` | 角色/版本/完整task/attempt/Job/Pod/profile/对象身份及Chrome时间 |
| `formal-new/*-object-readback.json`、`formal-AB-browser-content-proof.json` | 确切S3版本读回；A/B实际浏览器包关系 |
| `formal-new/browser-downloads/` | 大包、Helm4 A/B及Helm5既有B、训练报告/日志的实际Chrome字节与SHA回执；checkpoint待补 |
| `formal-new/training-download-log-readback.json` | 两次checkpoint API/Web200及9785字节，仅服务端发送证明 |
| `formal-new/post-freeze-cache-delta.json` | 冻结后仅2个预览/22派生版本增量；原621版本与固定核心身份仍保留 |
| `formal-new/collector-stop-proof.json` | 03:23:01Z正常停止只读采集，最后账本及短生命周期UID已保留 |
| `hardening-images/`、`hardening-chrome/browser-proof.json`、`hardening-regression/{full-result,push}.json` | c402标准构建、隔离镜像训练与实际本机Chrome；完整9768项回归及合后推送回执 |
| `registry-rotation/INCIDENT.md`、`interrupted-rotation-state.json`、`oidc-recovery/` | 当前登录维护事故、凭据轮换中断与恢复材料；不作为成功回执 |
| `oidc-recovery/candidate-unintended-deletion.json` | candidate准备请求误删的精确UID、argv/body形状、事件及repair未变证明；不含秘密 |
| `approval-routing/{README.md,config-change.json,verification.json}` | 审核路由排查、仅reviewer别名规范、自动同步审核观察及保留边界 |
| `regression/{full-result,combined-result}.json`、`web-lazy-session/final-code-ci.json`、`formal-chrome-recovery.json` | 本地失败原命令、修复组合覆盖、最终代码CI实际结论 |
| `libero-build/`、`capacity/REPORT.md`、`recovery/lifecycle-c3/REPORT.md` | 原生构建、资源/开放范围、隔离生命周期及限定清理 |
| `recovery/FINAL-REPORT.md`、`final-recovery-delivery-manifest.json`、`rollback-old-chrome-readback.json`、`rollback-rehearsal-result.json`、`rollback-return-chrome-readback.json` | 最终恢复、应用回退及返回候选的实际Chrome回执 |
| `worktree-cleanup/{REPORT.md,worktree-removal-result.json,image-cleanup-candidates.json,storage-after.json}` | 按清单限定清理、0镜像删除候选、每根独立实占口径 |
| `recovery/REPORT.md`、`sealed-formal-joint-recovery.json`、`final-recovery-timeline.json`、`final-source-training-readback.json`、`formal-new/recovery-*-independent-review.json` | 联合恢复、源端/恢复后训练前向、恢复守卫独立复审 |

候选标准操作包在 `/tmp/sim-training-deploy-20261127/final-candidate-c3f39af2/`，
Web5现场回执在 `/tmp/sim-web-only-deploy-20261127/final-live-proof.json`。
部署/迁移须从封存包核对22对象、完整profiles、准确路由、镜像digest、namespace UID和排空条件，
在独立目标恢复并读回后再切换；回退选择兼容schema的明确应用内容，保留同一数据权威。
data1最终033001恢复点、11/26点与现场回退记录保留。已有非秘密运维包稳定归档到
`/mnt/data2/sim-platform/projects/sim-owner-invite/ops/workbench-launch-20261127`：
141文件、3,741,359字节，SHA256SUMS本身SHA为
`827ab17d969f305b50a64004ce8788b0178aa9a02fa35bcd7351e95a712817c3`，140条内容摘要已独立核对。
这是事故前已验恢复/回退包；新的轮换修复、c402部署与发布附件仍待最终封存，不以旧包冒充新状态。


恢复工具依赖不是操作系统默认组件：需重建锁定Python环境、PG16客户端及驱动，再核对恢复脚本摘要。
训练检查器固定源码为 `536964969b187f02a1b6d4cc7d9b900e02781f41`，与c3运行代码一致；
临时工作树清理后，可从Git该提交重建 `/tmp/sim-platform-training-20261127`，
使用锁定的 `.runtimes/envs/lerobot-export/bin/python` 执行
`scripts/validation/validate_training_checkpoint.py --checkpoint <确切版本文件> --export <精确输入ZIP> --output <验证回执>`。
必须保留venv的 `bin/python` 路径，不将符号链接解析成基础解释器；本轮发现该问题并实测修复。
`/tmp`路径不会灾后自动存在，不能把工作树或本机已安装环境误列为备份自带内容。
