# SimLab 第二轮工作站上线验收

2026-11-27，北京时间。正式入口为 [sim.agtaguero.win](https://sim.agtaguero.win/)。
**交付草稿，尚未发布：当前正式部署为 Helm 管理修订 10，运行修订 8 的 c402 内容，Registry轮换已收尾。
新正式5step训练已成功并回收，覆盖原12组记录和新旧两份训练的联合恢复已通过；c402 正式应用回退、返回及两次 Chrome 读回均已通过。
维护事故后的正式登录、两份OIDC接收器及六个历史服务已恢复，原七个Failed Pod保留取证，旧emptyDir覆盖仍有未知范围。
浏览器checkpoint最终保存、GPU冷业务验收及外部依赖尚未齐全，不宣称整轮验收完成。**
本表以实际记录区分“已通过 / 待验证 / 阻塞 / 本版禁用”；未验范围不沿用其他版本的通过结论。

## 固定候选与身份

- 当前Web、Control与专用导出/训练Worker源码固定
  `c402579ce1392aa90d4c92dff86f5af243ecd54d`；LIBERO CPU回放继续使用
  `d5572ecfa485685925613d7499e628fdf79bcef9`。其他五种业务镜像沿用下表固定身份。
- 工作站 `byd-MS-7E06`，业务 `sim-launch-preview`、Worker `sim-launch-preview-workers`，
  Helm release `sim-workbench-launch-preview`。业务 schema23 与邀请 schema26 沿用各自原 authority。
- Chrome 身份是首位真实获准**普通成员**；外部项目 `sim-owner-invite` 对应内部 `default`。
  本轮没有第二成员登录证据。记录不含账号、令牌、Cookie、数据库口令或 OIDC 密钥。
- Helm4 部署 Control、CPU-data、新原生镜像及原 c3 Web；native/导出/A/B 在该身份执行。
  Helm5 于 `03:15:22.556Z` 开始、`03:15:31.504Z` 就绪，仅更换 Web 为 cf018；训练在 Helm5 提交。
  边缘修订21，实际 gateway48组，新增训练3组精确路由并保留原45组及项目权限。
  已实际回退到**管理修订6／修订3的内容**，再恢复为**管理修订7／固定候选内容5**；
  此历史回退结束于Helm7，内容是Control/训练Worker `c3f39af2` 与Web `cf018941`；
  manifest SHA `f1cc6925e8f77eb5c11353d6861f5f6976b8b1d35fcd3f9b7c34b834de8fdc39`。
- 当前c402依次包含 worker `023c3401`、
  API `ee2f4c91` 与 Web `c402579c`。9768项完整软件回归、标准镜像构建和隔离真实 Chrome 已通过；
  已线性合入并普通推送，代码合入时远端 `main` 精确等于该SHA；合后8项文档/布局检查通过。
  [c402 CI45944230172](https://github.com/agtaguero/embodied-sim-platform/actions/runs/45944230172)
  于05:25:20Z完成success；后续文档主线 `581e20cef863036cf5c8c6c6976a90382d75b15c` 的
  [CI45946053420](https://github.com/agtaguero/embodied-sim-platform/actions/runs/45946053420) 同样success。
  Helm8于07:04:21.097Z确认deployed，三种新镜像及两个专用profile按封包切换，edge21与gateway48组保持。
  当前manifest SHA `d93080944c2c26fe84aea79b03a02b3e6a351871629eb0bcb720b0a11080c504`；
  新联合恢复后07:27:56Z复核仍为Helm8，原两队列准入恢复，业务ACTIVE、无在途/未回收任务或输入预留。
  c402的新正式训练独立记录为T2，不继承c3/cf未重跑的现场通过范围。
- 拟发布 `workstation-2026.11.27-rc.1`，标记 prerelease、latest=false，远端已核对该名称无冲突，实际发布仍待完成。
  训练和交付改动均已进入 `main`，对应分支和工作树已清理。首份交付记录 `cc8bf3808721f41b48ae94bcac51f49b4b636cb8`
  已线性合入并普通推送，远端精确一致，合后8项文档/布局检查通过。
  现有 [workstation-2026.11.26](https://github.com/agtaguero/embodied-sim-platform/releases/tag/workstation-2026.11.26) 保留。

下表均是 manifest digest（前缀 `sha256:`），不是本机 config/image ID。
Registry 前缀为 `registry.sim-platform.internal:15445/workstation/`；下表列出管理修订 10 所运行的 8 种业务镜像。
模型、官方示范、权重和下载缓存不复制进新增镜像。

| 职责 / repository | 固定 source commit | digest | 运行时与拆分理由 |
| --- | --- | --- | --- |
| Web / web | `c402579ce1392aa90d4c92dff86f5af243ecd54d` | `77bd33157bf9fb14e54093cf6e180dee7fc366fdc5235473de3693643a4a68f3` | 静态工作台独立发布；含导出绑定、加载恢复、训练轮询与幂等键修复 |
| API、编排、迁移 / control | `c402579ce1392aa90d4c92dff86f5af243ecd54d` | `622000752bd4570564dfc932302a3d852e315f80d80ed2fd76fe9a9ac912e97e` | 同控制面镜像按进程角色复用；有界输入准入与结果状态读取 |
| LeRobot导出、训练 / cpu-data | `c402579ce1392aa90d4c92dff86f5af243ecd54d` | `ae1d383818ff1a797dc38c6c0e4f24e986ef925e2aefb9f75f6fd2aa9f84baf3` | LeRobot0.4.4/Torch2.7.1+cpu；独立profile/资源/输入合同，scratch与封存输出隔离 |
| LIBERO CPU回放 / libero-suite-replay | `d5572ecfa485685925613d7499e628fdf79bcef9` | `fbb6b8d6c9950ccbcf4c51106b0b707874ad885326fe185b7d9416ca066dd444` | 独立CPU仿真与llvmpipe；标准干净构建已实测 |
| CPU资产 / cpu-resource | `0b73486ebda60de7971439ec1338cb0810b18354` | `3b439c4c96dc3a61158e012c7b73ce3eba1954cb90e7cb7b7709b7aa4d53932e` | 沿用资源/场景原生依赖 |
| 既有CPU数据 / cpu-data | `0b73486ebda60de7971439ec1338cb0810b18354` | `b7ae8cd745376321ca1b8dba29b0a932850cd8a03a5453a8219a4fc25b4bf39d` | 沿用导入、预览、质检、发布处理身份 |
| 资格、采样 / qualification | `35f0dba231b2fc8d8fcfba9dc27ce31cdf20b6cf` | `344388132e87248e15548e30394dc8af7f03027bcf96b5fc9450363e370e13c8` | 同运行时按资格/采样profile分配资源 |
| LIBERO GPU / libero-native-pi05 | `2ac411eff309ccfd8c68c283ec408806b15b3054` | `55061187c42d15a69918fc9a48cc7185d911b19c8bce01c917a484a4bb22d750` | 策略与仿真同Pod；模型按固定对象引用供给 |

旧Helm5/7的三个digest保留在历史部署及回退包，不再作为当前表值。
c402镜像内隔离3episodes/194帧/5step优化及独立weights_only前向[1,7]通过；
正式T2另由真实Chrome提交，隔离镜像测试不计入正式训练次数。

数据库、版本桶、Registry、GPU插件是单独的基础设施，不能混入8种业务镜像数。
其沿用身份见首轮 `business/rollout-r3/image-inventory.json`，本轮固定配置见下文证据索引。
原生 profile `registered-libero-replay` SHA 为
`767723f39578dcf39f77746677b70f233f0da297d7f998190fbbe0adaf77d5d6`；
当前训练profile SHA为 `1cacc53114d0d172135974edbfd9652c9109ae4819be8fc741ba4834eb1b6a90`，
专用导出profile SHA为 `89966e3ec163d8cd039bb53d2243add462700ca01b34b18e6c6600bc3d1c4e89`。
T1历史训练profile为 `787d86d77a073791ed9123236f0cebb8690b6507b23d927a8e3a64e284b00cf3`。

## 软件、真实 Chrome 与本轮业务

| 项目 | 状态 | 固定证据与限制 |
| --- | --- | --- |
| R-151 导出回执竞态 | 已通过 | d4 修复在最终Web中保留。隔离真实Chrome让A晚于B返回，旧链接/交付状态立即撤销，迟到A不能覆盖B；两真实HDF5内容读回。正式Helm4的A/B另按下表实际提交、下载和校验，正式顺序导出不冒称发生了强制乱序。详见[专项记录](export-download-20261127.md)。 |
| R-156 小包错误的流式入口 | 已通过 | 独立Chrome注入长度和MIME错误，错误可读、当前包流式入口保留；未把“交给浏览器”称为字节校验完成。正式E3再验证真实大包。 |
| R-79 干净源码镜像可复建 | 已通过 | d557标准构建242.305秒，禁用成品层，实际执行依赖与源码安装；K3s按digest拉取15.634秒。新镜像在本轮N1/D3完成原生回放和官方导出，补齐[构建阶段记录](libero-clean-build-20261127.md)当时的待验项。 |
| Web加载失败恢复 | 已通过 | cf018完整Web439项、build/lint/format通过；实际构建产物四种加载错误场景通过。正式Helm5 Chrome读到 `index-CUhm8GUh.js`。03:29:27.960自然过期会话打开资产页，03:29:30.716实际CSS preload失败后出现正常登录界面；本人续登于03:30:44.317返回原 `#/resources/overview`。途中一次ERR_NETWORK_CHANGED经显式reload恢复；未改鉴权/TTL，也未把CSS拒绝推定为401。 |
| 本地平台组合检查 | 已通过 | 仅组合覆盖范围：c3完整命令9721通过、2失败、45跳过、25排除、1026.60秒，退出1；两失败仅文档导航和测试域目录。536修复后在合后主线全部tooling+训练合同208通过，运行源码不变。保留原失败日志，不将原完整命令改写为成功。 |
| cf018代码CI | 已通过 | [cf018 CI45931788769](https://github.com/agtaguero/embodied-sim-platform/actions/runs/45931788769) 实际success，software job于03:21:41Z完成；隔离PG、全Web、smoke、格式及固定Panda软件回归全部成功。与上述本地组合证据分别记录，不作为c402 CI。 |
| R-162至R-172训练修复 | 已通过 | c402软件修复与正式T2成功路径通过；取消/故障注入以软件和隔离验证为范围。包括输入元数据先验、128MiB/512维准入、版本条目SHA、拆分/非拆分取消、逐行可见错误、只读小报告、scratch隔离及结构校验；前端覆盖成功提交后新幂等键、RECOVERY_REQUIRED轮询/取消与短暂读取恢复。完整回归exit0：9768通过、45跳过、25排除、2项既有弃用警告，1027.18秒；隔离PG16/S3，排除native/gpu/egl。浏览器checkpoint保存仍单列待验。 |
| R-157及c402导出乱序Chrome | 已通过 | 隔离真实Chrome范围：不存在编号返回404且无保存/流式入口；真实E3的ZIP头200且大于16MiB保留准确流式入口，HTML200移除入口。B先于迟到A返回，A释放时aborted=true，仅B可保存；04:56:34.352Z实际Chrome收到110,956字节，SHA与正式B相同。事件等待10s超时不否定实收，也不证明最终命名保存；该页面使用本机隔离服务，未改变正式部署。 |
| N1 新原生资格样本 | 已通过 | Chrome新freeze/plan；NATIVE_VALIDATION，1配置/1候选/1成功episode，71动作/72观测；QC通过、终端真、T+1、llvmpipe、CUDA0。首末128×128图实际Chrome解码；官方验收登记通过。 |
| D3 真实训练数据 | 已通过 | 同一配方DATASET/TRAIN，3候选全部成功；demo42/43/44，71/63/60动作，共194训练帧，原始观测197。全部T+1/有限/终端/QC通过。属于官方原示范原生重放，不是新独立示范或轨迹扩增。 |
| E1/E3 官方LeRobot导出 | 已通过 | 专用Worker实际LeRobot0.4.4/v3写入和逐帧读取，分别1episode71帧、3episodes194帧；原生动作合同保留。逐确切VersionId、长度、SHA与ZIP CRC读回。 |
| E3 正式大包下载 | 已通过 | 实际字节范围； 正式Chrome收到20,400,894字节，超过16MiB；SHA与确切S3版本相同，ZIP13条目CRC通过。CUA download事件45秒超时，但Chrome实际暂存文件完整；不把事件超时当作丢包。 |
| 正式A/B参数切换 | 已通过 | Helm4范围； native1同数据集，动作边界A±1/B±2；4个状态观测无RGB。切B立即撤销A保存链和交付状态。两实际Chrome文件各110,956字节；71×7动作满足B=A/2，最大误差1.11e-16，native/obs/next_obs完全相同。Helm5于03:33:30.565点击读取既有B时清除已准备A链接，03:33:48.561保存B，实际110,956字节/SHA匹配。草稿ID输入本身保留上次已核对A；点击读取才替换当前回执，无新增任务。 |
| T1 c3 K3s训练闭环 | 待验证 | Helm5历史范围，待补浏览器checkpoint；Chrome提交并观察SUCCEEDED，5次真实优化、参数变化、有限损失、Worker重载与独立精确版本前向通过。报告/日志Chrome字节SHA匹配；checkpoint两次站点200/9785，未观察本机保存文件，不能以S3下载代替。 |
| T2 c402 K3s训练闭环 | 待验证 | Helm8新正式任务SUCCEEDED且已回收，6项观测/25维输入、5次优化、参数变化与有限损失；8个对象精确VersionId/长度/SHA及Worker/源端独立CPU前向[1,7]通过。与T1输入同一E3 ZIP，但观测选择不同；本机checkpoint最终保存仍待验。 |
| 最终命名保存 | 待验证 | 大包、A/B、训练报告/日志证实Chrome实际完整临时文件并归档；浏览器最终命名保存完成未观察。与“实际字节收到”分列。 |

Chrome操作时间为UTC；首反馈是按钮/状态首次可见反馈，不是任务执行时间。
首次观察含工具调用间隔，不能据观察差计算精确服务端延迟。全部本轮网页身份均为上述普通成员和同一项目。

| 操作 | Chrome点击 / 首反馈 | 网页业务编号 / 实测计数 |
| --- | --- | --- |
| N1冻结/提交 | 02:42:05.789 / 1348ms；02:43:26.226 / 1447ms | `gen-9f9ae57424004bc59d55`，plan `gplan-2d29a2245f5842cc9bd1`；1候选1episode |
| D3冻结/提交 | 02:56:28.857 / 296ms；02:57:19.105 / 203ms | `gen-56418521422145b99ea9`，plan `gplan-e44eaf758ed44e52b3ad`；3候选3episodes |
| E1 / E3 | E1验收登记首次观察02:45:38.490；E3点击03:01:37.900 / 275ms | `export-0c6e83b52c6b473cbdeb4397ef169e32` / `export-2a3a048746fb4712ac13896be2346859` |
| A / B | 03:11:15.400 / 256ms；03:12:11.388 / 241ms | `export-939aad6ca7c14d8d86cb49c799b441d1` / `export-33bf79e5d84f4ff0a8ebfc2faa0a96b2` |
| T1输入核验 / 提交 | 03:17:11.057 / 265ms；03:17:30.775 / 273ms | `2cb43d86-6de6-43c9-8df5-201f9afb8e34`；03:18:15首次观察成功，5steps |
| T2提交 | Chrome提交；账本接单07:16:12.806Z，未据此计算网页反馈延迟 | `dfb05eac-4f20-465f-8a24-5c4cbe2c5b34`；07:17:05Z精确对象读回已通过，5steps |

N1/D3合计2个生成作业、4次实际原生候选执行；两者都含demo42，跨作业去重仅3条官方源。
目录、冻结、检查、预览、发布、导出不计原生episode。N1、D3发布分别为
`publication-1925105136ba420da1c6` 和 `publication-e4bfe00a6358497884ed`。
02:39:51与02:55:11的首次冻结点击随会话到期，账本均无接单；续登后的两次有效freeze分别计一次。
第二个计划复用同一执行身份的冻结证据，实际新增generation.freeze Worker仅1个。

以下是本次现场捕获并与持久账本核对的实际UID，8项均已完成并回收。

| 操作 | task UUID | Job UID | Pod UID |
| --- | --- | --- | --- |
| N1 原生 | `8e8cfdae-4ea5-42bf-9514-34a0e1b4002a` | `0c19bef7-55b8-4dfa-9b31-29e678540d26` | `eef21727-73e1-4fc6-b36d-23defdc838d2` |
| D3 原生 | `4800f0a7-080f-454b-839b-152c20c0570e` | `49947240-cc85-4bcc-a4cb-45de624ff97e` | `2f39115f-f54f-4606-91eb-86a4f78f1711` |
| E1 导出 | `85cbd849-c4be-45ad-97f4-6bb89ddfa523` | `4e5dd3a8-5dfe-4a20-b31d-a90aa85d29f8` | `4e879f5a-df75-4a32-b2e4-b86bc88ec8d0` |
| E3 导出 | `50e2a568-aade-4904-b8a9-55010d17b4e9` | `e8452842-c107-475d-af10-481b89f5366c` | `2de95d35-4d5d-408a-ac3b-6473367439ef` |
| A 导出 | `441f0de7-4297-4c52-bb10-b85bf5939aad` | `d9ba4854-7e6a-4852-b6c1-455302d4607a` | `b6990958-916a-4c65-9ce1-6187e759aba6` |
| B 导出 | `6400cf23-a45f-4b66-8c5d-ebcc5048582a` | `ef32d861-b7fe-496a-a7f0-6d55c41dcb63` | `84d9587d-2a1c-41a2-93f3-df7befce87e3` |
| T1 c3训练 | `2cb43d86-6de6-43c9-8df5-201f9afb8e34` | `a6c16aa8-277f-4546-b47a-1fa6f676a826` | `76140d01-46a9-4ea2-8f5b-9a29d12e32aa` |
| T2 c402训练 | `dfb05eac-4f20-465f-8a24-5c4cbe2c5b34` | `17410a11-6fd4-46ec-a114-1c009d1c5e18` | `b2ac3584-b896-4aed-80da-4cf43cff4be9` |

数据集为 `dataset-gen-9f9ae57424004bc59d55` 和 `dataset-gen-56418521422145b99ea9`。
下表对象均已实际按确切S3版本读取；完整artifact ref、manifest SHA、object key、所有输出路径及发布Job/Pod见本机安全关联表。

| 对象 / artifact内路径 | 字节 | VersionId | SHA-256 |
| --- | ---: | --- | --- |
| E1 / `dataset.zip` | 7,527,058 | `67143926cd973d5817fbb46ffd9a0fa7` | `d4bb7a232c2a21ce76021fd21bce45733f1953d53297e58c05331741902c23fb` |
| E3 / `dataset.zip` | 20,400,894 | `6714383ece7990c6deef5fcdfa26052d` | `0cb0d8faad1fc7aad9bafefa6bbc2ec5536905311a4a077e58f841bbd3101293` |
| A / `dataset.hdf5` | 110,956 | `671437b9e0d59ad07308a402b9b1e606` | `d58789f8d9596e0b5e100b1c552435a32463093a28a0c55c237158971e793543` |
| B / `dataset.hdf5` | 110,956 | `671437acfd1eb189ffc222217dde4379` | `d28ecd534edc210cdf256125a89799a1dded1358cc85fa0a7a053dbebc914a52` |
| T1 checkpoint / `model/checkpoint.pt` | 9,785 | `6714376213ebf18ec9068a197de2ac48` | `f3f328625149fd691fc4c13f22709b8f65858b3340c693d876c1f3d5431c0412` |
| T2 checkpoint / `model/checkpoint.pt` | 11,001 | `67142a5bd1d4a86417310d09c45b09ce` | `8ef6a249a7a71e0666b73ffd646288b09d7308388d5cfd2d50ad62e73172ecbe` |

训练精确输入为E3的artifact `artifact://default/1b0a45e3-d42f-447b-b334-af2763c75c9f@1`、
`dataset.zip`及上表版本；数据集SHA为 `e47539bbb7ecd86f72668579baef21ef50e3d032ff6b193dff0ca49cddaa2190`。
报告核对Panda／MuJoCo／OSC_POSE、20Hz与原始7维归一化请求动作，保留源控制顺序，无隐式动作转换。
两次训练action=`action`；均steps5、lr0.001、batch32、hidden32、seed7，合计10次实际优化。
T1选eef_pos/eef_quat/gripper_qpos/joint_pos四项观测；T2另加gripper_qvel/joint_vel，共六项、25维输入。
因此T2是修复版上的新训练，不是T1四观测配置的原样复跑。
实际请求2CPU/4096MiB RAM/2048MiB暂存/0GPU；统一K3s准入、取消、回收与不可变发布合同，没有独立调度器。
T1损失依次0.23138499、0.23282461、0.23069575、0.21802089、0.21095601；
T2依次0.370527685、0.333363056、0.323062450、0.341094553、0.313481063。
两份checkpoint均独立CPU weights_only加载，前向输出[1,7]与各自报告一致。
T1输出为 `artifact://default/bd43b3de-ded8-41a3-8600-51fc9a13a142@1`，
`model/report.json` 3486字节，SHA `2e65f8679a337d79ed0a40a774ae5a63145d045ef886b9326cdf011f70f6ddf5`；
`worker.log` 452字节，SHA `703ff0fb3397d352a08aa4608f0a24ed9199a0e7add5a341f5d1721ba3a65d66`。
T2输出为 `artifact://default/dc696aec-c859-4c51-9dd2-d9e7ec319893@1`，
attempt `attempt-9ec1a0c9c1a849d3afae754c2d1f0834`；报告3532字节、SHA
`674a5fb1d933d476c1078ba19c782451b0beb27ffc14c143fec81baa90be1be8`，日志450字节、SHA
`ec1c163f7e062644e6a28b7e337fe126223e0abe83a90dacc45cbdacae93b84f`。
此项只证明数值状态到动作MLP行为克隆管线，不训练视觉策略，不承诺机器人任务成功率。

## 恢复、回退、迁移与容量

| 项目 | 状态 | 证据与适用边界 |
| --- | --- | --- |
| 首个本轮联合恢复 | 已通过 | 数据点已退役。`sim-owner-invite-round2-joint-20261127t015038z`当时覆盖rev3原评测、回放、数据集、训练交接ZIP；322确切版本、业务154表/103artifact revisions，独立恢复通过。最终033001点精确覆盖其全部版本与历史行后，04:08:44.162586Z按清单删除190文件/14目录，释放data1实占13,169,184,768字节（约12.264GiB）；保留精简证据及逐文件SHA，原015038数据点不再可用。 |
| c3新产物联合恢复 | 已通过 | 历史点 `sim-owner-invite-round2-joint-20261127t033001z`，196文件/13,292,436,910字节、621确切版本；旧4组+新8组原生/发布/导出及T1覆盖。隔离恢复、12组固定task/Job/Pod/镜像/artifact身份及A/B内容通过；T1与精确输入重载前向[1,7]通过。核心读回34.012秒；窗口03:25:27.637至03:28:36.720，共189.083秒；冷复制100.322秒。冻结03:25:31.527995Z；仍保留供GPU隔离目标，不包含后来的T2。 |
| c402新产物联合恢复 | 已通过 | 新点 `sim-owner-invite-round2-c402-joint-20261127t072736z`：196文件/13,293,154,435字节，676确切版本/13,283,646,105对象字节，业务154表/140artifact revisions。独立PG/S3恢复、原12组run/A/B及T1/T2的精确输入/checkpoint读回通过，两模型独立CPU前向[1,7]通过。源窗口07:20:47.783587至07:25:16.516011Z，共268.732秒；对象离线复制115.213秒；独立恢复读回63.574秒。07:27:56Z确认Helm8、原准入/编排2副本恢复、源ACTIVE，独立容器/网络剩余0。manifest SHA `5c9e7900731c359783db18f459dff1ae707c6b2ba96b41bf80c6b30fbfcb3c0c`。 |
| c402 正式应用回退与返回 | 已通过 | 07:47:05Z 进入管理修订 9（内容 7），07:55:42Z 返回管理修订 10（内容 8）。原普通成员在两个版本均读到 T2 的 5 次优化、194 帧、相同的五个 loss，以及 checkpoint 的页面元数据（11,001 字节、SHA 和 VersionId）。全程只读该训练。07:56:53Z 两条队列恢复原准入，源库 ACTIVE，8 份对象按原版本读回一致。两次队列回执相隔 641.790 秒。 |
| 早期正式应用回退与回候选 | 已通过 | 管理6/content3→管理7/content5，Helm操作分别13.057秒/12.40587秒，03:40:41.006Z返回固定候选并恢复原准入；实际Chrome旧脚本 `index-D_-x167E.js` 读原dataset元数据与 `export-f8bec70e831d460e823864f1cf859a72` 的7,527,059字节，SHA/ZIP CRC通过。预览需新Worker而被ADMISSION_PAUSED拒绝，没有把拒绝当预览通过或新增任务。旧版无training API，该阶段未使用。03:41:46.465Z真实Chrome读到原训练SUCCEEDED、5steps/194frames、相同loss/checkpoint SHA/Version；未新增训练。实际checkpoint浏览器文件仍单列待验。 |
| c3编排器重启 | 已通过 | 隔离CPU实测：新namespace/authority/桶，60s probe运行中替换leader；epoch1→2，同task/attempt/Pod继续成功，只发布1次。正式Chrome、GPU进程与训练中间态不由该探针证明。 |
| c3 Worker丢失与显式重试 | 已通过 | 隔离CPU实测：指定测试container SIGKILL、exit137；回收前retry409，回收后同任务新attempt，重复键幂等、成功只发布1次。所有probe资源按UID回收；不是episode/step级原地恢复。 |
| 双真实π0.5并行 | 阻塞 | 02:03UTC容量快照32CPU/64,011.633MiB/2GPU，已有requests19.65CPU/21,446MiB；两份6CPU/28GiB/1GPU仍缺14,778.367MiB（14.432GiB）。历史namespace有各自入口和恢复引用，不能无条件全部停机凑内存。 |
| 单GPU评测及管理页既有证据 | 已通过 | GPU/资格/数据处理镜像沿用首轮digest；引用[首轮](workstation-launch-20261126.md)1配置/1调用/1episode、32计分步、任务成功0/1但执行异常0及资产/场景/任务查询。没有新增完整基准成绩，也未将旧GPU作业计作本轮新调用。 |
| GPU冷部署与迁移 | 待验证 | 同机隔离空CRI目标、单卡资源边界、唯一可写authority切换与清理范围已由本人明确授权；独立PG/S3已恢复033001点的621版本并保持FROZEN。Registry收尾及Helm8部署已完成，GPU业务仍未开始，须在后续串行窗口完成真实网页、按digest冷拉取和调度/产物核对。此项不要求第二物理机，CPU拉取不能代替GPU实测。 |

历史返回Helm7后自动预览新增2个 `dataset.preview`（03:41:31/03:41:37），使用仍现役的旧b7ae通用data镜像；
2个派生artifact、22个确切版本共286,692字节实际GET/SHA通过，均成功回收。
当时621版本仍全部在场，总数643；固定12run与T1身份未变。此后T2另有新增输入/输出，按新恢复点采集。
033001不覆盖之后派生缓存或新业务；本次新增恢复由T2产物驱动，不为每次页面缓存反复采集。

运维守卫核对4个namespace UID、原部署/StatefulSet UID、schema/authority、队列、直接task、输入预留和全量Worker Job/Pod，
故障回退不依赖候选健康。冻结与可读resume guard在单PG事务中，6个故障阶段实际注入均回滚ACTIVE，正常冻结后实际resume成功。
这些证明脚本防护，不替代正式恢复/回退执行。点名称是封存标识；数据覆盖以冻结时刻为准。
本次未测持续写入/突发故障RPO，核心读回耗时不含人工材料和身份入口重建，不是端到端故障RTO。
新采集保持原Deployment、StatefulSet、Service和PVC身份；编排器缩容恢复及对象离线复制产生的正常Pod换代
记入 `source-restored.json`，后续守卫须使用明确换代回执，不能覆盖原基线。033001与11/26原点保持不变。
最终调度需重新计算容量；队列global/default各4、等待120秒、dispatch6不是GPU并行能力。

## 维护事故、恢复及当前限制

读取节点认证配置时误将node-puller口令带入工具回执，随即启动该单一只读账号的轮换，凭据不写入本记录。
维护窗口关闭正式队列，reader实测新值200/旧值401。CPU集群的容器重启触发k3d入口脚本内置强制drain，
04:31:34Z删除两个裸OIDC Pod，随后启动自动uncordon；有控制器的Pod换新UID。
原node、namespace、service、持久存储和控制器身份保留，原始守卫拒绝该漂移。
这是维护方案未提前核对入口脚本行为造成的实际事故；原基线和失败记录保留，未把重建的新UID改写成原UID。

候选接收Pod的hostAlias准备又发生一次操作错误：脚本仅在DELETE URL query放入dryRun=All，
DeleteOptions body未声明dryRun，原本声称只读的检查实际删除了刚重建、preflight失败且从未注入secret的
candidate `df037970-1287-4461-8eb9-65670504b42b`。05:19:21Z只读取证确认candidate不存在，
repair UID `f7c2409b-5c75-498c-af7f-fd15796f88e3`未变；命令返回码为0，原API响应正文/状态码未保留。
对应实际K3s版本的官方apiserver源码确认：非空DeleteOptions body走body解码，query参数不会合并进去。
后续恢复脚本删除该请求路径，仅使用新对象缺失检查和单次create，不再使用DELETE dry-run。

本人已在本机无回显注入原客户端材料，active repair恢复为
`f7c2409b-5c75-498c-af7f-fd15796f88e3`，原入口转发完成受审重绑。
05:30:49Z前实际Chrome以原账号重新登录并读回原LIBERO记录 `6962fbfc6d2c4325`。
candidate按create-only重建为 `5afc5c4b-4f6c-4024-8fec-ddbdc5e351a6`；仅补已核对的同provider
hostAlias与其专属NetworkPolicy单一 `/32` 映射，其他身份、Secret引用、RBAC和镜像保持。
7次preflight退避历史保留，成功init容器身份、unlock的0400/UID65532落盘、proxy Ready、严格TLS与
`/ping`、`/ready`、匿名`/oauth2/auth`分别200/200/401均已读回。两原接收器都恢复，未新建OIDC客户端。
hostAlias是本机fake-IP映射，不是固定公网IP；整机冷启动时的动态DNS恢复仍未验。

本人同一条本机命令另生成独立AES-GCM/scrypt恢复密文，口令由本人持有；O_EXCL、0600写入后，
该命令实际读文件解密比较成功，再向固定candidate传送原材料。代理仅核对137字节密文的权限、元数据与SHA，
未读取口令或解密。此密文独立于033001联合恢复点；tmpfs接收成功本身不被称为备份。
CPU恢复使用另存的新基线及两份新UID证明，原基线未改；历史关闭的candidate入口未重新开放。

正式GPU节点随后按经实际BusyBox与pidfd验证的no-drain路径停止子进程并启动，避免了wrapper强制删除Pod，
但维护前又遗漏了全namespace裸Pod的 `restartPolicy: Never`。05:58:13Z，两个历史项目中的7个原Pod
同UID进入Failed/exit255；“UID仍在”不代表服务或emptyDir得到保留。启动还存在异步uncordon窗口，
后续通过wrapper启动完成证据与完整taint的UID/RV条件更新重新cordon；原NoSchedule及本轮独立屏障均保留。
07:03:24.291Z轮换收尾完成：两节点Registry/CRI核验通过，恢复原节点调度及Docker `unless-stopped`，
删除本轮helper和旧负向验证口令。准入当时保持关闭，Helm8健康复核后恢复原值；原事故和逐阶段回执保留。

六个可恢复服务已以唯一新Pod名create-only恢复，原七个Failed对象全部保留。
只更换名称、两条恢复注解及 `Never→Always`；原镜像、资源、Secret/ConfigMap、hostAliases、卷与Service不变。
创建前核对旧CRI任务、历史PID及Pod cgroup均无进程，同PVC无其他活动挂载；PGDATA与pg_control的设备号/inode固定，
PG_VERSION16和原Retain卷身份明确。19类namespace对象及4个PV共146对象的ownerReference图无原Pod直接或传递GC依赖。
两个PG的全部非系统schema、可连接业务库/邀请库、表行数、序列、ACL及原authority已读回；
重启前未采全库内容指纹，故不声称全表字节完全相等。readonly桶实际0版本；Dex及两网关通过严格TLS、原mTLS或
匿名路由读回，临时localhost转发均已关闭。原Secret中的Dex静态身份配置保留，旧内存会话不能重建；
历史按需入口仍关闭，其硬编码旧Pod名/UID的运维操作需另行受审重绑，不能用新Ready自动代替。

第七个旧import `trial-object` 的精确emptyDir已不存在，未创建空副本冒充恢复。
它在2026-11-26T12:49:24Z已退出Service选择；切流后12:49:37Z的原UID直连清单确认当时0对象/版本/删除标记/分片上传。
当前唯一端点仍是原data2 StatefulSet Pod和Retain PVC/PV。其本项目authority下的后续导入任务
`67fe0afc-47df-44c6-9db8-1be566bb00c0` 与 `dataset-ecdece104c9241f2b432` 已按当前PG绑定读回，
14份精确VersionId共32,837字节全部GET/SHA通过。旧实例最后空清单之后是否存在人工直连写入无法证明，
因此旧emptyDir数据覆盖仍未知；旧Failed和41份已核SHA的迁移证据保留，不将其归入“7项全部恢复”。
该非现役实例的未知范围不替代现役data2恢复结果，也不要求反复搜索无法证实的负事实。

节点重启后GPU插件因inotify实例配额出现EMFILE。本人报告完成有界临时调整，代理06:25:09Z独立读回
`max_user_instances=512`、`max_user_watches=65536`、`max_queued_events=16384`；原插件UID与镜像不变，
Ready且NVML可见两卡、GPU allocatable为2。代理未执行sysctl或再次重启/删除插件，原29次重启历史保留。
512为当前临时值，未宣称已持久化或整机冷启动验证；插件恢复不等于新的GPU冷目标业务验收。

后续节点维护必须先列出**全namespace**的裸Pod、restartPolicy、emptyDir及tmpfs身份材料、持久卷和恢复入口，
验证原进程已停且不会双写，再确定每个对象的可恢复方式。需同时核对入口wrapper的退出drain和启动uncordon行为、
异步启动完成条件、唯一NoSchedule屏障与完整原taints、Docker自动重启策略、失败时的明确恢复阶段。
Pod UID、Ready、数据读回和秘密恢复分别留证，不能相互替代；临时放宽的健康集合只能用明确旧→新映射说明，
不能覆盖或改写原基线。c402部署及T2均发生在上述服务恢复、Registry收尾之后。

审批路由排查仅规范reviewer旧别名，未证明它是重复审批根因；沙箱、联网和独立浏览器授权仍保留。
后续采用受审固定脚本及明确子命令，GPU隔离目标继续按本人已授权范围串行操作。

## 阻塞与本版禁用

| 项目 | 状态 | 真正缺少的条件 |
| --- | --- | --- |
| 第二位真实受邀成员 | 阻塞 | 获准身份、项目归属及其本人Chrome登录；再验最小任务、日志/产物、非成员项目列表/直链/产物拒绝。单账号及隔离权限测试不能代替第二人。 |
| OIDC原客户端恢复及当前登录 | 已通过 | 两原接收器的新UID、原客户端本机注入、严格TLS及active入口重绑已核对；实际Chrome原账号登录并读旧记录。独立口令密文已由本人创建及实际解密比较，代理仅核元数据/SHA；不替代整机无人登录冷启动。 |
| 旧import emptyDir数据覆盖 | 待验证 | 原非现役Pod的emptyDir缺失；最后确证空之后的人工直连写入范围未知。原Failed与迁移证据保留，现役Retain data2的14版本已独立读回；不创建空实例伪称旧数据已恢复。 |
| 第二物理节点 | 阻塞 | 第二台真实机器及网络、存储、设备条件；第二张GPU或同机VM不是第二物理节点。 |
| 整机无人登录冷启动 | 阻塞 | 真实无人登录重启窗口及恢复手段；用户级服务active或Pod重建不足以证明。 |
| ManiSkill、RoboTwin、RoboCasa及其他原生生成/benchmark | 本版禁用 | 正式缺完整profile/固定输入/权限/新资格组合；仓库与历史站的样本不能授予正式开放资格。RoboCasa MimicGen同样不在本版开放范围。 |
| RoboDojo、Simpler原生生成 | 本版禁用 | 保留既有原生还原/任务成功核验缺口；不以空样本或数据拼接补验。 |
| 实时采集、本机环境、Panda试运行、未开放结果对比 | 本版禁用 | 当前导航可见不等于执行允许；仍由网关限制。发布handler不代表完整实时采集器。 |
| 视觉/多GPU/多节点训练、episode/step级原地续跑 | 本版禁用 | 本版仅CPU数值BC最小闭环；Worker进程丢失的显式重试重新执行，未承诺从episode或step中间恢复。 |

## 清理与交付证据

c3联合恢复通过后完成一轮限定清理；c402新点与GPU后续仍有依赖，未继续删除历史项目、数据或镜像。
早期Docker盘点为264个tag行/217个唯一image ID，当时本轮5个manifest/10个tag均被现役、回退或验收引用。
该轮删除候选0、实际镜像删除0，Helm3/4/5的13个业务镜像引用保留；不是新增c402镜像后的末次库存。
未把年龄、零容器或tag名当作无引用证明。
已删除的隔离CPU生命周期测试资源不涉及正式数据；其PG约69.5MiB、对象约376KiB，临时私密材料13,631字节。
以下是中间点退役后已封存的每个根**独立** `du -B1 -d1` 实占；根内hardlink只计一次，跨根共享使三个根不可直接相加。
先前多根同次du把部分共享字节计入先访问的.cache，得.runtimes220.288GiB；这是口径差，不是删除环境或本轮回收收益：

| 根目录 | 实占GiB | 主要保留内容 |
| --- | ---: | --- |
| `.cache/` | 202.636 | uv117.109、wheels30.887、uv-robotwin16.051、uv-robodojo-pi0514.891；安装与重建材料 |
| `.local-data/` | 162.841 | source-replay103.868、platform43.437、validation14.757、generation-inputs0.471；官方源与业务数据 |
| `.runtimes/` | 221.156 | envs133.684、sources43.051、assets41.469、tools2.453；仍被执行/恢复引用 |

`.models/`不展开。既有运行、回退、恢复及构建引用保留，禁止全局prune。
已完成的export/native/web-lazy工作树及分支按清单普通remove/branch-d清理，释放329,977,856实占字节（314.691MiB）；
先清理95项自建忽略缓存，未删历史证据、共享依赖或镜像。旧536训练validator树已清理，可从固定提交重建；
表中数字记录中间恢复点退役时的占用。当时为发布草案和联合恢复保留的两个工作树已退役。
发布草案从 Git 读取固定提交 `6e34a884` 的验收文档。本次分支、工作树和磁盘核对记录位于本机
`.local-data/maintenance/main-only-20261127/result.json`。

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
| `hardening-images/`、`hardening-chrome/browser-proof.json`、`hardening-regression/{full-result,push,ci-final,ci-main-581e20ce}.json` | c402标准构建、隔离镜像训练与实际本机Chrome；完整9768项回归、推送及c402/581两次CI成功；不作为正式部署证据 |
| `hardening-formal/{training-acceptance-summary,training-exact-object-readback,training-independent-forward}.json` | Helm8正式T2的attempt/Job/Pod/镜像、6项观测/25维、5steps、8份精确对象及独立前向；浏览器保存另验 |
| `rollback-c402/{result,chrome-back,chrome-return}.json` | c402 回退与返回的修订、manifest、原两项准入、T2 精确对象及两个版本的正式 Chrome 读回 |
| `recovery-c402/{final-recovery-preflight,final-training-selection,source-training-readback}.json` | 实际Helm8与新旧训练晚绑定、恢复前排空及两模型独立前向 |
| `recovery-c402/{sealed-formal-joint-recovery,final-recovery-postflight}.json`及新点 `source-restored.json` | 072736新点676版本、原12组及两训练独立恢复、精确读回、原准入返回、控制器Pod换代与独立资源清理 |
| `registry-rotation/INCIDENT.md`、`registry-rotation/interrupted-rotation-state.json` | 原登录维护事故及轮换中断记录；历史失败不改写为成功 |
| `registry-rotation/no-drain-state.json`及其关联reconciliation/Registry核验回执 | 07:03:24Z已finished：原调度/自动重启策略恢复、认证及限定清理；旧7Failed与新6Ready明确映射，原基线保留 |
| `oidc-recovery/{cpu-recovered-proof,candidate-ready-recovery,chrome-login-restored}.json` | 两原OIDC接收器恢复、原客户端本机注入与独立密文元数据、严格TLS、active入口重绑及真实Chrome原账号登录 |
| `oidc-recovery/candidate-unintended-deletion.json` | candidate准备请求误删的精确UID、argv/body形状、事件及repair未变证明；不含秘密 |
| `failed-barepod-recovery/{first-three,second-three}/`、`failed-barepod-recovery/{owner-ref-audit,process-ownership}.json` | 原7个Never/Failed对象、6个唯一新名create-only、原进程停止/卷身份/GC引用守卫、PG/S3真实读回；原Failed和原基线保留 |
| `failed-barepod-recovery/last-three-tls-readback.json` | Dex discovery/JWKS、import网关及readonly mTLS匿名路由严格TLS实际读回；临时转发已关闭，历史入口未开放 |
| `failed-barepod-recovery/seventh-object-disposition-evidence.json`、`failed-barepod-recovery/first-three/import-data2-data-readback.json` | 第七旧emptyDir缺失及未知覆盖范围；41份迁移证据逐SHA、原Service唯一data2路由与本项目14版本实际读回 |
| `registry-rotation/{inotify-recovery-final,inotify-agent-observation-20261127T062509Z}.json` | 本人临时限额调整报告与代理独立读回、原插件Ready/两GPU可见；不是冷部署业务证明 |
| `approval-routing/{README.md,config-change.json,verification.json}` | 审核路由排查、仅reviewer别名规范、自动同步审核观察及保留边界 |
| `regression/{full-result,combined-result}.json`、`web-lazy-session/final-code-ci.json`、`formal-chrome-recovery.json` | 本地失败原命令、修复组合覆盖、最终代码CI实际结论 |
| `libero-build/`、`capacity/REPORT.md`、`recovery/lifecycle-c3/REPORT.md` | 原生构建、资源/开放范围、隔离生命周期及限定清理 |
| `recovery/FINAL-REPORT.md`、`final-recovery-delivery-manifest.json`、`rollback-old-chrome-readback.json`、`rollback-rehearsal-result.json`、`rollback-return-chrome-readback.json` | c3历史033001恢复、应用5→3→5内容回退及Chrome读回；不是c402应用回退证明 |
| `worktree-cleanup/{REPORT.md,worktree-removal-result.json,image-cleanup-candidates.json,storage-after.json}` | 按清单限定清理、0镜像删除候选、每根独立实占口径 |
| `recovery/REPORT.md`、`sealed-formal-joint-recovery.json`、`final-recovery-timeline.json`、`final-source-training-readback.json`、`formal-new/recovery-*-independent-review.json` | 联合恢复、源端/恢复后训练前向、恢复守卫独立复审 |

当前c402部署包为 `/tmp/sim-hardening-rollout-20261127/`，
实际Helm8回执 `deployed-closed-proof.json`；旧c3候选包及Web5回执仅记录各自历史执行。
部署/迁移须从对应封存包核对对象清单、完整profiles、准确路由、镜像digest、namespace UID和排空条件，
在独立目标恢复并读回后再切换；回退选择兼容schema的明确应用内容，保留同一数据权威。
data1当前072736恢复点、历史033001/11/26点及现场回退记录保留。已有非秘密运维包稳定归档到
`/mnt/data2/sim-platform/projects/sim-owner-invite/ops/workbench-launch-20261127`：
141文件、3,741,359字节，SHA256SUMS本身SHA为
`827ab17d969f305b50a64004ce8788b0178aa9a02fa35bcd7351e95a712817c3`，140条内容摘要已独立核对。
这是事故前已验恢复/回退包，内部字节不再修改。新的轮换修复、c402部署/恢复与发布附件仍待独立归档，
不以旧包冒充新状态。已执行脚本锁定当时revision/UID，不能在当前管理修订 10 直接重跑；新窗口须重新prepare并核对现场。


恢复工具依赖不是操作系统默认组件：需重建锁定Python环境、PG16客户端及驱动，再核对恢复脚本摘要。
当前训练检查器使用固定提交 `c402579ce1392aa90d4c92dff86f5af243ecd54d`。
在本机仓库根目录，将 `.local-data/maintenance/main-only-20261127/with-c402-source` 放在需要该源码的原命令前。
启动器在命令执行期间提供 `/tmp/sim-platform-training-ui-20261127`。恢复包照常核对提交与源码摘要，旧新模型分别在各自任务目录中验证。
历史033001包使用 `536964969b187f02a1b6d4cc7d9b900e02781f41`，对应源码仍可从Git重建。
灾后应按所选包重建准确提交与锁定依赖，再
使用锁定的 `.runtimes/envs/lerobot-export/bin/python` 执行
`scripts/validation/validate_training_checkpoint.py --checkpoint <确切版本文件> --export <精确输入ZIP> --output <验证回执>`。
必须保留venv的 `bin/python` 路径，不将符号链接解析成基础解释器；本轮发现该问题并实测修复。
`/tmp`路径不会灾后自动存在，不能把工作树或本机已安装环境误列为备份自带内容。
