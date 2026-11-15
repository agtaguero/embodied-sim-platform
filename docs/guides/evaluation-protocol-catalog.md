# 固定评测协议目录与案例计划

目录负责固定协议元数据、来源文件检查和确定性案例展开。平台已有持久方案、前端与
六个基准的执行入口，但目录本身不授予模型或运行时资格：静态展开仍保留
`BLOCKED` 和 `official_execution_ready=false`，运行资格由各执行服务单独检查。
安装、真实闭环、完整回归与官方成绩可比性是不同验收范围；本轮状态见
[模块进度](../progress/native-modules-progress.md)，历史结果不替代迁移后新身份的验收。

当前8个可新建档案和6个退役档案位于 `config/evaluation-protocols/`，由 `index.json`
固定文件字节摘要及退役状态。退役档案只供历史身份核对，不再用于新建或执行。
协议内容规范化摘要进一步绑定案例身份。已发布版本应新增版本文件而非覆盖；
旧计划验证时重新核对ID与内容摘要，不能静默接续到新协议。
当前LIBERO使用benchmark v2，RoboTwin使用serial v3，RoboCasa两个场景使用v3；
这些版本沿原生完整调用冻结任务顺序和RNG生命周期，不复用旧执行入口。

| 档案 ID | 完整目录范围 | 预期案例 | 解释与验收边界 |
| --- | --- | ---: | --- |
| `libero-benchmark-default.v2` | 每任务20保存初态；20并行、600评分步、5次零动作等待、128×128原生相机 | 2600 | 原始metric按套件/任务顺序调用，尾批额外lane执行但不计分；130任务按套件分别报告，不形成单一官方排行榜 |
| `robotwin-serial-native.v3` | 50任务×clean/randomized×100有效策略回合 | 10000 | 原生serial evaluator负责专家预筛选、初始化检查、双臂控制与完整时序；slot编号不冒充实际seed |
| `robocasa-target50-pretrain.v3` | 18 atomic_seen+16 composite_seen+16 composite_unseen；pretrain场景 | 2500 | 整段任务序列共用原生RNG，PandaOmron 12维控制与horizon；须核验当前模型、环境及执行身份 |
| `robocasa-target50-target.v3` | 同50任务；target场景 | 2500 | 同上；公开pretrain权重的迁移测试不等于target foundation finetuning成绩 |
| `robodojo-simulation42.v1` | 42基础任务、54配置、seed0/1/2；24×25+30×50每种子 | 6300 | 原生类与环境、layout及HF精确revision、逐配置时限、辅助机器人控制、warmup/终止及模型seed消费 |
| `maniskill-ppo-readme-example.v1` | PushCube/Panda官方PPO README示例；单环境1000步 | 20 | 官方调用示例，不是通用排行榜协议；相同配置已完成20例独立原生对照 |
| `maniskill-ppo-checkpoints.v1` | 11任务的26项检查点/机器人/控制模式绑定，每项20回合 | 520 | 平台自定义覆盖预算；当前520例及全部26绑定独立原版CLI轨迹对照已完成，不等于官方发布成绩 |
| `simpler-octo-bridge.v1` | 4任务×2个Octo检查点×3个策略RNG×24回合 | 576 | 原始Bridge脚本范围；策略RNG不是环境seed，安装与真实闭环状态须另查 |

LIBERO benchmark默认20次与模型作者的评测协议分开解释。OpenVLA常见四套件范围为
40×50＝2000次，130×50＝6500次是明确扩展范围；不能只修改次数就声称复现模型作者
协议，图像处理、warmup、horizon、模型reset和统计也须匹配。退役的6500例档案
不授予该资格。RoboTwin v3的完整范围是50×100×clean/randomized两条件＝10000例；
将每条件次数改为50会得到5000例自定义预算，保留差异并不得标为官方默认。

退役档案为LIBERO benchmark v1、full130-reference v1、full130-platform-adapter v2，
RoboTwin easy-hard v2，以及RoboCasa pretrain/target v2。保留其文件不表示仍支持旧
执行方式。模型兼容范围另由checkpoint登记限制：当前OFT/GR00T LIBERO-10检查点
只接受该套件，不能为了覆盖目录的130任务而绕过检查。实际支持范围的完整评测与
全目录参考计数分别记录，不将已完成的少量案例当成完整回归。

RoboTwin Easy/Hard保留clean→clean和clean→random、seen/unseen语言与Aloha-AgileX。
固定上游serial从 `100000*(1+eval_seed)` 开始递增，要求专家规划和成功判据通过、
第二次setup有效，再计入100个策略回合；策略失败消耗回合。原生筛选必须保存每个
候选及拒绝原因，且重启/并发保持同一最终种子序列。上游batch按完成顺序收满数量，
不作为本平台串并行案例一致性的证据。
派生候选起点须落在原生NumPy的uint32种子范围：eval_seed=42948仍有效，42949
已超界并拒绝。后续原生预筛选递增耗尽时须保留未填slot，不能回绕或缩小分母。

RoboCasa target50全部有公开horizon（450–4350步）；365项总登记中另外48项无公开
horizon，档案明确列为 `unsupported_registry_tasks`，不补平台默认值。
当前本体依据 `env_utils.create_env` 为PandaOmron；旧 `eval_utils` 的PandaMobile
与旧场景集合不是本档案依据。两场景split分别对应multitask与foundation的官方说明。

RoboDojo54项完整任务/配置映射由固定commit目录确认，`task_registry.py` 明确同名
`<task_name>.yml`，每项保存task/config路径及Git blob SHA1。未import任何任务类，
路径存在不表示原生可运行。泛化12项各有standard/random，两半每种子25+25合并为
一个基础任务cell，其他30项每种子50；完整分母42×3=126个cell。success与progress
分别保留；只选一半时 `incomplete_aggregation_groups` 明示缺项。
`imitate_sorting_sequence`、`make_kong`、`play_tic_tac_toe` 使用辅助Franka配置，
不能统一降成双X5。原安装脚本使用submodule `--remote`；后续安装需另外固定全部
子模块，不能据顶层commit宣称已冻结完整环境。

## 纯Python接口与字段

```python
from local_platform.evaluation_protocols import (
    get_protocol, list_protocols, expand_plan, verify_plan, inspect_sources,
)

protocol = get_protocol("robotwin-serial-native.v3")
plan = expand_plan(protocol["id"], expected_sha256=protocol["sha256"],
                   groups={"difficulty": ["easy"]})
verify_plan(plan)
# 明确提供本机绑定才读取有限的来源文件；读取不产生执行资格。
report = inspect_sources(protocol["id"], {"robotwin": "/mounted/pinned/robotwin"})
```

- `get_protocol`／`list_protocols` 只读取小型仓库JSON，不扫描本机运行时或资产目录。
  `sources` 固定上游commit、文件SHA256和URL；`defaults/configurations` 保存任务、
  本体、时限、warmup和初态规则；`success/statistics/track/blockers` 保留规则及缺口。
- `expand_plan` 可选择 `task_ids`、`configuration_ids`、`groups`。选择按固定目录
  顺序输出；重复、未知ID、空选择及冲突筛选拒绝，不静默丢弃显式请求。
- 不改逐配置规则：全目录为 `complete`，部分为 `official_subset`；实际覆盖性质仍
  由 `scope_basis` 给出，不能把用户全目录方案误称官方单一排行榜。
  修改episodes、eval_seeds、initial_state_indices、时限、warmup或本体/controller
  为 `custom` 并记录逐配置 `deviations`；等值override不会伪造差异。
- `protocol_expected_cases` 是全档案原分母，`reference_selected_cases` 是所选配置的
  参考分母，`requested_cases/effective_case_denominator` 是实际请求分母。
  `dependency_blockers` 只加原因，不删案例；全部案例都有BLOCKED状态。
- 每例固定协议摘要、配置摘要、task/config、eval seed、episode index和scenario。
  `saved_state_reference` 固定初态文件摘要与索引；RoboTwin是有效案例槽位且
  `actual_seed=null`；其他未核定布局为 `actual_layout_id=null`。
  `case_id`和`case_set_sha256`不受依赖就绪状态影响，选择相同配置的子集复用同一案例ID。
- `statistics` 仅保留参考协议规则，`statistics_are_reference_rules=true`，
  `official_score_available=false`；custom计划不会自动获得官方评分解释。
- `verify_plan` 验证摘要并从固定协议和canonical request完整重建，拒绝篡改、减少
  案例后重算摘要或更换版本。返回对象可序列化/复制；此单元没有数据库保存接口。
- `inspect_sources` 仅对声明文件做有界读取；缺失、摘要变化、越界symlink和过大文件
  分别报告，单文件上限2MB。`include_task_files=True`可加查LIBERO初态/BDDL和
  RoboDojo登记的task/config blob身份。检查不证明Git HEAD、资产完整性或引擎能力。

## 固定一手源码证据

以下SHA256来自本轮固定commit原始字节。已有三套源码先比较 `git show <commit>:<path>`
与工作区字节，只有一致时才记录；RoboDojo读取固定raw URL的小型源码并计算SHA256。
没有把滚动网页文本摘要当成文件摘要。RoboDojo54+54映射的Git blob SHA1存于其JSON，
不重复抄写到本文。不同摘要算法均带字段名称，不混称SHA256。新增的ManiSkill与
Simpler来源见各自档案及[ManiSkill](../benchmarks/maniskill-native-evaluation.md)、
[Simpler](../benchmarks/simpler-native-evaluation.md)接入记录；下表保留最初目录的来源证据。

### libero

Commit：`8f1084e3132a39270c3a13ebe37270a43ece2a01`；来源：`https://github.com/Lifelong-Robot-Learning/LIBERO`。

| 文件 | SHA256 |
| --- | --- |
| [libero/lifelong/evaluate.py](https://github.com/Lifelong-Robot-Learning/LIBERO/blob/8f1084e3132a39270c3a13ebe37270a43ece2a01/libero/lifelong/evaluate.py) | `84dea8f168406884e460acd5df9d2dcab5802e297b9a7b4333a5c17fcb24b50f` |
| [libero/lifelong/metric.py](https://github.com/Lifelong-Robot-Learning/LIBERO/blob/8f1084e3132a39270c3a13ebe37270a43ece2a01/libero/lifelong/metric.py) | `4fe37407f23cd9c1ceb4c93670f308d2fed6d34b2c2139d86123702c849cabcb` |
| [libero/configs/eval/default.yaml](https://github.com/Lifelong-Robot-Learning/LIBERO/blob/8f1084e3132a39270c3a13ebe37270a43ece2a01/libero/configs/eval/default.yaml) | `e9775e56a15317666ee8248f7e9d59072b9469c0f7346dc3ed496484657c6bcd` |

### robotwin

Commit：`ea8b21121ebb3cd201ff5b3fe361944ac94eda3f`；来源：`https://github.com/RoboTwin-Platform/RoboTwin`。

| 文件 | SHA256 |
| --- | --- |
| [scripts/eval_policy_xpolicylab.py](https://github.com/RoboTwin-Platform/RoboTwin/blob/ea8b21121ebb3cd201ff5b3fe361944ac94eda3f/scripts/eval_policy_xpolicylab.py) | `78821388d58daf8aa65db55c5952df3742486dd93e717ce6a96374a3795dfc7a` |
| [env_cfg/task_config/demo_clean.yml](https://github.com/RoboTwin-Platform/RoboTwin/blob/ea8b21121ebb3cd201ff5b3fe361944ac94eda3f/env_cfg/task_config/demo_clean.yml) | `3acfcd508078a51e3a48fd7e2f6e61c1b9a6ced0cc44dedd149b55114248e2ab` |
| [env_cfg/task_config/demo_randomized.yml](https://github.com/RoboTwin-Platform/RoboTwin/blob/ea8b21121ebb3cd201ff5b3fe361944ac94eda3f/env_cfg/task_config/demo_randomized.yml) | `2c4637952d5c80b521e4d24a3f9f5257262abcd2f15933616b1e58d2430473c0` |
| [env_cfg/task_config/_eval_step_limit.yml](https://github.com/RoboTwin-Platform/RoboTwin/blob/ea8b21121ebb3cd201ff5b3fe361944ac94eda3f/env_cfg/task_config/_eval_step_limit.yml) | `41c62bd26184977bae45aee555edd0cc21de5cddf560c2595921fc23a1e3b551` |
| [envs/_base_task.py](https://github.com/RoboTwin-Platform/RoboTwin/blob/ea8b21121ebb3cd201ff5b3fe361944ac94eda3f/envs/_base_task.py) | `76a12a3ce2254c019e5c291e29c99b421dabbb0c6e0b9ec24db9155b2dcf81f5` |

### robocasa

Commit：`2ce1aecdd76e29b52d32fdb160436c5a3e230b07`；来源：`https://github.com/robocasa/robocasa`。

| 文件 | SHA256 |
| --- | --- |
| [robocasa/utils/dataset_registry.py](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/dataset_registry.py) | `23e8e31bb56bae80de86c34eafadfe32dd1e1eba6608376152ba9fdda5532a4b` |
| [robocasa/utils/env_utils.py](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/robocasa/utils/env_utils.py) | `2543d593897008b104c0fa7bb83c987675b4e583ae519b324de98f99c71a5fcd` |
| [docs/benchmarking/benchmarking_overview.md](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/docs/benchmarking/benchmarking_overview.md) | `476353c8054bfaac67d9a6a522769cad0cca6dadd33925f9884f6f872436f201` |
| [docs/benchmarking/multitask_learning.md](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/docs/benchmarking/multitask_learning.md) | `be479b78c7baa0ef9110f8fa306a3fb1aef7e8a8feb05870c63a42472180d732` |
| [docs/benchmarking/foundation_model_learning.md](https://github.com/robocasa/robocasa/blob/2ce1aecdd76e29b52d32fdb160436c5a3e230b07/docs/benchmarking/foundation_model_learning.md) | `15813ebcbe406372f829ebbba390092e733e12ea6cc9d61a73928a6382664b88` |

### robodojo

Commit：`f57e1633ffed59761bc8e568cfe7530c4b33381c`；来源：`https://github.com/RoboDojo-Benchmark/RoboDojo`。

| 文件 | SHA256 |
| --- | --- |
| [scripts/internal/task_inventory.py](https://raw.githubusercontent.com/RoboDojo-Benchmark/RoboDojo/f57e1633ffed59761bc8e568cfe7530c4b33381c/scripts/internal/task_inventory.py) | `ec82252b0f87fa5a3dbec2f682c170b25cbe47fe181e431a81df2c4b0675084d` |
| [scripts/internal/summarize_result.py](https://raw.githubusercontent.com/RoboDojo-Benchmark/RoboDojo/f57e1633ffed59761bc8e568cfe7530c4b33381c/scripts/internal/summarize_result.py) | `9ec361af587e1788d83d3cf8670e05b817ff252d33c33829a6337dc16ae370d2` |
| [task/RoboDojo/task_registry.py](https://raw.githubusercontent.com/RoboDojo-Benchmark/RoboDojo/f57e1633ffed59761bc8e568cfe7530c4b33381c/task/RoboDojo/task_registry.py) | `11218028f772d9253ee709a7d85aa72d1e1fd87e4f8d33ee3787d6064438f9ab` |
| [task/RoboDojo/config/_task.yml](https://raw.githubusercontent.com/RoboDojo-Benchmark/RoboDojo/f57e1633ffed59761bc8e568cfe7530c4b33381c/task/RoboDojo/config/_task.yml) | `655a87cd59fa6272bf352d32deb8ade162737b49a9824e16d428fecf0803380b` |
| [env_cfg/arx_x5.yml](https://raw.githubusercontent.com/RoboDojo-Benchmark/RoboDojo/f57e1633ffed59761bc8e568cfe7530c4b33381c/env_cfg/arx_x5.yml) | `7691350159fdeca92fd1b0b2da36913464ccdea3f3251eefb0176aa51db0807f` |
| [scripts/install.sh](https://raw.githubusercontent.com/RoboDojo-Benchmark/RoboDojo/f57e1633ffed59761bc8e568cfe7530c4b33381c/scripts/install.sh) | `b814dce017ebe913b2e5fdf6cfa5e373eeb81ee35ab608cdbc51fd7c46fb054f` |

### platform（退役档案的历史来源）

Commit：`2b2ce5633daac0609375460fd1dd76335db1c09a`；来源：`local:sim-platform`。
此提交是旧平台适配协议的来源快照，不代表当前实现。对应平台v2和
`libero-full130-reference.v1`均已退役；源内容保留用于核对旧身份，不作为当前入口。

| 文件 | SHA256 |
| --- | --- |
| `local_platform/integration/bindings.py` | `f42d3df8823d207628e73764df8f5da7b6d009962f7dd0365ebc177af19d00bc` |

## 验证范围

定向测试见 `tests/evaluation/test_evaluation_protocol_catalog.py`：精确计数、54/42映射、slot和
具体初态区别、稳定身份、版本绑定、完整/子集/custom分类、选择与边界拒绝、依赖
缺项保留分母、RoboDojo配对缺项和来源文件读取边界。测试不调用原生引擎或网络。
精简执行证据见相应 `docs/validation/validation-evaluation-protocol-catalog-20261102.json`。

目录现已接入持久方案、HTTP/UI和冻结执行。各服务的场景筛选、种子/布局、尝试账本、
恢复及实际模型验证分别记录，不能由目录摘要检查推断为通过。完整静态案例计数
不代表已执行的案例数，更不代表完整官方模型成绩；本轮完整回归仍待开发完成后进行。
