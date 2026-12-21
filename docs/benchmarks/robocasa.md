# RoboCasa

任务、数据划分与固定来源见[规格](../../config/runtime-specs/robocasa/)。
默认协议 `robocasa-pretrain-default.v4` 使用 pretrain 的 2,500 个厨房场景及对应物体范围。
通过 `/api/robocasa-serial-executions` 提交 50 个有序任务，每任务 50 回合。
atomic_seen、composite_seen、composite_unseen 分别有 18、16、16 个任务。
每任务成功率为成功数除以 50，各组报告组内任务平均值，总体成功率为成功数除以 2,500。
完整默认调用结束后发布总体和分组成绩。

## 评测语义

平台加载固定 OpenPI 完整原始模块，按冻结任务顺序调用 eval_env；
环境、reset、图像处理、动作块消费、终止、统计及录像由原生函数决定。
固定版本的 eval_main 引用了 Args 未声明的 task_soup，平台从 eval_env 进入原生任务循环。

PandaOmron 以 20 Hz 使用三路原生 256×256 RGB、16 维状态和 12 维动作。π0.5 将 RGB 缩放至 224×224，
预测块为 50 步，原生循环每次消费前 5 步。动作含末端、夹爪、底盘、躯干及模式。
反归一化动作按 float64 字节传输，不能先降为 float32，避免改变夹爪/模式阈值。

默认 NumPy seed 7 在整次调用开始时初始化一次，每个任务环境以 seed 7 初始化，回合依次 reset。
构造期 reset 后的下一次 reset 对应回合 0，保留原生 10 个零动作周期。任务沿用 450–4,350 步的原生上限，首次 `info.success` 即结束。
π0.5 在调用开始时以 RNG 0 初始化。独立模型、划分或 seed 的调用可并行，单次调用内的任务与回合串行。
取消后新尝试从首任务开始，不重放已提交动作恢复旧游标。

## 限量实跑验收

2026-11-18 使用公开 π0.5 pretrain 模型，按完整默认方案创建 1 条 2,500 回合的执行序列。
首项 `CloseBlenderLid` 的第 8、16、23 回合原生判定成功，三段成功录像均通过完整解码。
第 3 次成功后取消，共完成 23 回合，其中 20 回合失败。执行记录 `rcs-611a1446766a454ea22f56e910aef950`
已取消，队列和活动租约均为 0，模型和执行租约均已确认回收。完整默认成绩待全量运行。

## 数据

官方源回放和 MimicGen 分别登记。MimicGen 按任务核对场景资产、源池、对象语义与动作段；
不能仅凭任务名或共用文件给所有绑定授予资格。固定配置位于 `config/generation/`。
原始轨迹回放不生成新的独立源，扩增结果必须在目标场景重新成功并通过质量检查。
OpenCabinet/OpenFridge 的生成、运行绑定与来源检查集中在
`local_platform/generation/robocasa_mimicgen_open_multi_door/`。
平台按官方已发布的 MG60 任务清单登记 60 个 MimicGen 配方。新增的 17 个 PickPlace 任务使用官方 PnP 模板。输入重建工具可从固定的公开 human tar 安装并重建这 17 项，也可对照已有 HDF5 复核。原有 43 项的当前输入保存在运行数据目录 `.local-data/generation-inputs/`。本机 60 个配方各取得一个原生成功回合并完成工作台 LeRobot v3 读回，共 12,408 个训练帧。新增 17 项另以 RoboCasa 官方 v2.1 转换器逐帧读回三路相机。逐任务源数、候选、种子与帧数见[MG60 逐任务验收](../validation/validation-robocasa-mg60-20261120.md)。[合成验收](../guides/native-synthesis-validation.md)

每项任务另提供“公开源最多 100 条”模式，配方 ID 为 `robocasa.<任务名>.mimicgen.public.v1`。默认按发布顺序读取前 100 条。官方子任务解析可能排除部分演示。每个任务可单独设置 5 到 100 条。例如，运行 `.venv/bin/python scripts/setup/set_mimicgen_public_limit.py SlideDishwasherRack 50` 后，新建的洗碗机架扩展计划使用前 50 条。计划冻结选集和执行身份，源数变化后须按新身份验收。启动扩展作业时才转换源 HDF5、调用官方子任务标注并生成候选回合。上限指输入演示数，目标生成回合数由作业单独指定。

本轮离线核对 60 项的前 100 条源演示。6,000 条均通过动作往返转换和 HDF5 读回。原有 43 项还与先前保存的公开源 HDF5 逐条比对了动作、状态、模型 XML 和回合元数据。60 个扩展验收计划均就绪，本轮原生作业提交数为零。

原有 `.mimicgen.v1` 模式使用已验收的 10 条输入。扩展模式可单独创建原生验收计划，取得成功回合并导出读回后开放普通生成。公开发布顺序与原始 HDF5 的 `100_demos` 掩码对应关系仍未确认。

## MimicGen 数据合成核查

2026-11-19 以平台 `080eb2c1`、RoboCasa `2ce1aecd` 和 RoboCasa MimicGen fork `b89c3b5e` 为基点。按固定版官方数据注册表的 pretrain 人工源和已发布合成数据核查，60 个任务登记了合成数据，其中平台登记了 43 个 MimicGen 配方。官方教程另给出 64/65 个原子任务的生成支持范围，与已发布数据集的统计口径不同。[官方流程](https://robocasa.ai/docs/build/html/use_cases/mimicgen.html) · [官方数据集概览](https://robocasa.ai/docs/build/html/datasets/datasets_overview.html) · [固定版注册表](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/dataset_registry.py)

流程核查逐任务核对了官方 human 路径及下载标识、原包 SHA-256、实际回合数、平台选中的 430 条源演示，以及官方配置类叠加模板后的各段参数。430 条的动作、状态、场景 XML 和回合元数据文件均与平台冻结索引的摘要一致。76,822 行源动作经逆排列恢复为仿真输入，再用官方函数正向排列，float64 字节一致。下表按这次检查的执行路径说明对数据分布的影响。后续在平台 `0355c4af` 上重建输入，并对相同源选集、初态和随机状态下的真实成功回合做了逐帧核验。各任务的尝试数、成功种子、帧数、差异和官方训练导出读回结果见[43 项实跑验收](../validation/validation-robocasa-mimicgen-recipes-20261119.md)。

### 五个环节的差异与调整

| 环节 | 官方与平台的实际差异 | 对生成数据的影响 | 应调整或保留的行为 |
|---|---|---|---|
| 源演示 | 官方生成器按源 HDF5 的 `mask/100_demos` 取成员并排序。43 个固定模板均指定这个掩码。平台从正确版本的官方 human LeRobot 包重建 HDF5，将前 10 个 episode 重命名成 `demo_0…9`，并设置 `filter_key=None, n=10`。本地包有 100–113 条，缺少可验证的原始 demo 名和掩码成员映射。 | 源动作值可以无损复原，但可供各段挑选的姿态、接触方向、物体及门型变少。改变候选近邻集合后，同一随机数也可能选到不同轨迹。 | 优先取得同一发布版本的原 HDF5 或可验证的成员映射，保留源键、顺序与掩码。如果只能使用公开 LeRobot 包，把实际选集标为平台选集。取前 100 条也不能证明与官方掩码相同。 |
| 子任务切分 | 官方 prepare 按 XML、回合元数据和每步保存状态恢复场景，调用任务接口取末端、目标、夹爪、对象位姿和终止信号，再走接口的后处理。解析器据终止信号变化和各段偏移切分，并排除无法解析的源。平台生成端调用同一任务规格和解析器，40 份带有效阶段参数的独立配置均与官方展开结果一致。43 项当前均缺少绑定的 prepared 文件。 | 模板一致只说明切分规则相同。无法从模板证明某条源的接触帧、有效源键、动态跳段及随机偏移相同。 | 按任务重做官方 prepare，逐演示核对接口名、完整 datagen_info、被排除源及原因、解析区间和随机化后的区间。开门和关门分别核对门序后处理、缺段及实际消费的源标签。 |
| 轨迹生成 | 平台调用官方 DataGenerator，在新厨房内按对象坐标变换、逐段选源、插值、加噪并执行真实控制。官方多进程每个 worker 建一次环境，环境种子为主种子 × 100 加 worker 编号，随后反复 reset。平台每个候选派生新种子，重建环境和生成器。旧模板的 `train` 被映射为当前 RoboCasa 的 `pretrain`，保留 layout/style 为 −2。 | 相同作业种子不能直接复现官方某次尝试。源选择、边界偏移、目标厨房和动作噪声均可能改变。pretrain 映射与当前 RoboCasa 的划分定义一致。 | 保留原生生成器、控制器、任务默认夹爪和当前 pretrain 场景定义。验收时用同一源键顺序、worker 编号、尝试序号和随机状态，记录目标厨房与初态。把候选独立调度和官方批采的复现语义分别记录。 |
| 成功筛选 | 官方取各控制步原生任务成功的逻辑或，执行完整段序列后保存成功回合。平台同样核对任一步成功，并单列末帧成功。43 个固定模板默认保证成功数、目标 3,010。平台按作业目标数、候选数、步数、时间和字节预算停止，每次调用只生成一个候选。除 PickPlaceCounterToSink 外，42 项还要求至少 5 条解析有效的源。官方近邻选择将 k 限为实际可用数。 | 在预算内完成的成功回合遵循相同任务判据。额外源池门槛可拦下官方仍能生成的配置，时间、步数和 512 MiB 回合上限可能偏向较短轨迹。模板的 3,010 是批采配置值，发布数据概览按每任务约 10,000 条统计。 | 保留任一步成功、首次成功步和末帧谓词。按段沿用官方可用源规则。分别统计原生任务失败、源解析排除、平台预算截断与导出失败。在固定预算的小样验收中明确目标成功数。 |
| 导出 | 官方生成成功 HDF5 保留初态、XML、回合元数据、状态、动作、逐步 datagen_info 和源标签。官方转换器逐步恢复保存状态，输出左、右、腕三路默认 256×256 视频、16 维状态和重排后的 12 维动作，用 `ep_meta.lang` 作训练指令，写入任务标注、reward/done 和 extras。平台在线采左、腕两路 128×128 RGB，保存 T+1 原生观测及末帧，通用 LeRobot v3 导出保持原生动作顺序、拆分观测字段、图像形式存储，并用任务 ID 作训练指令。平台保留源索引和逐步源标签，缺少等价的官方逐步 datagen_info 输出。 | 官方训练端会缺右视角及标准状态。相同 12 列会被解读为不同控制量。任务 ID 会丢失回合语言中的具体对象或方向。官方转换器在恢复的第 t 个状态取 reward，平台记录 step 返回的 reward，成功转折处可能错一帧。通用 LeRobot 读回成功只能证明本平台字段往返正确。 | 保留平台原生副本，另按 RoboCasa 官方 HDF5 和转换器产出训练视图。对照 20 Hz、三路观测、动作排列、16 维状态、语言、标注、reward/done 和 extras。原始渲染图逐像素核对，编码后的视频按相同解码条件复核。 |

官方训练动作依次为底盘及躯干 4 列、控制模式 1 列、末端平移 3 列、末端旋转 3 列、夹爪 1 列。平台执行时采用末端平移、末端旋转、夹爪、底盘及躯干、控制模式的原生顺序。输入侧已核实的逆排列应与训练导出侧的正排列成对使用。[官方模态定义](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/models/assets/groot_dataset_assets/PandaOmron_modality.json) · [官方转换器](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/scripts/dataset_scripts/convert_hdf5_lerobot.py) · [平台采集](../../local_platform/generation/robocasa_shared/mimicgen.py) · [平台训练字段映射](../../local_platform/data_assets/lerobot_schema.py)

### 2026-11-19 的输入绑定核查

当时实际调用 43 项执行绑定，42 项先报输入文件缺失，PickPlaceCounterToSink 先报资产清单摘要不符。逐路径检查发现全部 43 项固定的 prepared HDF5 与 input provenance 均已退役。41 项的资产清单固定摘要以 `0a76f5cb` 开头，当前文件摘要以 `bfc5ef97` 开头。OpenDrawer、CloseDrawer 使用当前摘要，但同样缺少已准备的输入。资产摘要的差异须核对到清单成员与内容。已有四任务重建工具需要先读旧文件做等价比较，在这套工作区不能从现存官方源包独立完成重建。当前兼容环境沿用 RoboCasa 的 NumPy、PyTorch 版本，未满足 robomimic 的全部精确数值依赖约束，因此数值一致性仍需同输入运行核验。[重建入口](../../scripts/setup/prepare_mimicgen_task_inputs.py) · [逐任务输入绑定](../../local_platform/generation/robocasa_mimicgen_tasks_runtime.py)

### 逐任务对照

下表均使用该任务官方 pretrain 人工演示。“源回合”是包内实际总数，每项平台绑定取前 10 条。43 项中有 4 个单阶段任务、35 个双阶段任务、4 个四阶段任务。阶段按顺序列出“参考对象 / 终止信号 / 随机边界偏移步数”。“末帧”表示源演示结束。43 项均使用官方最近邻插值选源，k 为 5，每段有 5 个插值步和 0 个固定步。动作噪声按阶段单列。

| 已登记任务 | 人工源版本 | 源回合 | 官方阶段（对象 / 终止信号 / 偏移） | 分段动作噪声 |
|---|---:|---:|---|---|
| `AdjustToasterOvenTemperature` | 20250820 | 107 | knob / contact_knob / 10–20 → knob / 末帧 | 0 / 0 |
| `AdjustWaterTemperature` | 20250820 | 106 | handle / contact_handle / 0 → handle / 末帧 | 0 / 0 |
| `CloseBlenderLid` | 20250822 | 106 | lid_handle / contact_lid / 0–3 → blender / 末帧 | 0 / 0 |
| `CloseCabinet` | 20250819 | 105 | door_1 / contact_door_1 / 10–20 → door_1 / close_door_1 / 10–20 → door_2 / contact_door_2 / 10–20 → door_2 / 末帧 | 0.05 / 0.05 / 0.05 / 0.05 |
| `CloseDishwasher` | 20250820 | 111 | handle / contact_door / 10–20 → handle / 末帧 | 0.05 / 0.05 |
| `CloseDrawer` | 20250819 | 110 | handle / contact_drawer / 10–20 → handle / 末帧 | 0.05 / 0.05 |
| `CloseElectricKettleLid` | 20250820 | 102 | lid / contact_lid / 0–5 → lid / 末帧 | 0 / 0 |
| `CloseFridge` | 20250819 | 106 | door_1 / contact_door_1 / 10–20 → door_1 / close_door_1 / 10–20 → door_2 / contact_door_2 / 10–20 → door_2 / 末帧 | 0.05 / 0.05 / 0.05 / 0.05 |
| `CloseFridgeDrawer` | 20250821 | 111 | drawer / contact_drawer / 10–20 → drawer / 末帧 | 0.05 / 0.05 |
| `CloseMicrowave` | 20250819 | 105 | handle / contact_door / 10–20 → handle / 末帧 | 0.05 / 0.05 |
| `CloseOven` | 20250820 | 107 | handle / contact_door / 10–20 → handle / 末帧 | 0.05 / 0.05 |
| `CloseStandMixerHead` | 20250820 | 110 | head / contact_head / 10–20 → head / 末帧 | 0.05 / 0.05 |
| `CloseToasterOvenDoor` | 20250820 | 110 | handle / contact_door / 10–20 → handle / 末帧 | 0.05 / 0.05 |
| `CoffeeServeMug` | 20250819 | 108 | obj / contact_obj / 10–20 → coffee_machine / 末帧 | 0.05 / 0.05 |
| `CoffeeSetupMug` | 20250819 | 105 | obj / contact_obj / 10–20 → coffee_machine / 末帧 | 0.05 / 0.05 |
| `OpenBlenderLid` | 20250822 | 106 | lid_handle / contact_lid / 5–10 → lid_handle / 末帧 | 0.05 / 0.05 |
| `OpenCabinet` | 20250819 | 107 | handle_1 / contact_handle_1 / 0 → handle_1 / open_door_1 / 0 → handle_2 / contact_handle_2 / 0 → handle_2 / 末帧 | 0.05 / 0.05 / 0.05 / 0.05 |
| `OpenDishwasher` | 20250820 | 111 | handle / contact_handle / 5–10 → handle / 末帧 | 0.05 / 0.05 |
| `OpenDrawer` | 20250819 | 102 | handle / contact_handle / 5–10 → handle / 末帧 | 0.05 / 0.05 |
| `OpenElectricKettleLid` | 20250820 | 110 | button / contact_button / 0–5 → button / 末帧 | 0 / 0 |
| `OpenFridge` | 20250819 | 105 | handle_1 / contact_handle_1 / 0 → handle_1 / open_door_1 / 0 → handle_2 / contact_handle_2 / 0 → handle_2 / 末帧 | 0.05 / 0.05 / 0.05 / 0.05 |
| `OpenFridgeDrawer` | 20250821 | 107 | drawer / contact_drawer / 10–20 → drawer / 末帧 | 0.05 / 0.05 |
| `OpenMicrowave` | 20250819 | 105 | handle / contact_handle / 5–10 → handle / 末帧 | 0.05 / 0.05 |
| `OpenOven` | 20250820 | 108 | handle / contact_handle / 5–10 → handle / 末帧 | 0.05 / 0.05 |
| `OpenStandMixerHead` | 20250820 | 109 | head / contact_head / 10–20 → head / 末帧 | 0.05 / 0.05 |
| `OpenToasterOvenDoor` | 20250820 | 105 | handle / contact_handle / 5–10 → handle / 末帧 | 0.05 / 0.05 |
| `PickPlaceCounterToSink` | 20250819 | 108 | obj / contact_obj / 10–20 → sink / 末帧 | 0.05 / 0.05 |
| `PreheatOven` | 20250903 | 107 | knob / contact_knob / 10–20 → knob / 末帧 | 0 / 0 |
| `SlideDishwasherRack` | 20250820 | 100 | rack / contact_rack / 10–20 → rack / 末帧 | 0.05 / 0.05 |
| `SlideOvenRack` | 20250820 | 113 | rack / contact_rack / 10–20 → rack / 末帧 | 0.05 / 0.05 |
| `SlideToasterOvenRack` | 20250820 | 105 | rack / contact_rack / 10–20 → rack / 末帧 | 0.05 / 0.05 |
| `StartCoffeeMachine` | 20250819 | 108 | button / 末帧 | 0.05 |
| `TurnOffMicrowave` | 20250819 | 108 | button / 末帧 | 0.05 |
| `TurnOffSinkFaucet` | 20250819 | 106 | handle / contact_handle / 0 → handle / 末帧 | 0 / 0 |
| `TurnOffStove` | 20250819 | 109 | knob / contact_knob / 10–20 → knob / 末帧 | 0 / 0 |
| `TurnOnBlender` | 20250822 | 107 | button / 末帧 | 0.05 |
| `TurnOnElectricKettle` | 20250820 | 108 | switch / contact_switch / 0–5 → switch / 末帧 | 0 / 0 |
| `TurnOnMicrowave` | 20250819 | 107 | button / 末帧 | 0.05 |
| `TurnOnSinkFaucet` | 20250819 | 107 | handle / contact_handle / 0 → handle / 末帧 | 0 / 0 |
| `TurnOnStove` | 20250819 | 104 | knob / contact_knob / 10–20 → knob / 末帧 | 0 / 0 |
| `TurnOnToaster` | 20250820 | 108 | lever / contact_lever / 0–5 → lever / 末帧 | 0 / 0 |
| `TurnOnToasterOven` | 20250820 | 103 | knob / contact_knob / 10–20 → knob / 末帧 | 0 / 0 |
| `TurnSinkSpout` | 20250820 | 109 | spout / contact_spout / 0 → spout / 末帧 | 0 / 0 |

信号列省略官方名称的共同前缀 `stage_`。OpenCabinet 与 OpenFridge 的第 3 段还设置 `pad_zero=[0,150]`。固定版本的开门接口在判断是否跳过第二扇门时取了返回二元组的长度，平台专用校验按实际调用检查四个 skip 判定均为假。CloseCabinet 与 CloseFridge 的关门接口按门数量可以跳过后两段。验收要分开记录 skip 判定、有效源区间和实际执行的控制步数。CoffeeServeMug 和 CoffeeSetupMug 的切分字段相同，各自的官方源包、回合指令和最终任务谓词仍须独立核对。OpenElectricKettleLid 以按钮为参考，CloseElectricKettleLid 以盖子为参考。单阶段按钮任务直接使用整条有效源。

### 官方发布清单和场景版本

本次逐项核对 `2ce1aecd` 的发布注册表与 `b89c3b5e` 的任务模板。60 个有 pretrain MG 发布路径的任务均有模板。模板目录另有 5 个名称，即 OpenSingleDoor、CloseSingleDoor、OpenDoubleDoor、CloseDoubleDoor、PnPOvenToCounter。教程的 64/65 是支持范围说明，固定版的 MG 数据发布清单仍是 60 个任务。其中 17 个任务还分别登记了 5×5 和 5×1 场景版本，合计 34 条额外路径。上游 `env_utils.py` 列出两组布局与风格组合。固定版官方 Box 下载表逐项匹配了 350 份仿真人工源和 60 份常规 MG；这 34 条额外路径均缺下载键。相机共训练选项也可由 `get_ds_meta` 推导出目录，固定版下载表未提供相应归档。场景版本的文件内容与实际采集随机状态均未确认。[固定版模板目录](https://github.com/robocasa-benchmark/mimicgen/tree/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/exps/templates/robocasa) · [场景组合](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/env_utils.py) · [官方归档下载表](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/models/assets/box_links/box_links_ds.json)

人工演示按任务和 split 计数。仿真 pretrain 有 300 份，target 有 50 份，另有 6 份 real。平台的 12 个动作源回放配方分别绑定一份 pretrain 发布包。MimicGen 对人类演示的子任务切分和轨迹扩增另行登记。[官方数据注册表](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/dataset_registry.py)

### MG60 新增的 17 个 PickPlace 配方


以下任务在官方 pretrain 注册表同时有 human_path 和 mg_path。平台将环境名 PickPlace 对应到官方模板名 PnP，并按任务绑定各自的源、标注接口和原生成功判据。各项从公开发布顺序的前十条人工演示构建常规生成输入，原始 HDF5 的 demo 顺序与 100_demos 掩码均未确认。

| 官方任务 | human 版本 | 官方阶段（对象 / 终止信号 / 偏移） | 本轮人工源来源 |
|---|---:|---|---|
| `PickPlaceCabinetToCounter` | 20250819 | obj / contact_obj / 10–20 → obj / 末帧 | 已有官方包 |
| `PickPlaceCounterToBlender` | 20250822 | obj / contact_obj / 10–20 → blender / 末帧 | 官方包下载 |
| `PickPlaceCounterToCabinet` | 20250819 | obj / contact_obj / 10–20 → cab / 末帧 | 已有官方包 |
| `PickPlaceCounterToDrawer` | 20250821 | obj / contact_obj / 10–20 → drawer / 末帧 | 已有官方包 |
| `PickPlaceCounterToMicrowave` | 20250819 | obj / contact_obj / 10–20 → microwave / 末帧 | 已有官方包 |
| `PickPlaceCounterToOven` | 20250819 | obj / contact_obj / 10–20 → oven_tray / 末帧 | 官方包下载 |
| `PickPlaceCounterToStandMixer` | 20250820 | obj / contact_obj / 10–20 → bowl / 末帧 | 官方包下载 |
| `PickPlaceCounterToStove` | 20250819 | obj / contact_obj / 10–20 → cookware / 末帧 | 已有官方包 |
| `PickPlaceCounterToToasterOven` | 20250819 | obj / contact_obj / 10–20 → rack / 末帧 | 官方包下载 |
| `PickPlaceDrawerToCounter` | 20250820 | obj / contact_obj / 10–20 → obj / 末帧 | 已有官方包 |
| `PickPlaceFridgeDrawerToShelf` | 20250821 | obj / contact_obj / 10–20 → shelf / 末帧 | 官方包下载 |
| `PickPlaceFridgeShelfToDrawer` | 20250821 | obj / contact_obj / 10–20 → drawer / 末帧 | 官方包下载 |
| `PickPlaceMicrowaveToCounter` | 20250819 | obj / contact_obj / 10–20 → container / 末帧 | 已有官方包 |
| `PickPlaceSinkToCounter` | 20250819 | obj / contact_obj / 20–30 → container / 末帧 | 已有官方包 |
| `PickPlaceStoveToCounter` | 20250819 | obj / contact_obj / 10–20 → container / 末帧 | 已有官方包 |
| `PickPlaceToasterOvenToCounter` | 20250819 | obj / contact_obj / 10–20 → container / 末帧 | 官方包下载 |
| `PickPlaceToasterToCounter` | 20250819 | obj / contact_obj / 10–20 → container / 末帧 | 官方包下载 |

新增任务可在 `generation-robocasa-mimicgen` 环境运行下列命令。源包路径指向该任务注册的 pretrain/human tar，输出目录须为新目录。工具会核对源包 SHA-256、完整发布索引、场景资产和官方子任务接口，生成输入 HDF5、带标注的 HDF5 和供复核的绑定摘要。

```bash
.runtimes/envs/generation-robocasa-mimicgen/bin/python scripts/setup/prepare_mimicgen_task_inputs.py PickPlaceCounterToDrawer --runtime-root "$PWD" --source-archive /path/to/lerobot.tar --output-dir "$PWD/.local-data/generation-inputs/drawer-rebuild"
```

### 生成验收口径

每项使用同一任务的有效源池，通过官方生成器执行完整动作段，按原生成功判据保留回合。平台工作台检查成功回合的控制步和观测，并以 LeRobot 导出读回核实训练数据。数据生成验收接受独立渲染的 RGB 差异。相同初态和随机状态下已观察到的逐像素差异保留在前轮逐任务记录中。

生成与切分的原始依据见[官方准备脚本](https://github.com/robocasa-benchmark/mimicgen/blob/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/scripts/prepare_src_dataset.py)、[官方多进程采集](https://github.com/robocasa-benchmark/mimicgen/blob/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/scripts/generate_dataset_multicore.py)、[官方生成器](https://github.com/robocasa-benchmark/mimicgen/blob/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/datagen/data_generator.py)和[官方模板目录](https://github.com/robocasa-benchmark/mimicgen/tree/b89c3b5e02927ceb8599401cc01551a8da21fbf8/mimicgen/exps/templates/robocasa/single_stage)。

### 公开动作源回放的验收

独立播放脚本只取数据集**第一条**已发布轨迹，报告中 `compared_episodes` 与
`dataset_episodes` 分别表示对比和发布数量。报告写到新路径。`compared_fields_exact`
记录逐值相等的结果，`differing_fields` 和 `fields` 给出差异字段、首个坐标和帧数。
缺列或缺帧视为复验失败。命令执行完毕或两边都成功，仍须单独看轨迹是否一致。
回放与保存状态复核使用任务内的对象 XML 临时目录，保留原始资产的只读挂载。

源回放环境使用 `config/runtime-specs/robocasa/replay-imports.lock` 补齐官方 `playback_dataset` 的导入依赖。首次验收发现缺少 `lerobot` 的作业在进入第一个候选前退出。独立安装该锁文件后，官方 `reset_to` 可正常导入。

对单回合发布数据，源读回会核对完整 12 维原始动作、提交给控制器的列排列、源初态、物理时钟和末步成功。独立参考在相同源场景、初态、种子和相机配置下运行官方 `playback_trajectory_with_env` 的开环动作模式，逐帧比较其物理状态、直接返回的观测与奖励、两路 RGB 和原生成功判定。平台在源初态恢复后刷新机械臂控制器基座原点，并在每步控制后刷新物理派生量和观测。数值一致性以独立播放报告为准。

```sh
.venv/bin/python scripts/validation/compare_released_source_replay.py "$DATASET" "$RELEASE_REPORT"
.runtimes/envs/generation-robocasa/bin/python scripts/validation/compare_robocasa_native_replay.py "$DATASET" "$NATIVE_REPORT"
```

独立的 RoboCasa v2.1 导出从已验收回合取动作和动作前的 MuJoCo 状态，从同一源回合取场景 XML 与指令。官方转换器重新渲染腕、左和右三路 256×256 图像。LeRobot 0.3.3 逐帧读回，核对动作排列、状态、奖励、结束标签、指令和三路已编码视频。输出目录须为新目录。图像写入器使用分配的 CPU 线程；CloseDrawer 的 Parquet 和三份视频与官方默认写入并发产生的文件逐字节相同。

```bash
.runtimes/envs/generation-robocasa-mimicgen/bin/python scripts/validation/validate_robocasa_replay_export.py "$DATASET" "$NEW_DIRECTORY" "$EXPORT_REPORT"
```

2026-11-20，12 个已登记的人类源回放配方各取得一个成功回合。工作台 LeRobot 0.4.4 读回共 2,994 个动作步，官方 v2.1 导出另外读回 8,982 个相机帧。独立开环回放的奖励、成功和 done 与工作台逐步一致；两路在线 RGB 均在第一个动作后出现差异。CloseDrawer 的同一回合中，只调整采样顺序可使重置观测完全一致，再加入控制器基座原点刷新，160 步的状态、观测、两路图像和标签均完全一致。[逐任务对照、控制实验与导出结果](../validation/validation-synthesis-robocasa-comparisons-20261120.json)
