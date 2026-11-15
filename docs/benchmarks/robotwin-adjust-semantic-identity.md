# RoboTwin adjust_bottle 的语义资产绑定

`robotwin.adjust_bottle.clean.script.v1` 和
`robotwin.adjust_bottle.randomized.script.v1` 改用仓库登记的
`robotwin_adjust_bottle_expert`，release 为 `1.1.0`。
这两项是新的执行身份，原 `robotwin_expert` 小批门禁不会匹配。
旧报告与门禁条目保留为历史记录；必须按新身份重新完成原生小批和正式验收后
才能更新准入。CPU 测试和目录校验不能替代原生轨迹验收。

后续验收使用 `scripts/validation/validate_generation_capability.py --recipe-id`
进入当前目录、冻结计划和真实 worker 链，保存新的独立输出。只运行旧专家诊断
入口或手工构造旧 provider 的 spec，不能验证本 wrapper。

原生 `check_success` 使用选中瓶子的第 0 个 functional point，以及专家选定的
左右臂分支。此前通用 RoboTwin 资产检查未绑定这两个模型的 functional JSON
和机器人配置的完整内容。新执行字段 `robotwin_adjust_semantic_assets` 补充绑定：

| 源目录相对路径 | 本轮已审字节数 | SHA-256 |
| --- | ---: | --- |
| `assets/objects/001_bottle/model_data13.json` | 7702 | `a0b94d276bf41e03a7b0c2fa7f8352c8c45b7bcaa8db2925328955fc8e18ef1f` |
| `assets/objects/001_bottle/model_data16.json` | 7704 | `1c7fa677c6879c2ff3b31b0bb1e433330a9ca427a32dca5e20e6bd44680885c4` |
| `assets/embodiments/aloha-agilex/config.yml` | 1210 | `a4f043d2d4b44cca5ec47fb498a3194da3f87ff9530dcbfdcee1539a44423d57` |

目录查询在筛选配方后才读取这三份文件。每次读取完整字节，不使用 stat/hash
缓存，并在同一文件描述符上双读比较，检查读取前后状态和路径；拒绝符号链接、
非普通文件、越界路径及超过 64 KiB 的单文件。JSON 拒绝重复键、非有限值和
不支持的 functional-point/scale 结构。配置仅允许表中已审完整 SHA，不在
控制面引入 YAML 解析依赖；包括注释在内的任何配置变化都关闭两项配方，必须
重新审查配置假设和 provider 身份。模型 JSON 的完整摘要也进入配方执行身份，
其变化会使旧准入失效。

新 wrapper 在委托原生记录器之前、每个候选开始与结束、委托返回之后 fresh
验证。候选边界位于原记录器的候选异常捕获范围之外；一旦检查失败，后续检查
继续拒绝，即使委托捕获异常并恢复了文件，也不能返回成功结果。错误使整个
worker 失败，不会继续生成或发布成当前身份的数据。它不改变种子、预算、
动作、物理步、控制器或原生成功条件。

原 `native_robotwin` 记录器不变，已经写入的 episode 数组和元数据不被改写。
其 `provenance.provider = robotwin_expert` 表示原记录委托；冻结计划及 episode
的 `generation_spec_sha256` 绑定新的执行 provider 和三份资产。新
`provider-result.json` 另外保存 `execution_provider`、完整语义资产绑定与四类
边界检查计数。读取者不能仅用委托标签推断配方身份。

新增登记只影响上述两项配方的 selected-provider 身份；其他 provider 继续
使用自己的明确依赖。新增模块和登记会改变全 worker 摘要，因此所有新计划
必须冻结当前摘要，旧计划仍按原规则拒绝实现漂移。

本绑定是有限的任务语义补充，不宣称 RoboTwin 全资产闭包、文件系统全局锁或
任意并发写入防护。检查只证明读取时及运行边界的稳定内容，不能排除两次检查
间改动又恢复的外部写入。原生执行期间仍须保持运行资产不变。新身份的末态
独立审计也必须使用其绑定的模型/config，不能把旧未绑定轨迹追认为本次通过。

## 当前身份的原生验收

2026-10-26 已完成 clean/randomized 各 small2 和 formal20。正式窗口分别接受
20/23、20/24，40 条 canonical 轨迹及独立初末态证书通过。准入与集成检查
见[第四批正式验收](../validation/validation-generation-robotwin-formal20-phase4-20261026.json)。
此前 CPU-only JSON 是原生执行前的历史快照，保持原样；本轮另存原生记录，
未回写早先 small 窗口的退出 1，也不将后台 runtime 探测解释为 GPU 全窗独占。
