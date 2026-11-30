# 单机 K3s 公网试用入口

2026-11-30，北京时间。试用入口为 [SimLab 公网试用](https://sim-trial.agtaguero.win/)。截至 10:43，本机 Google Chrome 已用获批邮箱通过外层 Cloudflare Access，访问试用源站。页面显示 `Trial login is awaiting activation.`。业务 OIDC 客户端凭据等待在工作站的专用终端录入。此时工作台未开放，三条公网业务流程均未提交。

## 已发布的入口

| 项目 | 本次核实 |
| --- | --- |
| 域名与边缘登录 | 发布前，Google 和 Cloudflare 两个公共 DNS 解析器均返回 NXDOMAIN。发布后，各返回两个 A 记录。匿名 HTTPS 请求收到 302，跳往站点的 Cloudflare Access 团队域名。10:43，本机 Chrome 在试用域名的 `/cdn-cgi/access/get-identity` 确认当前登录邮箱与唯一获批邮箱相符。 |
| 隧道与源站 | 新增一条精确主机名路由，目标为本机 `127.0.0.1:18994`。隧道校验试用站的证书名称、专用 CA 和 Access 应用 audience。源站启用前，首页、回调、会话接口和合成接口均返回 403、`no-store`。 |
| 真实 OIDC | 新建试用专用 OIDC 应用，精确回调为 `https://sim-trial.agtaguero.win/oauth2/callback`。接收器配置为授权码加 PKCE，客户端要求密钥，访问范围沿用单邮箱策略。试用发行方的发现端点可读，签名公钥 2 把。 |
| 业务与身份隔离 | 项目 `libero-demo` 使用候选命名空间 `sim-step3-paired`、独立于正式站的 schema 26 业务库、data2 对象卷。新身份库 `public_trial_directory` 使用 schema 27，已有 1 个普通会员邀请、1 个项目绑定、0 个站点管理员。在业务回调前，账号的 OIDC subject 为空。 |
| 版本 | 候选 Helm `step3` 修订 3。网页、API、编排器、CPU 导出镜像，及 OpenPI/LIBERO、RoboCasa 执行配置逐项匹配既有回执。扩增配方为 `robocasa.CloseBlenderLid.mimicgen.v1`，固定输入为 `d3-3`。 |

## 公网业务验收

下列为此候选版本的操作入口。网页校验、排队、执行和下载耗时均待真实会员提交后采集。

| 流程 | 会员操作 | 当前证据 |
| --- | --- | --- |
| 资产与场景 | 在资源中心选择 LIBERO 的 `stable_hope_objects/butter/butter.xml` 可组合刚体，打开预览，在概览点「用此资产创建场景」。调整位置，点「保存新版本」，离开后再打开保存的版本核对资产与位置。 | 候选库已核对固定版本 `ver_6bb8f058b9ee49b08a37cbdc570c6463`。待公网保存、重开。 |
| LIBERO 单回合 | 在原生 LIBERO 评测选择 π0.5 与将黑碗放到盘子上的单回合方案，点「核验安装与方案」「冻结并创建任务」「执行全部未开始配置」。从完成的案例查看原生结果并播放录像。 | 候选库已核对模型 `3e9966ec32014ae7`。待公网提交、K3s 执行与录像。 |
| RoboCasa 扩增 | 在「新建数据合成」选择 RoboCasa、`CloseBlenderLid`、「原生验收」「示范扩增」，目标 1 条、最多 12 个候选、seed 1062。点「检查并冻结计划」「开始原生验收」。获得合格轨迹后，点「官方导出、读回并登记验收」「下载已核验的 LeRobot v3」。 | 已核对候选配方和已发布版本。待新任务产出、异步登记、浏览器下载与 data2 确切版本比对。 |

## 正式站与切换门槛

10:11 和 10:37 两次采样，正式站业务库均为 schema 23、ACTIVE，全局和项目接单均开启，排队数均为 0。正式站 7 个业务 Pod 全部就绪，UID 逐一相同，Helm 修订保持 10。公网匿名 302、正式源站匿名 401、原回退入口 403。隧道配置版本由 21 变为 22。移除新增试用主机名后，配置 SHA-256 与发布前同为 `80f76f8f83a1dbf03388d0dbc38586231212ef51ec01bc43bdeae59a423ccfef`。

正式切换仍须单列验证第二个真人账号的审批与撤权、整机重启，以及 data2 整盘故障后的签名密钥和站点证书恢复或重签。本次未执行这三项，也未切换正式流量。原隔离环境的代表性评测、三种合成、异步导出和 data1 恢复沿用既有回执。[单机部署计划](../design/roadmap.md#单机部署实施计划) · [登录迁接](single-node-login-handoff-20261130.md) · [固定输入、异步导出与恢复](single-node-prepared-generation-20261130.md)

本机精简回执保存在 `.local-data/maintenance/single-node-public-trial-20261130/`。试用接入脚本保存在 data2 的 `projects/sim-public-trial/ops/public-entry-20261130/`。在专用终端录入凭据后，试用接收器通过 TLS、匿名鉴权拒绝和 PKCE 重定向检查，才会接管本机试用端口。
