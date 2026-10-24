# RoboCasa 多来源原生重放

本单元在既有 CounterToSink 来源之外，接入 CabinetToCounter、StoveToCounter、CounterToStove 三个官方 pretrain/20250819 数据包。当前处于独立分支的原生验收阶段；资源检查与 CPU 回归不代表轨迹验收通过，正式门禁保持关闭。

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

完成当前冻结身份的原生验收、复核与正式门禁登记后，才按版本规范线性合入 main、更新服务并清理分支。
