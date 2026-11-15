# RoboCasa 第二批八来源

2026-10-26：新增八个来源已随全部 12 来源在控制器原点修复后完成重新验收，
每项小批 2 条及正式 20 条。当前结果见[正式验收报告](../validation/validation-generation-robocasa-origin-formal-20261026.json)。
下文是最初下载、静态检查与启动计划的历史记录。

本单元基于已合入的三来源 registry worker，新增八份固定官方 pretrain 归档记录及每个来源的完整 bootstrap 资源清单。当前仅完成下载、静态构造、安装和 CPU 检查；原生成功条数为 0，八项门禁仍关闭。首批三来源的 66 条证据不用于这八项验收。

| 原生任务 | 源 episode | 原始命令 | 最长 episode | Bootstrap 资源数 |
|---|---:|---:|---:|---:|
| PickPlaceCounterToCabinet | 108 | 24,225 | 309 | 7,579 |
| PickPlaceCounterToDrawer | 107 | 28,225 | 712 | 5,645 |
| PickPlaceDrawerToCounter | 103 | 31,819 | 489 | 5,585 |
| PickPlaceCounterToMicrowave | 110 | 42,012 | 858 | 6,513 |
| PickPlaceMicrowaveToCounter | 112 | 38,729 | 549 | 6,474 |
| PickPlaceSinkToCounter | 108 | 26,397 | 368 | 6,781 |
| OpenDrawer | 102 | 20,488 | 250 | 6,648 |
| CloseDrawer | 110 | 15,670 | 460 | 7,203 |

全部 860 个源 episode 已完成原生 Python 模型构造追踪，在 `_initialize_sim` 前停止并禁止 MuJoCo 模型构造。临时 XML 使用内存覆盖层、RobotModel 编译缓存省略的范围与[首批方法](robocasa-registry-generation.md)相同，不宣称静态检查运行了原生物理。每项另检查首个场景的资源树外 XML/YAML/JSON 输入，未发现额外输入；该附加检查只覆盖八个首场景。

源文件保留原始 float64 的 12 维动作及完整后缀，有限 episode 不重复，源 family 仍由原始 archive SHA、任务及 episode 决定。资源清单指向现有安装资产，不复制十余 GB 的共有 mesh/texture。来源日期有 20250819、20250820、20250821 三种，具体 URL、字节大小、完整 SHA、元数据及索引均保存在选中 registry 记录中。

成功定义逐项固定，不能根据任务名称补加原生函数没有的条件：CounterToCabinet 检查物体八个 bbox 角点位于柜体某个区域；CounterToDrawer 还要求物体不接触任何 Counter；DrawerToCounter 接受接触任一 Counter。CounterToMicrowave 只要求物体接触容器、容器接触微波炉和夹爪远离，不检查门或加热。MicrowaveToCounter 不额外要求容器接触台面；SinkToCounter 则要求该接触。容器内判据的 XY 阈值为容器 bbox 水平半径的 0.7 倍。抽屉开合仅使用原生 `-q_slide/(0.55*depth)` 的 0.95／0.05 阈值，不按 joint range 重新归一化。

后续每项先完成 2 条小批，再以独立输出完成 20 条正式成功轨迹，并核对原始动作、初态、时钟、RGB、源家族和保存状态的独立原生判据。最长来源超过原先 500 步预算，本批明确使用 1000 步上限。含移动示范的六项优先选择非零底盘源；OpenDrawer 与 SinkToCounter 的固定来源没有非零底盘命令，不宣称覆盖移动控制。

全部原始下载、失败尝试和静态报告保留在 `.local-data/validation/generation-expansion-20261024/robocasa-registry-v1/`。正式启动前记录有限候选、时间、字节和磁盘预算；原生验证失败、超限或尚未执行时不开放能力门禁。

原生启动前的整条分支集成已完成：1175 项测试、前端构建、八项实际选中配方对象
及全部 17 个 provider 身份比较通过；扩展审计器对首批三项小批共 6 条保存状态再次通过。
原生计划 v2 使用两个 CPU llvmpipe 通道，每项小批上限 2／8 候选、1200 秒、256 MiB，
正式上限 20／60 候选、5400 秒、1 GiB，均为 1000 步；每批完成动作／绑定／保存状态
复核后才进入下一阶段。失败设置共享停止标记，不自动重试。按 worker、publication、
published dataset 三份实际文件计入磁盘预算，RoboCasa 总预留 44 GiB，最低空闲 220 GiB。
