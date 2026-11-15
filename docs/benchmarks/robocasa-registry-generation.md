# RoboCasa 多来源原生重放

本单元在既有 CounterToSink 来源之外，接入 CabinetToCounter、StoveToCounter、CounterToStove 三个官方 pretrain/20250819 数据包。三项均已完成独立的 2 条小批与 20 条正式成功轨迹，正式批共 60／60 条、12,562 个原始控制命令、314,050 个物理步和 25,244 帧原生 RGB；主线集成结果见[原生验收记录](../validation/validation-generation-robocasa-registry-native-20261024.json)。

## 来源与执行边界

每个来源固定下载 URL、完整 tar 大小与 SHA、环境元数据、有限 episode 索引，以及全部源场景启动所需的资源清单。三个来源分别有 106、109、108 个 episode。安装只解包固定 tar 内的 meta/data/extras 数据，不下载或执行归档代码；worker 不联网。既有 CounterToSink 单例 provider、配置与身份保持不变。

新 provider 为 `robocasa_registry_source_replay`；执行身份只纳入选中来源的记录、bootstrap 清单 SHA、索引和资源绑定。添加无关来源不会改变既有配方身份。source family 继续使用原始 archive SHA、原生 task id 和 episode key，不使用安装名或 provider 版本；同源不能通过另一个安装名跨 TRAIN/DEV。

动作保留原始 float64 的 12 个值，按 `[5,6,7,8,9,10,11,0,1,2,3,4]` 置换后原样提交一次。三项均包含非零底盘移动和模式切换，不以先前 sink 的纯手臂结果替代验收。原生控制为 20 Hz、物理为 500 Hz；不缩放动作、不插值、不在初态之后强制物理状态。每条轨迹执行完整动作序列，早期成功不丢弃后缀，最终必须满足当前原生成功函数；两路真实 RGB 和状态记录 T+1 帧。

CabinetToCounter 的当前原生条件为物体与选中的 counter 接触，且夹爪距物体超过 0.25 m。另两项为物体与选中容器接触、XY 中心距离小于 0.07 m，且夹爪距物体超过 0.25 m；原生函数不另行检查容器仍在炉灶/台面或炉灶加热状态。不修改这些函数，也不把数据收集版本的状态轨迹视为当前模拟器的确定性复现。

## Bootstrap 依赖

已在当前固定 RoboCasa/Robosuite 源码下覆盖全部 323 个 episode 的 Python 模型构造，在 `_initialize_sim` 前停止并全局禁止 MjSim/MjModel 构造。为静态追踪省略 RobotModel 的编译缓存；MJCFObject 原本临时写入资源目录的后处理 XML 用内存覆盖层保存，逻辑路径不变，资产写入仍禁止。这两个静态替代仅用于资源调查，生产 worker 使用原始完整初始化。

清单包含每个场景的 fixture/contact/region XML、layout/style YAML、物体 XML 及模型引用的全部 mesh/texture，而不只检查最终录制 MJCF。三项分别覆盖 7,240、6,221、6,115 个资源（既有安装文件，不重复复制）。所有源元数据的 fixture_refs 与构造后的引用一致；worker 在真实初始化后再次比对。另对每项首个场景检查资源树外 XML/YAML/JSON 输入，均未发现额外输入；这部分只覆盖三个首场景，不称为额外全量追踪。

完整研究、下载、失败诊断、静态追踪和索引保存在 `.local-data/validation/generation-expansion-20261024/robocasa-registry-v1/`，不纳入 Git。清单数据与精简说明纳入本地版本管理。

## 安装与验收

从项目根目录使用专用运行时安装已下载的固定包，例如：

```bash
PYTHONPATH=. .runtimes/generation-robocasa/bin/python scripts/setup/prepare_robocasa_registry_source.py \
  --source-id robocasa-cabinet-to-counter-pretrain-20250819-registry-v1 \
  --runtime-root /home/byd/Projects/sim-platform \
  --archive /home/byd/Projects/sim-platform/.cache/downloads/robocasa/generation-next-three-20250819-v1/PickPlaceCabinetToCounter/lerobot.tar
```

配方为 `robocasa.<Task>.source_replay.registry.v1`。分别在独立输出目录先完成 2 条小批，再完成 20 条正式成功轨迹；有限候选不重复，失败与预算超限保留原报告。平台验收使用 `scripts/validation/validate_generation_capability.py`，随后用 `scripts/validation/validate_robocasa_registry_replay.py` 独立核对完整动作、初态、时钟、源 family、fixture 引用和 RGB。该审计读取原生 worker 记录的成功标志，不宣称独立重算了最终物理成功。

另用 `scripts/validation/audit_robocasa_saved_predicate.py` 重新绑定固定来源、原生源码、解释器、包版本、模型与 episode 元数据，在无渲染的新原生环境中恢复保存的初态和末态并执行 forward。它独立枚举接触几何和距离阈值，再与原生函数及记录标志比对；全部 66 条均通过。此检查不执行动作重放，不替代原始动作逐值核对；限制为部分 episode 时明确返回 `partial`。

三个正式批次分别从包含移动底盘命令的来源 episode 15、24、35 开始，这三条均成功。正式批共有六条移动示范，底盘最大位移分别约 0.80、0.94、0.54、1.79、0.57、1.34 m，保留原生两种模式与全部后缀动作；小批六条没有非零底盘命令，不据此宣称小批覆盖移动控制。

目录查询通过主线的固定索引字节校验辅助函数检查选中的 bootstrap 清单、全部源文件和资源，不在控制面导入 Parquet/YAML 原生解析器；worker 仍独立完成 fresh 原生格式检查。目录集成没有改变 17 个 provider 的身份；全局 worker 摘要因目录代码变化而不同，历史原生证据保留实际运行时的原值。

下一批八个来源的下载和静态追踪另存于忽略的数据目录，不属于本次三个来源的验收或门禁。完整回归、主线合入、服务回读及分支清理分别记入验收记录。
