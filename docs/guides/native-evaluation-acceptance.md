# 新版评测验收清单

更新：2026-11-13；状态：**第一阶段未完成**。本页按用户十项要求定位证据和剩余工作，
不替代原生验证记录。实际执行ID、进程与队列接续点见[模块进度](../progress/native-modules-progress.md)。
数据合成由独立工作区推进，本页只覆盖当前G0/G1工作与最终集成依赖。

## 按需求验收

| 要求 | 已有证据 | 完成前仍需处理 |
| --- | --- | --- |
| 1 新入口及旧入口清理 | 模型页走原生工作台；旧新建/直接执行入口已退役；`test_legacy_evaluation_api_retirement.py`等纳入当前完整平台回归。共享资源评估依赖仍保留 | 最终合入时核对整个待合入范围，确认没有重新带回旧路由或过期说明；本轮已修正旧通用接口文档 |
| 2 历史计划/结果/录像 | 旧数据保留，当前新完整方案经前端创建；未将旧记录升级为新身份通过 | 历史永久删除未获得本轮具体范围确认，尚未执行；用户休息期间不发起问题，继续其他工作 |
| 3 官方/自定义方案 | [协议目录](evaluation-protocol-catalog.md)与[工作台](../design/protocol-plan-workbench.md)登记版本、任务、初态/seed、次数、条件、步数和统计；自定义改动保留差异 | 随最终完整执行核对实际冻结输入与方案；官方参考标签不等于官方成绩复现 |
| 4 六基准原生流程 | 六类原生入口、合同和原生结果采集已接入；委托边界见[接口说明](generic-policy-io.md) | 各基准完整范围和原生等价证据见下表；未证明等价的资格保持未验证 |
| 5 算法/基准/通信分层 | 共用数组传输、身份/顺序检查与进程监督，各基准保留原生IO；相机、状态顺序、动作、chunk和reset由对应合同锁定 | 继续按保留组合核对官方模型路径与平台输出；已有同实例对照不能替代其尚缺的独立加载/完整流程证据 |
| 6 有意义的兼容组合 | LIBERO专用检查点限定登记套件；其他基准使用匹配的PPO/Octo/π0.5；无黑图、双臂动作拼接等隐式补全 | 每个实际支持组合的完整验收仍需收齐；READY只表示对应资格检查，不是完整评测通过 |
| 7 RoboDojo | 驱动580.178.04、Isaac Sim5.1未改；源码、资产、三个seed检查点、相机/双臂动作与生命周期已有接入；新54配置×3seed队列已由前端提交 | 新6300例、162配置完整结果、三相机读回和退出清理；旧100例不代替全范围；跨进程数值差异仍需解决或严格界定 |
| 8 生命周期/性能/证据问题 | 删除与恢复、慢预检取消、资产身份/缓存、刷新与案例录像关联已有实现和回归；日志/墙钟预算及队列身份有记录 | 完整原生长测仍在进行，继续检查健康、阶段、预算和恢复成本；保留真实失败与完整性校验 |
| 9 真实前端 | 六基准24组真实缩放检查；加载、404、运行/排队/完成证据；新增真实原生失败页桌面/窄屏复核；当前295项前端测试及构建通过 | 最终完成状态与当前原生结果核对；已有浏览器矩阵不代表所有状态×所有尺寸均覆盖 |
| 10 全组合与官方比较 | 多组原生模型/平台输出对照、真实闭环和部分完整运行；没有固定可比官方成绩时明确标记 | 仍缺的完整执行、原生等价/独立加载和资源验证不能用单元测试、局部读回或近似发布分数填补 |

## 六基准剩余验收范围

| 基准 | 当前完整范围证据 | 主要缺口 |
| --- | --- | --- |
| LIBERO | 旧π0.5运行2600例已完整读回；3模型有限前向对照 | 旧执行存在双GPU分配，不能当当前GPU0隔离验收；OFT/GR00T的20并行环境与策略合计超单卡容量；两项200例完整执行未通过 |
| RoboTwin | 新身份adjust_bottle两条件200例完成，分别99/100、80/100成功，零执行异常、200录像读回 | 剩余98配置仍待完成与最终原生资格；旧身份7500例及取消项不计本轮完成 |
| RoboCasa | float64新资格、6次原始精度图对照相同、2例零执行异常及录像读回；新两组2500例已冻结 | 降精度缺陷已修复，新两组2500例已排队；服务oomd退出后按相同配置恢复，串行提交成功。全量结果及独立GPU原生重复差异仍待完成 |
| ManiSkill | 前端自定义26绑定/11任务/520例；独立原版CLI完整35,800步及原生统计精确匹配，520录像字节一致，身份前后未变 | 无同身份官方发布分数，不能声称成绩复现；重复参考副本清理受进程引用权限限制 |
| SimplerEnv | 24调用/576例完整运行及录像读回 | RNG2原生重复与跨进程输出存在差异，同实例RPC对照通过仍有边界；发布表未固定全部检查点/资产身份，成绩不可直接等同 |
| RoboDojo | 新6300例/162配置已恢复排队；旧2配置100例读回 | 新完整范围、独立进程差异和正式资格汇总 |

LIBERO基准默认每任务20次。OpenVLA常见40×50=2000次与明确扩展130×50=6500次
是不同范围，其图像、warmup、horizon和reset也必须匹配；不能仅修改次数冒充模型协议。
RoboTwin官方参考50×100×clean/randomized两条件=10000次；5000次属于自定义预算。
ManiSkill的520例为本项目自定义覆盖范围，不是统一官方榜单预算。

## 当前有效验证入口

- [当前完整平台回归与float64重新验证](../validation/validation-robocasa-float64-requalification-20261113.json)：
  8184通过、0失败、1个控制环境无Torch的模块收集跳过；该模块复用同代码独立LIBERO环境两项补验。
- [前端295项及真实失败页](../validation/validation-native-empty-failure-ui-20261113.json)、
  [六基准真实缩放](../validation/validation-native-browser-zoom-20261112.json)。
- [LIBERO资源诊断](../validation/validation-libero-memory-diagnosis-20261113.json)、
  [RoboCasa工厂锁冲突](../validation/validation-robocasa-factory-import-conflict-20261113.json)、
  [工厂函数体CPU独立加载](../validation/validation-robocasa-native-factory-load-20261113.json)、
  [完整模块NumPy2诊断](../validation/validation-robocasa-native-numpy2-loader-20261113.json)、
  [独立GPU差异与动作精度缺陷](../validation/validation-robocasa-independent-gpu-20261113.json)。
- [RoboCasa抽象图对照](../validation/validation-robocasa-abstract-graph-20261113.json)：
  原生/平台配置字段及CPU StableHLO相同，去噪步数负向对照有效；无权重加载、真实前向或CUDA编译，
  不将其视为独立GPU等价证明，此前数值差异仍未解决。
- [RoboCasa独立GPU编译差异](../validation/validation-robocasa-gpu-compiler-divergence-20261113.json)：
  原生/平台实际权重、输入、RNG和优化前HLO相同，优化后25处后端配置不同；
  数值差异仍存在，固定调优结果的控制重放未完成。第三进程因显存门禁未启动，不计通过。
- [维护后的完整队列恢复](../validation/validation-evaluation-queue-restored-20261113.json)：
  已保护首100例、恢复261配置，并以新float64资格提交RoboCasa两组2500例；排队不等于完成。
- [RoboTwin首个任务两条件](../validation/validation-robotwin-first-task-pair-20261113.json)：200例与200录像读回，仍是部分完成。
- [新RoboTwin/RoboCasa队列](../validation/validation-evaluation-full-queue-followup-20261113.json)、
  [新RoboDojo队列](../validation/validation-robodojo-maintenance-queue-20261113.json)、
  [RoboCasa前三任务读回](../validation/validation-robocasa-completed-prefix-20261113.json)。
- [ManiSkill全26绑定独立原生对照](../validation/validation-maniskill-independent-native-full-20261113.json)：
  520回合全轨迹、统计及录像精确一致；572个重复副本因系统进程引用不可读暂留。
- [ManiSkill完整结果与边界](../benchmarks/maniskill-native-evaluation.md)、
  [Simpler完整结果与发布参考边界](../benchmarks/simpler-native-evaluation.md)。

运行时和模型安装缓存、权重、资产及在途结果继续保留；已结束的临时测试副本按清单清理。
整条分支仍依赖原生验收及最终集成，不能仅凭最新文档或平台测试快进main。
