# 原生评测结果对比

当前后端支持LIBERO、RoboDojo、ManiSkill、SimplerEnv、RoboTwin原生v3及RoboCasa
原生v3，复用不可变报告、逐案例分页和完整导出。前端仅列出这六个新版来源；
方案页、原生执行详情和比较报告可互相定位。旧来源链接只读已有报告，不再列出
旧执行或生成新比较。旧逐案例/候选账本不作新版验收。

## 来源、冻结与统计

`GET /api/protocol-comparison-sources/native/{source}`按`plan_id`、`offset`、`limit`
分页读取来源，支持`libero_native`、`robodojo_native`、`maniskill_native`、
`simpler_native`、`robotwin_serial_native`、`robocasa_serial_native`。
`GET /api/protocol-comparison-sources/executions/{execution_id}`恢复精确选择，不依赖
列表页或模型当前READY状态。所有读取在平台SQLite只读快照中完成，不启动原生
环境、资产扫描或模型验证；删除标记使该执行退出新对比，已经发布的报告继续可读。

新原生执行分别冻结方案名称和执行名称；旧记录未保存独立方案名时展示方案ID，
不把用户自定义的执行名当作方案名。模型/checkpoint是比较对象，报告保留模型标识、
checkpoint摘要、模型输入摘要和完整preflight身份；物理条件单独核对任务、机器人、
观测/动作维度、控制方式、频率、次数、seed、步数、调用范围和原生源码/资产/环境身份。
checkpoint字段和checkpoint分组标签不混入物理配置条件。不同来源不能形成混合成绩。

原生调用重试从整段首例开始；只取每条调用的最新尝试，保留旧尝试的运行、状态、
错误及“整段调用”范围说明，不拼接不同尝试的成功前缀。取消或执行异常后的未完成
案例仍在固定分母内，已返回的案例保留原生结果；完整成功率在全部调用正常完成且
进程/容量清理完成后才开放。执行异常不计成任务自身失败。

ManiSkill明确以`success_once`为主成功指标，同时保留`success_at_end`、return等
原生指标；其他当前来源使用原生success。所选案例均值不是跨套件官方总分。
只有条件证据完整且一致、全部请求案例和清理完成，才提供左侧减右侧的成功率差值。
其他情况保留并列结果、原始分母及条件缺项/差异，不排名、不取已完成案例交集。
所有来源均不由报告模块授予官方成绩或原生等价资格。

逐例初态证据分别为LIBERO初态摘要、RoboDojo布局摘要、ManiSkill实际episode seed、
Simpler原生episode ID、RoboTwin实际候选seed。RoboCasa新执行在原生reset返回后记录XML、
模拟状态、回合元数据和两类RNG的摘要；旧序列结果未保存逐例初态摘要，明确列为
条件证据缺项，不提供分差，也不使用冻结seed/槽位补造旧证据。RoboCasa还要求冻结时的实际资产字节
校验证据，只有旧清单或未验证的资产身份同样不提供分差。结果摘要、preflight/计划/
调用身份及案例顺序不一致返回409。

## 报告与案例证据

`POST /api/protocol-comparisons`接收2–4个不同执行ID，返回
`protocol-comparison-snapshot.v1`摘要；`id`、`sha256`、`case_count`、`download_url`、
`created_at`、`expires_at`指向同一不可变报告。

- `GET /api/protocol-comparisons/{id}`：读取摘要，不重新比较。
- `GET /api/protocol-comparisons/{id}/executions/{execution_id}/cases?offset=0&limit=20`：
  读取案例、整段调用尝试、实际条件、原生指标及证据索引，每页最多100条。
- `GET /api/protocol-comparisons/{id}/export`：流式下载完整JSON v2。

原生案例录像索引绑定execution/stream/run/case/camera，返回摘要、大小与对应原生
媒体API链接，不暴露本地绝对路径。报告不复制媒体，也不把摘要匹配等同于完整解码。
源运行删除后，已生成快照仍保存结果索引，录像链接可能不可用。案例证据读取不能
反过来证明某个checkpoint的官方模型路径、闭环或全量预算已经验收。

## 完整报告与缓存

导出 `protocol-execution-comparison.v2` 保留比较摘要，并通过
`node_codec: "typed-json.v1"` 对重复条件和结果去重。每条执行包含有序 `case_refs`，
顶层 `nodes` 以节点规范 JSON 的 SHA256 为键。标量保持原样；字典编码为
`["d", {键: 编码值}]`，列表为 `["l", [编码值]]`，引用为 `["r", 节点SHA]`。
所有字面容器均加类型标记，所以包含类似引用内容的用户字典或列表也能无损恢复。
从每个 `case_refs` 指向的节点递归展开即可还原原有完整案例对象，没有删减案例
或尝试。早期下载的 v1 文件仍按原 schema 读取，不回写历史报告。

报告 `sha256` 是去除该字段后，按 `sort_keys=True, separators=(",", ":"),
ensure_ascii=False, allow_nan=False` 生成的 UTF-8 JSON 摘要。导出采用上述规范顺序
流式写主体，再于末尾添加 `,"sha256":"…"}`；大文件可流式计算末尾字段之前的
字节再补 `}` 来核验，不必把完整 JSON 载入内存。节点摘要也使用相同规范编码。
分页解码核对节点摘要、引用闭包和深度。各条件轴最多预览20个不同值，另显示总数
和完整轴摘要；完整条件仍在案例中。

默认每份快照连同索引不超过512 MiB，缓存合计2 GiB、最多16份、保留24小时。
生成新报告会清理过期或最早的缓存；需要长期保留时应下载。已过期或被清理的
快照返回410，页面提示重新生成。一个数据目录同时只生成一份报告，忙时返回503。
发布和淘汰采用独立读写锁，生成期间仍可查看旧快照；已打开的下载在淘汰后可
继续读完，断开或取消时关闭文件。未知文件、子目录或符号链接不会被缓存清理
认领。报告发布使用暂存、校验、fsync 和原子重命名；失败不发布半份报告。

每次读取摘要、案例页或下载前，重新流式校验报告及索引文件的大小和 SHA256；
文件时间戳相同不能证明内容未改写。仅复用已核定内容的规范导出身份检查结果。
这会增加与报告文件大小成比例的读取开销，内存仍按块受限，不因缓存命中跳过
内容校验。该边界也适用于容器临时存储及后续持久卷，不依赖宿主文件系统的
时间戳更新精度。

早期交互验收见[首单元记录](../validation/validation-protocol-comparison-20261102.json)，
完整规模、导出无损和缓存竞争验收见[规模记录](../validation/validation-protocol-report-scale-20261102.json)。

每读内容校验、同时间戳改写拒绝及大报告读取成本见[缓存修复验收](../validation/validation-comparison-cache-content-20261102.json)。

## 历史与当前验证边界

旧LIBERO逐案例、RoboTwin候选账本、RoboCasa旧顺序流仍可读取已有快照及来源，
适用其冻结版本的解释规则；不把这些历史规则迁入当前原生执行器。
历史规模/缓存验证只证明报告存储行为，不证明新版六基准原生评测。
当前开发进度与真实执行范围见[持续记录](../progress/native-modules-progress.md)。
